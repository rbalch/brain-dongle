"""Private watch feed state and practice corrections.

The feed never owns the tag batch cursor. Each correction locks its case and
checks the revision displayed to the user before appending a new revision.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from psycopg import Connection

from brain_dongle import practice_archive
from brain_dongle.practice_tags import Prediction, Revision, TagError, _latest, visible


@dataclass(frozen=True)
class FeedCase:
    id: str
    host: str
    source: str
    origin: str
    evidence: dict
    fingerprint: str
    created_at: datetime
    answer: Revision
    prediction: Prediction


class Feed:
    """A snapshot of recent cases, with focus preserved by ID across refreshes."""

    def __init__(self, conn: Connection, prompt_id: int, model: str):
        self.conn = conn
        self.prompt_id = prompt_id
        self.model = model
        self.session_id = uuid4()
        self.cases: list[FeedCase] = []
        self.focus: str | None = None
        self.new_ids: set[str] = set()
        self.initialized = False
        self.on_tag = None
        self.on_undo = None

    def refresh(self) -> None:
        rows = self.conn.execute(
            """
            select c.id, c.host, c.source, c.origin, c.evidence, c.fingerprint, c.created_at,
                   t.revision, t.answer, t.reason, p.result, p.probability_allow, p.fingerprint
            from practice_cases c
            left join lateral (
                select revision, answer, reason from practice_tags
                where case_id=c.id order by revision desc limit 1
            ) t on true
            left join lateral (
                select result, probability_allow, fingerprint from practice_predictions
                where case_id=c.id and prompt_id=%s and model=%s order by id desc limit 1
            ) p on true
            where c.id in (select id from practice_cases order by created_at desc, id limit 20)
               or c.id=%s
            order by c.created_at desc, c.id
            """,
            (self.prompt_id, self.model, self.focus),
        ).fetchall()
        cases = []
        for (
            ident,
            host,
            source,
            origin,
            evidence,
            fingerprint,
            created,
            rev,
            answer,
            reason,
            result,
            prob,
            pred_fp,
        ) in rows:
            if not isinstance(evidence, dict):
                evidence = {}
            if result is None:
                prediction = Prediction('missing', version=self.prompt_id)
            elif pred_fp != fingerprint:
                prediction = Prediction('stale', version=self.prompt_id)
            else:
                confidence = (1 - prob if result == 'ask' else prob) if prob is not None else None
                prediction = Prediction('failed' if result == 'error' else result, prob, confidence, self.prompt_id)
            cases.append(
                FeedCase(
                    ident,
                    host,
                    source,
                    origin,
                    evidence,
                    fingerprint,
                    created,
                    Revision(rev or 0, answer, reason),
                    prediction,
                )
            )
        if len(cases) > 20:
            cases = [case for index, case in enumerate(cases) if index < 19 or case.id == self.focus]
        old_ids = {case.id for case in self.cases}
        ids = {case.id for case in cases}
        if self.initialized:
            self.new_ids = (self.new_ids | (ids - old_ids)) & ids
        self.initialized = True
        self.cases = cases
        if self.focus not in ids:
            self.focus = cases[0].id if cases else None

    def selected(self) -> FeedCase | None:
        return next((case for case in self.cases if case.id == self.focus), None)

    def tag(self, case: FeedCase, answer: str, reason: str | None) -> None:
        if practice_archive.kind(case.origin, case.evidence, case.source) is None:
            raise TagError('unsupported practice case')
        if answer not in ('allow', 'ask'):
            raise ValueError('invalid practice answer')
        with self.conn.transaction():
            row = self.conn.execute(
                'select fingerprint from practice_cases where id=%s for update', (case.id,)
            ).fetchone()
            latest = _latest(self.conn, case.id)
            if row is None or row[0] != case.fingerprint or latest != case.answer:
                raise TagError('practice case changed in another session; refresh before saving')
            self.conn.execute(
                'insert into practice_tags (case_id, revision, answer, reason, batch_id) values (%s,%s,%s,%s,%s)',
                (case.id, latest.revision + 1, answer, reason, self.session_id),
            )
            after_commit = self.on_tag(self.conn, case.id, latest.revision + 1) if self.on_tag else None
        if after_commit:
            after_commit()
        self.refresh()

    def undo(self, target: tuple[str, int] | None = None) -> bool:
        with self.conn.transaction():
            row = self.conn.execute(
                """
                select t.case_id, t.revision, prior.answer, prior.reason
                from practice_tags t
                left join practice_tags prior on prior.case_id=t.case_id and prior.revision=t.revision-1
                where t.batch_id=%s and t.reverses is null
                  and (%s::text is null or (t.case_id=%s and t.revision=%s))
                  and not exists (select 1 from practice_tags u where u.case_id=t.case_id and u.reverses=t.revision)
                order by t.id desc limit 1
                """,
                (
                    self.session_id,
                    target[0] if target else None,
                    target[0] if target else None,
                    target[1] if target else None,
                ),
            ).fetchone()
            if row is None:
                return False
            case_id, reverse, answer, reason = row
            self.conn.execute('select id from practice_cases where id=%s for update', (case_id,))
            latest = _latest(self.conn, case_id)
            newer = self.conn.execute(
                'select 1 from practice_tags where case_id=%s and revision>%s and batch_id is distinct from %s',
                (case_id, reverse, self.session_id),
            ).fetchone()
            if newer:
                raise TagError('practice case changed in another session; cannot undo')
            self.conn.execute(
                'insert into practice_tags (case_id, revision, answer, reason, batch_id, reverses) '
                'values (%s,%s,%s,%s,%s,%s)',
                (case_id, latest.revision + 1, answer, reason, self.session_id, reverse),
            )
            after_commit = self.on_undo(self.conn, case_id, reverse) if self.on_undo else None
        if after_commit:
            after_commit()
        self.focus = case_id
        self.refresh()
        return True


def session(cfg, prompt_id: int, screen):
    """Yield control after drawing while retaining the feed and its worker."""
    import curses
    import time
    from concurrent.futures import ThreadPoolExecutor

    import psycopg

    from brain_dongle import db, practice_cases, practice_prompts, review_menu
    from brain_dongle.commands.show import clean

    curses.curs_set(0)
    screen.timeout(200)
    screen.keypad(True)
    renderer = review_menu.Demo(screen, 'feed', None)
    executor = ThreadPoolExecutor(max_workers=1)
    pending = None
    pending_kind = ''
    worker_conn = []
    detail_scroll = 0
    help_scroll = 0
    help_topic = 'Side feed'
    help_return = ''
    dialog = ''
    draft = ''
    reason_case = None
    notice = ''
    last = 0.0
    refreshed = 'never'
    with db.connect(cfg.database_url, connect_timeout=2) as conn:
        feed = Feed(conn, prompt_id, cfg.decision_model or '')

        def predict(ident):
            with db.connect(cfg.database_url, connect_timeout=2) as worker:
                worker_conn.append(worker)
                try:
                    worker.execute("set statement_timeout = '2s'")
                    return practice_prompts.predict(worker, cfg, ident, prompt_id, True, quiet=True)
                finally:
                    worker_conn.remove(worker)

        def collect_saved():
            with db.connect(cfg.database_url, connect_timeout=2) as worker:
                worker_conn.append(worker)
                try:
                    worker.execute("set statement_timeout = '2s'")
                    practice_cases.collect(worker, False)
                    return True
                finally:
                    worker_conn.remove(worker)

        try:
            while True:
                now = time.monotonic()
                if now - last >= 5 or last == 0:
                    last = now
                    try:
                        if feed.conn.closed:
                            feed.conn = db.connect(cfg.database_url, connect_timeout=2)
                        feed.refresh()
                        refreshed = time.strftime('%H:%M:%S')
                        if 'stale cases' in notice:
                            notice = 'Refresh recovered'
                        screen.clearok(True)
                    except (psycopg.Error, OSError):
                        notice = 'Refresh failed; showing stale cases'
                if pending is not None and pending.done():
                    try:
                        success = pending.result()
                        notice = (
                            ('Collected saved observations' if pending_kind == 'collect' else 'Prediction saved')
                            if success
                            else 'Prediction failed; retry with g'
                        )
                        feed.refresh()
                    except (psycopg.Error, OSError, ValueError):
                        notice = 'Collection failed' if pending_kind == 'collect' else 'Prediction failed; retry with g'
                    pending = None
                screen.erase()
                height, width = screen.getmaxyx()

                def put(y, text, height=height, width=width):
                    if 0 <= y < height and width > 1:
                        try:
                            screen.addnstr(y, 0, text, width - 1)
                        except curses.error:
                            pass

                selected = feed.selected()
                request = (
                    {}
                    if selected is None
                    else (selected.evidence.get('input', {}) if selected.origin == 'archive' else selected.evidence)
                )
                if not isinstance(request, dict):
                    request = {}
                scope = {} if selected is None else selected.evidence.get('scope', {})
                if not isinstance(scope, dict):
                    scope = {}
                selected_kind = (
                    practice_archive.kind(selected.origin, selected.evidence, selected.source) if selected else None
                )
                if selected:
                    folder = request.get('cwd') or scope.get('session_cwd')
                    put(
                        0,
                        f'[{clean(selected.host)}] [{clean(scope.get("branch") or request.get("branch")) or "unknown"}] {clean(folder) or "unknown"}  Practice',
                    )
                else:
                    put(0, 'Private practice · No cases. Use bdongle lab collect.')
                age = max(0, int((datetime.now(UTC) - selected.created_at).total_seconds())) if selected else 0
                source_age = 'unknown'
                stamp = request.get('time') or request.get('timestamp')
                if isinstance(stamp, str):
                    try:
                        source_time = datetime.fromisoformat(stamp)
                        if source_time.tzinfo is not None:
                            source_age = f'{max(0, int((datetime.now(UTC) - source_time).total_seconds()))}s'
                    except ValueError:
                        pass
                pending_count = sum(case.answer.answer is None for case in feed.cases)
                put(1, f'Side feed V{prompt_id} · case age {age}s · refresh {refreshed}')
                label = 'Codex wrapper' if selected_kind == 'wrapper' else (selected_kind or 'unknown')
                put(2, f'Source age {source_age} · pending {pending_count}')
                put(3, 'After ingest and lab collect · [c] Collect')
                if dialog == 'help':
                    topics = {
                        'Side feed': (
                            'Help: P(Allow) is probability of Allow; confidence is the displayed choice.',
                            'Ask confidence is 1 - P(Allow). Missing means no saved prediction.',
                            'Tags are practice only. [g] predicts one case; [c] collects saved observations.',
                            'Allow delegates; Ask prompts; Skip saves no answer; Undo reverses your last tag.',
                            'Lockfile check may be allowed; upgrade may need a prompt. Esc closes help.',
                        ),
                        'Reveal': tuple(review_menu.PRACTICE_HELP['Reveal']),
                        'Mistakes': tuple(review_menu.PRACTICE_HELP['Mistakes']),
                        'Context and edits': tuple(review_menu.PRACTICE_HELP['Context and edits']),
                    }
                    help_text = (f'Help · {help_topic}', *topics[help_topic])
                    help_lines = [
                        line for paragraph in help_text for line in review_menu.lines(paragraph, max(1, width - 1))
                    ]
                    help_scroll = min(help_scroll, max(0, len(help_lines) - max(1, height - 7)))
                    for y, line in enumerate(help_lines[help_scroll : help_scroll + max(1, height - 7)], 4):
                        put(y, line)
                elif dialog == 'details' and selected:
                    put(4, 'Case details')
                    detail_lines = review_menu.lines(
                        visible(request['wrapper'])
                        if selected_kind == 'wrapper'
                        else clean(request.get('command'), full=True) or 'unknown',
                        max(1, width - 1),
                    )
                    for y, line in enumerate(detail_lines[detail_scroll : detail_scroll + max(1, height - 9)], 5):
                        put(y, line)
                elif dialog == 'reason':
                    put(4, 'Reason (Enter keeps, Esc cancels): ' + draft)
                else:
                    put(4, 'Agent │ Command │ Prediction │ Confidence')
                    clock = clean(stamp) or 'unknown'
                    if clock[10:11] == 'T':
                        clock = clock[11:19]
                    put(5, f'Your tag │ {label} · {clock} · Missing = no prediction')
                    count = max(1, height - 13)
                    position = next((i for i, case in enumerate(feed.cases) if case.id == feed.focus), 0)
                    first = max(0, position - count + 1)
                    rows = []
                    for case in feed.cases[first : first + count]:
                        req = case.evidence.get('input', {}) if case.origin == 'archive' else case.evidence
                        if not isinstance(req, dict):
                            req = {}
                        command = (clean(req.get('command'), full=True) or 'unknown').replace('\n', ' ')
                        if practice_archive.kind(case.origin, case.evidence, case.source) == 'wrapper':
                            command = 'Codex wrapper'
                        pred = case.prediction
                        score = f'{pred.confidence:.0%}' if pred.confidence is not None else '—'
                        agent = ('+' if case.id in feed.new_ids else '') + case.source
                        rows.append((agent, command, pred.answer, score, case.answer.answer or '—'))
                    renderer.h, renderer.w = height, width
                    headers = (
                        ('Agent', 'Command', 'Prediction', 'Confidence', 'Your tag')
                        if width >= 80
                        else ('Agent', 'Command', 'Pred', 'Conf', 'Tag')
                    )
                    sizes = (8, 18, 12, 12, 10) if width >= 80 else (5, 18, 8, 4, 4)
                    renderer.table(
                        6,
                        1,
                        width - 2,
                        headers,
                        rows,
                        sizes,
                        position - first,
                        stretch=1,
                        numeric=(3,),
                    )
                put(height - 3, notice)
                if dialog == 'help':
                    put(height - 2, '[↑↓] Scroll   [Esc] Back')
                    put(height - 1, '[?] Back')
                else:
                    put(height - 2, '[g] Predict [a] Allow [p] Ask [s] Skip [e] Reason [u] Undo')
                    put(height - 1, '↑↓ Move [n] New Enter Details [?] Help [q] Quit')
                screen.refresh()
                key = yield dialog, renderer, feed
                if key is None:
                    continue
                if dialog:
                    if (
                        key == '\x1b'
                        or (dialog == 'help' and key == '?')
                        or (dialog == 'reason' and key in ('\n', '\r', curses.KEY_ENTER))
                    ):
                        dialog = help_return if dialog == 'help' else ''
                    elif dialog == 'details' and key == '?':
                        help_return, dialog, help_topic, help_scroll = 'details', 'help', 'Context and edits', 0
                    elif dialog == 'help' and key in ('r', 'x', 'c'):
                        help_topic = {'r': 'Reveal', 'x': 'Mistakes', 'c': 'Context and edits'}[key]
                        help_scroll = 0
                    elif dialog == 'help' and key in (curses.KEY_LEFT, curses.KEY_RIGHT):
                        names = ('Side feed', 'Reveal', 'Mistakes', 'Context and edits')
                        step = 1 if key == curses.KEY_RIGHT else -1
                        help_topic = names[(names.index(help_topic) + step) % len(names)]
                        help_scroll = 0
                    elif dialog == 'help' and key in (curses.KEY_DOWN, curses.KEY_NPAGE, 'j'):
                        help_scroll += 1
                        screen.clearok(True)
                    elif dialog == 'help' and key in (curses.KEY_UP, curses.KEY_PPAGE, 'k'):
                        help_scroll = max(0, help_scroll - 1)
                        screen.clearok(True)
                    elif dialog == 'reason' and isinstance(key, str) and key.isprintable():
                        draft += key
                    elif dialog == 'details' and key in (curses.KEY_DOWN, curses.KEY_NPAGE):
                        detail_scroll += 1
                    elif dialog == 'details' and key in (curses.KEY_UP, curses.KEY_PPAGE):
                        detail_scroll = max(0, detail_scroll - 1)
                    elif dialog == 'details' and key in ('\n', '\r', curses.KEY_ENTER):
                        dialog = ''
                    continue
                if key == curses.KEY_RESIZE:
                    screen.clearok(True)
                    continue
                if key == 'q':
                    break
                if key == '?':
                    dialog = 'help'
                    help_return, help_topic, help_scroll = '', 'Side feed', 0
                elif key in ('\n', '\r', curses.KEY_ENTER) and selected:
                    dialog = 'details'
                    detail_scroll = 0
                elif key == 'e' and selected:
                    dialog, draft = 'reason', selected.answer.reason or ''
                    reason_case = selected
                elif key in (curses.KEY_UP, curses.KEY_DOWN) and feed.cases:
                    pos = next((i for i, item in enumerate(feed.cases) if item.id == feed.focus), 0)
                    feed.focus = feed.cases[(pos + (1 if key == curses.KEY_DOWN else -1)) % len(feed.cases)].id
                elif key == 'n' and feed.new_ids:
                    feed.focus = next(case.id for case in feed.cases if case.id in feed.new_ids)
                    feed.new_ids.discard(feed.focus)
                elif key == 'g' and selected and pending is None:
                    if selected_kind != 'direct':
                        notice = 'Only direct shell requests support prediction.'
                        continue
                    pending_kind = 'predict'
                    pending = executor.submit(predict, selected.id)
                    notice = 'Predicting one case'
                elif key == 'c' and pending is None:
                    pending_kind = 'collect'
                    pending = executor.submit(collect_saved)
                    notice = 'Collecting saved observations'
                elif key in ('a', 'p') and selected:
                    try:
                        if feed.conn.closed:
                            feed.conn = db.connect(cfg.database_url, connect_timeout=2)
                        if reason_case is not None and reason_case.id != selected.id:
                            raise TagError('Reason belongs to another case; edit it again')
                        feed.tag(reason_case or selected, 'allow' if key == 'a' else 'ask', draft or None)
                        notice = 'Practice answer saved'
                        draft = ''
                        reason_case = None
                    except TagError as exc:
                        notice = str(exc)
                    except (psycopg.Error, OSError):
                        notice = 'Save failed; retry when the database is available'
                elif key == 's':
                    notice = 'Skipped; no answer saved'
                elif key == 'u':
                    try:
                        if feed.conn.closed:
                            feed.conn = db.connect(cfg.database_url, connect_timeout=2)
                        notice = 'Undone' if feed.undo() else 'Nothing to undo'
                    except TagError as exc:
                        notice = str(exc)
                    except (psycopg.Error, OSError):
                        notice = 'Undo failed; retry when the database is available'
        finally:
            if feed.conn is not conn:
                feed.conn.close()
            for worker in worker_conn[:]:
                worker.cancel()
            executor.shutdown(wait=True, cancel_futures=True)


def run(cfg, prompt_id: int) -> None:
    """Run the feed with model work off the input loop."""
    import curses

    def screen_main(screen):
        app = session(cfg, prompt_id, screen)
        try:
            next(app)
            while True:
                try:
                    key = screen.get_wch()
                except curses.error:
                    key = None
                try:
                    app.send(key)
                except StopIteration:
                    return
        finally:
            app.close()

    curses.wrapper(screen_main)
