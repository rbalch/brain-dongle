"""Store private delegation tags and their frozen review position."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import dict_row

from brain_dongle import practice_archive, practice_cases, practice_prompts, practice_sample, review_menu
from brain_dongle.commands.show import clean

ANSWERS = ('allow', 'ask')


class TagError(ValueError):
    """A practice review error that can be shown on the terminal."""


@dataclass(frozen=True)
class Prediction:
    answer: str
    probability_allow: float | None = None
    confidence: float | None = None
    version: int | None = None

    def display(self) -> tuple[str, str]:
        if self.answer not in ANSWERS:
            return self.answer.title(), f'Version {self.version}' if self.version is not None else ''
        scores = [f'Version {self.version}'] if self.version is not None else []
        if self.probability_allow is not None:
            scores.append(f'P(Allow) {self.probability_allow:.1%}')
        if self.confidence is not None:
            scores.append(f'Confidence {self.confidence:.1%}')
        return self.answer.title(), ' · '.join(scores)


@dataclass(frozen=True)
class Revision:
    revision: int = 0
    answer: str | None = None
    reason: str | None = None


def history(conn: Connection, case_id: str) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            'select revision, answer, reason, reverses, created_at from practice_tags '
            'where case_id=%s order by revision',
            (case_id,),
        )
        return [{**row, 'created_at': row['created_at'].isoformat()} for row in cursor]


def _latest(conn: Connection, case_id: str) -> Revision:
    row = conn.execute(
        'select revision, answer, reason from practice_tags where case_id=%s order by revision desc limit 1',
        (case_id,),
    ).fetchone()
    return Revision(*row) if row else Revision()


class Batch:
    def __init__(self, conn: Connection, *, resume: bool, limit: int, sample: str = 'varied'):
        self.conn = conn
        if resume:
            row = conn.execute(
                'select batch_id, case_ids, position, generation, skipped, prompt_id from practice_tag_state'
            ).fetchone()
            if row is None:
                raise TagError('no saved practice review')
            self.id, self.ids, self.position, self.generation, skipped, self.prompt_id = row
        else:
            practice_prompts.baseline(conn)
            latest = conn.execute('select id from practice_prompts order by id desc limit 1').fetchone()
            assert latest is not None
            self.prompt_id = latest[0]
            self.id = uuid4()
            if sample == 'recent':
                self.ids = practice_sample.recent(conn, limit)
            else:
                self.ids = practice_sample.select(conn, limit)
            self.position = self.generation = 0
            skipped = []
            conn.execute(
                """
                insert into practice_tag_state (batch_id, case_ids, position, prompt_id) values (%s, %s, 0, %s)
                on conflict (singleton) do update set batch_id=excluded.batch_id, case_ids=excluded.case_ids,
                    position=0, generation=0, skipped='{}', prompt_id=excluded.prompt_id
                """,
                (self.id, self.ids, self.prompt_id),
            )
        self.skipped: set[str] = set(skipped)
        self.revisions = [_latest(conn, case_id) for case_id in self.ids]

    def _update(self, position: int, skipped: set[str]) -> None:
        updated = self.conn.execute(
            'update practice_tag_state set position=%s, generation=generation+1, skipped=%s '
            'where batch_id=%s and generation=%s',
            (position, list(skipped), self.id, self.generation),
        )
        if updated.rowcount != 1:
            raise TagError('practice review changed in another session; use --resume')

    def _lock_state(self) -> None:
        state = self.conn.execute(
            'select 1 from practice_tag_state where batch_id=%s and generation=%s for update',
            (self.id, self.generation),
        ).fetchone()
        if state is None:
            raise TagError('practice review changed in another session; use --resume')

    def _lock_case(self, index: int, *, answering: bool = False) -> Revision:
        case_id = self.ids[index]
        row = self.conn.execute(
            'select origin,evidence,source from practice_cases where id=%s for update', (case_id,)
        ).fetchone()
        latest = _latest(self.conn, case_id)
        if row is None or latest != self.revisions[index]:
            raise TagError('practice case changed in another session; use --resume')
        if answering and practice_archive.kind(*row) is None:
            raise TagError('unsupported practice case')
        return latest

    def _append(self, index: int, revision: Revision, reverses: int | None = None) -> None:
        self.conn.execute(
            'insert into practice_tags (case_id, revision, answer, reason, batch_id, reverses) '
            'values (%s, %s, %s, %s, %s, %s)',
            (self.ids[index], revision.revision, revision.answer, revision.reason, self.id, reverses),
        )

    def move(self, position: int) -> None:
        with self.conn.transaction():
            self._update(position, self.skipped)
        self.position = position
        self.generation += 1

    def save(self, index: int, pick: int, reason: str | None, position: int) -> None:
        case_id = self.ids[index]
        skipped = self.skipped | {case_id} if pick == 2 else self.skipped - {case_id}
        with self.conn.transaction():
            self._lock_state()
            latest = self._lock_case(index, answering=pick != 2)
            if pick != 2:
                latest = Revision(latest.revision + 1, ANSWERS[pick], reason)
                self._append(index, latest)
            self._update(position, skipped)
        self.revisions[index] = latest
        self.skipped = skipped
        self.position = position
        self.generation += 1

    def undo(self) -> tuple[int, int | None, str | None] | None:
        with self.conn.transaction():
            self._lock_state()
            row = self.conn.execute(
                """
                select t.case_id, t.revision, prior.answer, prior.reason
                from practice_tags t
                left join practice_tags prior on prior.case_id=t.case_id and prior.revision=t.revision-1
                where t.batch_id=%s and t.reverses is null
                  and not exists (select 1 from practice_tags u
                                  where u.case_id=t.case_id and u.reverses=t.revision)
                order by t.id desc limit 1
                """,
                (self.id,),
            ).fetchone()
            if row is None:
                return None
            case_id, reverse, answer, reason = row
            index = self.ids.index(case_id)
            skipped = self.skipped - {case_id}
            latest = self._lock_case(index)
            # An external correction may predate this screen but still follow the tag being undone.
            newer = self.conn.execute(
                'select 1 from practice_tags where case_id=%s and revision>%s and batch_id is distinct from %s',
                (case_id, reverse, self.id),
            ).fetchone()
            if newer:
                raise TagError('practice case changed in another session; use --resume')
            restored = Revision(latest.revision + 1, answer, reason)
            self._append(index, restored, reverse)
            self._update(index, skipped)
        self.revisions[index] = restored
        self.position = index
        self.skipped = skipped
        self.generation += 1
        return index, ANSWERS.index(answer) if answer in ANSWERS else None, reason

    def _case(
        self, case_id: str, prediction: str | Prediction | None
    ) -> tuple[review_menu.Context, review_menu.CaseDisplay]:
        return case_display(self.conn, case_id, prediction)

    def saved_predictions(self, model: str) -> dict[str, Prediction]:
        predictions = {}
        for case_id in self.ids:
            row = self.conn.execute(
                'select p.result, p.probability_allow, p.fingerprint = c.fingerprint '
                'from practice_cases c left join lateral ('
                'select * from practice_predictions where case_id=c.id and model=%s and prompt_id=%s '
                'order by id desc limit 1) p on true where c.id=%s',
                (model, self.prompt_id, case_id),
            ).fetchone()
            if not row or row[0] is None:
                predictions[case_id] = Prediction('missing', version=self.prompt_id)
            elif not row[2]:
                predictions[case_id] = Prediction('stale', version=self.prompt_id)
            else:
                result, probability, _ = row
                confidence = (1 - probability if result == 'ask' else probability) if probability is not None else None
                predictions[case_id] = Prediction(
                    result if result != 'error' else 'failed', probability, confidence, self.prompt_id
                )
        return predictions

    def review(self, predictions: Mapping[str, str | Prediction]) -> None:
        if self.position >= len(self.ids):
            print('No saved practice cases left to tag.')
            return
        data, answers, notes, skipped = self.review_data(predictions)
        review_menu.run_saved(
            data,
            start=self.position,
            answers=answers,
            notes=notes,
            skipped=skipped,
            save=self.save,
            move=self.move,
            undo=self.undo,
            practice_batch=self,
            predictions=predictions,
        )

    def review_data(self, predictions: Mapping[str, str | Prediction]):
        entries = [self._case(case_id, predictions.get(case_id)) for case_id in self.ids]
        contexts, displays = zip(*entries, strict=True)
        answers = {
            i: ANSWERS.index(revision.answer) for i, revision in enumerate(self.revisions) if revision.answer in ANSWERS
        }
        notes = {i: revision.reason for i, revision in enumerate(self.revisions) if revision.reason is not None}
        skipped = {i for i, case_id in enumerate(self.ids) if case_id in self.skipped}
        highlights = {}
        highlight_spans = {}
        saved = {case.id: case for case in practice_sample.candidates(self.conn, eligible=False, deduplicate=False)}
        if len(self.ids) > 1 and self.ids[0] in saved and self.ids[1] in saved:
            first, second = saved[self.ids[0]], saved[self.ids[1]]
            if first.scope is not None and first.scope == second.scope:
                flag = practice_sample.changed_flag(first.command, second.command)
                if flag:
                    highlights[1] = flag
                    left = list(re.finditer(r'\S+', first.command))
                    right = list(re.finditer(r'\S+', second.command))
                    highlight_spans[1] = next(
                        b.span() for a, b in zip(left, right, strict=True) if a.group() != b.group()
                    )
        eligible = practice_sample.candidates(self.conn)
        names = {f'{clean(case.tool) or "unknown"} / {clean(case.host)}' for case in eligible}
        summary = f'{len(self.ids)} selected; eligible ' + ', '.join(sorted(names))
        data = review_menu.SavedData(
            displays, contexts, highlights=highlights, highlight_spans=highlight_spans, sample_summary=summary
        )
        return data, answers, notes, skipped


def visible(text: str) -> str:
    """Preserve line breaks and spell out controls, including bidi overrides."""
    return ''.join(ch if ch == '\n' or ch.isprintable() else ascii(ch)[1:-1] for ch in text)


def case_display(conn: Connection, case_id: str, prediction: str | Prediction | None):
    row = conn.execute(
        'select origin, host, source, native_session, native_id, evidence from practice_cases where id=%s',
        (case_id,),
    ).fetchone()
    if row is None:
        raise TagError('a saved practice case is missing')
    origin, host, source, session, native_id, evidence = row
    kind = practice_archive.kind(origin, evidence, source)
    if kind is None:
        return (
            review_menu.Context(
                'Unsupported', clean(host), 'unknown', 'unknown', 'unknown', 'unknown', 'unknown', (), ''
            ),
            review_menu.CaseDisplay(case_id, '', 'Unsupported request. Press s to skip.', 'Unknown', 'Unknown', ''),
        )
    wrapper = kind == 'wrapper'
    request = evidence['input'] if origin == 'archive' else evidence
    scope = evidence.get('scope', {})
    display = evidence.get('display', {})
    report = practice_cases.linked_report(conn, host, source, session, native_id, evidence)
    reported = report['reported_decision'] if report else None
    report_text = 'Unknown'
    if isinstance(reported, dict):
        report_text = f'{clean(reported.get("decision"))} · {clean(reported.get("source"))}'
    prior = tuple(
        (clean(item.get('command'), full=True) or 'unknown', clean(item.get('result'), full=True) or 'unknown')
        for item in display.get('previous', ())
    )
    client = {'codex': 'Codex', 'claude': 'Claude Code', 'pi': 'Pi', 'approval': 'Approval'}.get(
        source, clean(source) or 'unknown'
    )
    context = review_menu.Context(
        client=f'{client} {kind}',
        host=clean(host) or 'unknown',
        repo=clean(report['project'] if report else request.get('project')) or 'unknown',
        branch=clean(scope.get('branch') or request.get('branch')) or 'unknown',
        cwd=clean(request.get('cwd')) or 'unknown',
        session_folder=clean(scope.get('session_cwd')),
        time=clean(request.get('time') or request.get('timestamp')) or 'unknown',
        task=clean(display.get('task'), full=True) or 'unknown',
        history=prior,
        effect=clean(display.get('effect'), full=True),
    )
    if wrapper:
        prediction = Prediction('local only')
    if isinstance(prediction, str):
        prediction = Prediction(prediction)
    model, score = (prediction or Prediction('unknown')).display()
    return context, review_menu.CaseDisplay(
        case_id,
        clean(request.get('description'), full=True),
        visible(request['wrapper'] if wrapper else request['command'])
        if 'kind' in evidence
        else clean(request['command'], full=True),
        report_text,
        model,
        score,
    )
