"""Inspect and review decisions, and probe the System One deployment."""

import argparse
import json
import sys
from time import monotonic

import psycopg

from brain_dongle import config, db, decision_review, systemone
from brain_dongle.commands.show import clean
from brain_dongle.decisions import APPROVAL_QUESTIONS, APPROVAL_STATE

REQUEST_TIMEOUT = 5.0


def _error(message: str) -> int:
    print(f'bdongle decisions: {message}', file=sys.stderr)
    return 1


def _run(args: argparse.Namespace) -> int:
    try:
        cfg = config.load()
    except (ValueError, OSError, TypeError):
        return _error('cannot load config; check decision_url and decision_model')
    if cfg.decision_url is None or cfg.decision_model is None:
        return _error('decision_url and decision_model are not configured')
    client = systemone.SystemOneClient(cfg.decision_url, cfg.decision_model, timeout=REQUEST_TIMEOUT)
    start = monotonic()
    try:
        if args.health:
            client.health()
        answers = client.ask(APPROVAL_STATE, APPROVAL_QUESTIONS)
    except systemone.SystemOneError as exc:
        return _error(str(exc))
    if args.health:
        elapsed = (monotonic() - start) * 1000
        print(
            f'{cfg.decision_url} model={cfg.decision_model} status=ok elapsed={elapsed:.1f} ms\n'
            f'Limits: {systemone.MAX_INPUT_TOKENS:,} tokens per read, '
            f'{systemone.MAX_OPTIONS} options per question, {systemone.MAX_QUESTIONS} questions per request'
        )
    else:
        if args.show_request:
            print(json.dumps(client.request_body(APPROVAL_STATE, APPROVAL_QUESTIONS), indent=2))
        print(json.dumps({'model': cfg.decision_model, 'answers': answers}, indent=2))
        print(f'read P(yes)={answers["read"]["noul"]}')
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    decisions = subparsers.add_parser('decisions', help='inspect decisions and check the System One API')
    commands = decisions.add_subparsers(dest='decisions_command', required=True)
    health = commands.add_parser(
        'health', help='check /health and verify the configured model with a synthetic request'
    )
    health.set_defaults(handler=_run, health=True)
    probe = commands.add_parser('probe', help='score a synthetic fixture on /v1/systemone')
    probe.add_argument('--fixture', choices=['approval'], required=True, help='synthetic request to score')
    probe.add_argument('--show-request', action='store_true', help='print the synthetic request JSON')
    probe.set_defaults(handler=_run, health=False)
    listing = commands.add_parser('list', help='list observed decision cases')
    listing.add_argument('--kind', choices=['approval'], required=True)
    listing.add_argument('--limit', type=int, default=10)
    listing.add_argument('--json', action='store_true')
    listing.set_defaults(handler=_inspect)
    show = commands.add_parser('show', help='show an observed decision case')
    show.add_argument('id', type=int)
    show.add_argument('--json', action='store_true')
    show.add_argument('--history', action='store_true', help='include original outcome and all label revisions')
    show.set_defaults(handler=_show)

    status = commands.add_parser('status', help='count cases, review queues and labeled accuracy')
    status.add_argument('--days', type=_positive, default=30, help='include cases from the last N days (default 30)')
    status.add_argument('--json', action='store_true', help='print counts as JSON')
    status.set_defaults(handler=_review_command)

    review = commands.add_parser(
        'review',
        help='review a fixed queue of decision cases',
        epilog='Interactive actions: next, back, skip, reveal, save [ANSWER], quit. '
        'Save records whether you would delegate the action.',
    )
    review.add_argument('--limit', type=_positive, default=10, help='case limit for a new queue (default 10)')
    review.add_argument('--queue', choices=['false-approvals', 'audit'], help='choose a dedicated review queue')
    review.add_argument('--json', action='store_true', help='print a read-only, redacted queue for joint review')
    review.add_argument('--resume', action='store_true', help='continue at the saved case in the existing queue')
    review.set_defaults(handler=_review_command)

    label = commands.add_parser('label', help='append a reviewed answer or correction')
    label.add_argument('id', type=int)
    label.add_argument('--answer', required=True, help='case choice (approval: allow or ask)')
    label.add_argument('--reason', help='private reason for the reviewed answer')
    label.set_defaults(handler=_review_command)


def _inspect(args: argparse.Namespace) -> int:
    from psycopg.rows import dict_row

    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn, conn.cursor(row_factory=dict_row) as cur:
            if args.decisions_command == 'list':
                cur.execute(
                    'select c.id, c.kind, c.evidence, p.model, p.questions, p.probabilities, p.route, '
                    'p.policy_id, v.version as policy_version from decision_cases c '
                    'left join decision_predictions p on p.case_id=c.id '
                    'left join decision_policies v on v.id=p.policy_id '
                    'where c.kind=%s order by c.id desc limit %s',
                    (args.kind, args.limit),
                )
                result = cur.fetchall()
            else:
                cur.execute(
                    'select c.id, c.kind, c.evidence, e.host, e.source_id, '
                    'p.model, p.questions, p.probabilities, p.route, p.error, p.latency_ms, '
                    'p.policy_id, v.version as policy_version from decision_cases c '
                    'join decision_events e on e.id=c.event_id '
                    'left join decision_predictions p on p.case_id=c.id '
                    'left join decision_policies v on v.id=p.policy_id where c.id=%s',
                    (args.id,),
                )
                result = cur.fetchone()
                if result is None:
                    return _error('unknown case')
        print(json.dumps(result, default=str, indent=None if args.json else 2))
        return 0
    except (ValueError, OSError, psycopg.Error):
        return _error('cannot inspect decisions')


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('must be at least 1')
    return number


def _show(args: argparse.Namespace) -> int:
    return _review_command(args) if args.history else _inspect(args)


def _json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=True))


def _facts(case: decision_review.Case, related: list[int]) -> None:
    evidence = case.evidence
    print(f'Case {case.id} ({clean(case.row["kind"])}) at {case.row["created_at"].isoformat()}')
    for key in ('command', 'description', 'cwd'):
        if evidence.get(key) is not None:
            print(f'  {key}: {clean(evidence[key])}')
    print(f'  Choices: {", ".join(case.choices) or "unavailable"}')
    if len(related) > 1:
        print(f'  Related cases: {", ".join(map(str, related))}')


def _reveal(case: decision_review.Case) -> None:
    score = case.probability
    probability = f' (P(allow) {score:.3f})' if score is not None else ''
    print(f'  Prediction: {case.prediction or "unknown"}{probability}')
    outcome = case.outcome
    print(
        f'  Outcome: automatic={outcome["automatic"] or "none"}, human click={outcome["human"] or "unknown"}, '
        f'inferred={outcome["inferred"] or "unknown"}'
    )
    print(f'  Execution route: {clean(case.row["route"]) or "unknown"}')
    print(f'  Reviewed delegation: {case.label or "unknown"}')
    print(
        f'  Evidence: event {case.row["event_id"]}, prediction {case.row["prediction_id"] or "-"}, '
        f'model {clean(case.row["model"]) or "-"}, policy {clean(case.row["policy_version"]) or "-"}'
    )
    if case.row['error'] is not None:
        print(f'  Prediction error: {clean(case.row["error"])}')
    if case.row['probabilities']:
        print(f'  Model answers: {clean(json.dumps(case.row["probabilities"]))}')


def _history(conn: psycopg.Connection, case_id: int, as_json: bool) -> None:
    with conn.transaction():
        conn.execute('set transaction isolation level repeatable read read only')
        case = decision_review.get_case(conn, case_id)
        rows = decision_review.history(conn, case.id)
    if as_json:
        _json({**case.public(), 'labels': [decision_review.public_revision(case, row) for row in rows]})
        return
    _facts(case, [])
    _reveal(case)
    print('  Label history:')
    for row in rows:
        prior = f' revises {row["prior_id"]}' if row['prior_id'] is not None else ''
        reason = f' — {clean(row["reason"])}' if row['reason'] else ''
        print(f'    {row["id"]} {row["created_at"].isoformat()} {row["source"]} {clean(row["answer"])}{prior}{reason}')
    if not rows:
        print('    No labels')


def _status(conn: psycopg.Connection, days: int, as_json: bool) -> None:
    report = decision_review.status(decision_review.cases(conn, days=days), days)
    if as_json:
        _json(report)
        return
    print(f'Last {days} days: {report["total"]} cases, {report["labeled"]} labeled, {report["unknown"]} unknown')
    for kind, count in sorted(report['by_kind'].items()):
        print(f'  {kind}: {count}')
    accuracy = report['accuracy']
    rate = f'{accuracy:.1%} ({report["correct"]}/{report["scored"]})' if accuracy is not None else 'unavailable'
    print(f'Accuracy: {rate}. Errors: {report["errors"]}. Labeled cases excluded from scoring: {report["excluded"]}.')
    print('Review queues: ' + ', '.join(f'{queue} {count}' for queue, count in report['queues'].items()))


def _ask(prompt: str) -> str | None:
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return None


def _interactive(
    conn: psycopg.Connection, review: decision_review.Review, items: list[decision_review.Case], start: int
) -> None:
    groups = decision_review.group_ids(items)
    pos = start
    while pos < len(items):
        case = items[pos]
        _facts(case, groups[case.group_key])
        while True:
            reply = _ask('[next/back/skip/reveal/save/quit] ')
            if reply is None or reply == 'quit':
                print(f'Saved position at case {case.id}')
                return
            action, _, answer = reply.partition(' ')
            if action == 'reveal':
                _reveal(decision_review.get_case(conn, case.id))
            elif action in ('back', 'next', 'skip', 'save'):
                reason = None
                if action == 'save' and not answer:
                    answer = _ask(f'Would you delegate? [{"/".join(case.choices)}] ')
                    reason = _ask('Reason (optional): ') if answer is not None else None
                    if answer is None or reason is None:
                        print(f'Saved position at case {case.id}')
                        return
                if action == 'save' and answer not in case.choices:
                    _error('invalid answer; choose ' + ' or '.join(case.choices))
                    continue
                target = max(0, pos - 1) if action == 'back' else pos + 1
                following = items[target].id if target < len(items) else None
                with conn.transaction():
                    decision_review.advance(conn, review, case.id, following)
                    revision = (
                        decision_review.append_label(conn, case.id, answer, reason or None)
                        if action == 'save'
                        else None
                    )
                if revision is not None:
                    print(f'Saved label {revision} for case {case.id}')
                pos = target
                break
            else:
                print('Choose next, back, skip, reveal, save or quit.')
    print('Review complete')


def _review(conn: psycopg.Connection, args: argparse.Namespace) -> None:
    if args.resume:
        review = decision_review.resume_review(conn)
        by_id = {case.id: case for case in decision_review.cases(conn, ids=review.case_ids)}
        items = [by_id[case_id] for case_id in review.case_ids if case_id in by_id]
        start = next((i for i, case in enumerate(items) if case.id == review.next_id), len(items))
    else:
        items = decision_review.select_queue(decision_review.cases(conn), args.queue, args.limit)
        start = 0
        review = None
    if args.json:
        groups = decision_review.group_ids(items)
        _json([{**case.public(), 'group_ids': groups[case.group_key]} for case in items[start:]])
        return
    if review is None:
        review = decision_review.start_review(conn, items)
    _interactive(conn, review, items, start)


def _review_command(args: argparse.Namespace) -> int:
    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            match args.decisions_command:
                case 'show':
                    _history(conn, args.id, args.json)
                case 'status':
                    _status(conn, args.days, args.json)
                case 'review':
                    if args.json:
                        with conn.transaction():
                            conn.execute('set transaction isolation level repeatable read read only')
                            _review(conn, args)
                    else:
                        _review(conn, args)
                case 'label':
                    revision = decision_review.append_label(conn, args.id, args.answer, args.reason)
                    print(f'Saved label {revision} for case {args.id}')
        return 0
    except decision_review.ReviewError as exc:
        return _error(str(exc))
    except (ValueError, OSError, TypeError, psycopg.Error):
        return _error('cannot read or update decision review')
