"""Private comparison snapshots over a frozen set of practice tags."""

from typing import Any

from psycopg.types.json import Jsonb

from brain_dongle import decision_scores, practice_archive, practice_prompts


def request_for(case):
    evidence = case['evidence']
    if not isinstance(evidence, dict):
        return {}
    request = evidence.get('input', {}) if case['origin'] == 'archive' else evidence
    return request if isinstance(request, dict) else {}


def create(conn, cfg, old, new, limit):
    if old == new or not cfg.decision_model or limit < 1:
        raise ValueError('Select two distinct prompts, a model and a positive limit')
    prompts = conn.execute('select id, instruction from practice_prompts where id in (%s,%s)', (old, new)).fetchall()
    texts = dict(prompts)
    if len(texts) != 2:
        raise ValueError('Unknown prompt version')
    selected = conn.execute(
        """select c.id, c.origin, c.host, c.evidence, c.fingerprint, c.source, t.revision, t.answer
           from practice_cases c join lateral (
             select revision, answer, created_at from practice_tags where case_id=c.id
             order by revision desc limit 1
           ) t on t.answer is not null
           where c.evidence->>'kind' is distinct from 'wrapper'
             and not (c.evidence ? 'wrapper' or coalesce(c.evidence->'input' ? 'wrapper', false))
           order by t.created_at desc, c.id limit %s""",
        (limit,),
    ).fetchall()
    if not selected:
        raise ValueError('No current tagged cases')
    cases: list[dict[str, Any]] = []
    for ident, origin, host, evidence, fingerprint, source, revision, tag in selected:
        cases.append(
            {
                'id': ident,
                'origin': origin,
                'host': host,
                'source': source,
                'evidence': evidence,
                'fingerprint': fingerprint,
                'revision': revision,
                'tag': tag,
                'predictions': [],
            }
        )
    snapshot = {
        'model': cfg.decision_model,
        'threshold': decision_scores.STOCK_THRESHOLD,
        'prompts': [old, new],
        'instructions': [texts[old], texts[new]],
        'cases': cases,
    }
    for case in cases:
        frozen = (case['origin'], case['host'], case['evidence'], case['fingerprint'], case['source'])
        if not practice_archive.predictable(conn, case['id'], case['origin'], case['evidence'], case['source']):
            case['predictions'] = [{'result': 'skip', 'probability': None, 'latency_ms': None} for _ in range(2)]
            continue
        for version in (old, new):
            prior = conn.execute(
                'select result, probability_allow, latency_ms from practice_predictions '
                "where case_id=%s and fingerprint=%s and model=%s and prompt_id=%s and result != 'error' "
                'order by id desc limit 1',
                (case['id'], case['fingerprint'], cfg.decision_model, version),
            ).fetchone()
            prediction = prior or practice_prompts.infer_frozen(conn, cfg, case['id'], version, texts[version], frozen)
            case['predictions'].append(dict(zip(('result', 'probability', 'latency_ms'), prediction, strict=True)))
    row = conn.execute(
        'insert into practice_comparisons (snapshot) values (%s) returning id', (Jsonb(snapshot),)
    ).fetchone()
    return row[0], snapshot


def load(conn, run):
    row = conn.execute('select snapshot from practice_comparisons where id=%s', (run,)).fetchone()
    if row is None:
        raise ValueError('Unknown comparison')
    return row[0]


def stale(conn, case):
    row = conn.execute(
        'select c.fingerprint, c.source, t.revision, c.evidence from practice_cases c left join lateral '
        '(select revision from practice_tags where case_id=c.id order by revision desc limit 1) t on true '
        'where c.id=%s',
        (case['id'],),
    ).fetchone()
    return row is None or row != (case['fingerprint'], case.get('source', row[1]), case['revision'], case['evidence'])
