"""Inspect and review decisions, and probe the System One deployment."""

import argparse
import curses
import json
import sys
from time import monotonic

import psycopg

from brain_dongle import (
    approval_gate,
    config,
    db,
    decision_extract,
    decision_night,
    decision_outcomes,
    decision_policy,
    decision_review,
    decision_scores,
    decision_screen,
    review_menu,
    systemone,
)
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
        transport = approval_gate.model_transport(cfg)
        origin = cfg.decision_url if transport.kind != 'blocked' else 'model'
        print(
            f'{origin} model={clean(cfg.decision_model)} status=ok elapsed={elapsed:.1f} ms\n'
            f'{transport.report()}\n'
            'Hook transport is checked separately for each observation.\n'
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
    listing.add_argument('--kind', choices=['approval', 'screen', *decision_review.ADVICE_CHOICES], required=True)
    listing.add_argument('--limit', type=int, default=10)
    listing.add_argument('--json', action='store_true')
    listing.set_defaults(handler=_inspect)
    show = commands.add_parser('show', help='show an observed decision case or a lesson outcome')
    show.add_argument('id', type=_show_id, help='numeric decision ID or outcome:ID from decisions outcomes')
    show.add_argument('--json', action='store_true')
    show.add_argument('--history', action='store_true', help='include original outcome and all label revisions')
    show.set_defaults(handler=_show)

    outcomes = commands.add_parser('outcomes', help='inspect advisory served lesson outcomes')
    outcomes.add_argument('--days', type=_positive, default=30, help='include lessons served in the last N days')
    outcomes.add_argument('--refresh', action='store_true', help='ask System One to evaluate new settled episodes')
    outcomes.add_argument('--json', action='store_true', help='print counts and case IDs as JSON')
    outcomes.set_defaults(handler=_outcomes)

    extract = commands.add_parser('extract', help='extract coding choices from settled episodes')
    extract.add_argument('--through', required=True, help='include evidence through this local day (YYYY-MM-DD)')
    extract.add_argument('--dry-run', action='store_true', help='score candidates and report counts without writes')
    extract.set_defaults(handler=_extract)

    status = commands.add_parser('status', help='count cases, review queues and labeled accuracy')
    status.add_argument('--days', type=_positive, default=30, help='include cases from the last N days (default 30)')
    status.add_argument('--json', action='store_true', help='print counts as JSON')
    status.set_defaults(handler=_review_command)

    preview = commands.add_parser('recap', help='inspect pending nightly counts without posting')
    preview.add_argument('--preview', action='store_true', required=True, help='print aggregate decision counts only')
    preview.set_defaults(handler=_review_command)

    review = commands.add_parser(
        'review',
        help='review a fixed queue of decision cases',
        epilog='Interactive actions: next, back, skip, reveal, save [ANSWER], quit. '
        'Save records your answer for the case. Advisory labels leave lessons unchanged.',
    )
    review.add_argument('--limit', type=_positive, default=10, help='case limit for a new queue (default 10)')
    review.add_argument(
        '--queue',
        choices=['false-approvals', 'audit', 'policy', *decision_review.ADVICE_CHOICES],
        help='choose approval cases, policy suggestions, or evidence and merge disagreements',
    )
    review.add_argument('--json', action='store_true', help='print a read-only, redacted queue for joint review')
    review.add_argument('--resume', action='store_true', help='continue at the saved case in the existing queue')
    review.set_defaults(handler=_review_command)

    label = commands.add_parser('label', help='append a reviewed answer or correction')
    label.add_argument('id', type=int)
    label.add_argument('--answer', required=True, help='one of the choices shown for the case')
    label.add_argument('--reason', help='private reason for the reviewed answer')
    label.add_argument('--general', action='store_true', help='confirm reviewed general coding behavior may be shared')
    label.add_argument('--reply', metavar='EVIDENCE_ID', help='verify linked human reply text as a training target')
    label.set_defaults(handler=_review_command)
    _register_policy_commands(commands)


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
                if result['kind'] == decision_extract.KIND:
                    with conn.transaction():
                        conn.execute('set transaction isolation level repeatable read read only')
                        case = decision_review.get_case(conn, args.id)
                        result.update(
                            evidence=case.evidence,
                            revision_id=case.row['case_revision_id'],
                            review=decision_review.case_review(conn, case),
                            linked_reply=decision_extract.linked_reply(conn, case.evidence),
                        )
        print(json.dumps(result, default=str, indent=None if args.json else 2))
        return 0
    except (ValueError, OSError, psycopg.Error):
        return _error('cannot inspect decisions')


def _extract(args: argparse.Namespace) -> int:
    try:
        cutoff = decision_extract.parse_cutoff(args.through)
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            counts = decision_extract.extract(conn, cfg, cutoff, dry_run=args.dry_run)
    except decision_extract.ExtractError as exc:
        return _error(str(exc))
    except (ValueError, OSError, TypeError, psycopg.Error):
        return _error('cannot extract coding choices')
    prefix = 'Dry run' if args.dry_run else 'Extraction'
    print(prefix + ' — ' + ', '.join(f'{label} {counts[label]}' for label in decision_extract.COUNTS))
    return int(bool(counts['model errors']))


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('must be at least 1')
    return number


def _show_id(value: str) -> int | str:
    try:
        number = int(value.removeprefix(decision_outcomes.CASE_PREFIX))
    except ValueError:
        raise argparse.ArgumentTypeError('expected a numeric decision ID or outcome:ID') from None
    return f'{decision_outcomes.CASE_PREFIX}{number}' if value.startswith(decision_outcomes.CASE_PREFIX) else number


def _show(args: argparse.Namespace) -> int:
    if isinstance(args.id, int):
        return _review_command(args) if args.history else _inspect(args)
    if args.history:
        return _error('--history applies to observed decision cases')
    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            result = decision_outcomes.show(conn, int(args.id.removeprefix(decision_outcomes.CASE_PREFIX)))
        if result is None:
            return _error('unknown lesson outcome')
        print(json.dumps(result, default=str, indent=None if args.json else 2))
        return 0
    except (ValueError, OSError, psycopg.Error):
        return _error('cannot inspect lesson outcome')


def _json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=True))


def _facts(case: decision_review.Case, related: list[int]) -> None:
    evidence = case.evidence
    print(f'Case {case.id} ({clean(case.row["kind"])}) at {case.row["created_at"].isoformat()}')
    if case.advisory:
        print(f'  Episode {evidence["episode_id"]}, lesson {evidence["lesson_id"] or "unknown"}')
        if evidence.get('nearby_lesson_id') is not None:
            print(f'  Nearby lesson {evidence["nearby_lesson_id"]}')
    for key in ('command', 'description', 'cwd'):
        if evidence.get(key) is not None:
            print(f'  {key}: {clean(evidence[key])}')
    if case.coding:
        print(f'  {clean(evidence["category"])}: {clean(evidence["state"]["question"])}')
        for turn in evidence['state']['turns']:
            print(f'  {turn["role"]}: {clean(turn["text"])}')
        for option in evidence['options']:
            print(f'  {option["id"]}: {clean(option["text"])}')
    else:
        print(f'  Choices: {", ".join(case.choices) or "unavailable"}')
    if len(related) > 1:
        print(f'  Related cases: {", ".join(map(str, related))}')


def _reveal(conn: psycopg.Connection, case: decision_review.Case) -> None:
    if case.advisory:
        evidence = case.evidence
        print(f'  Prediction: {case.prediction or "unknown"}')
        print(f'  Recorded decision: {evidence["actual"]} ({evidence["comparison"]})')
        print(f'  Reviewed answer: {case.label or "unknown"}')
        print(f'  Evidence: bdongle decisions show {case.id}')
        return
    score = case.probability
    if case.coding:
        outcome = case.evidence['outcome']
        print(f'  Prediction: {case.prediction or "unknown"}')
        print(f'  Outcome: {outcome["kind"]}, option {outcome["option"] or "unknown"}')
        if outcome['evidence_id']:
            print(f'  Later human evidence: {clean(outcome["evidence_id"])}')
            if linked := decision_extract.linked_reply(conn, case.evidence):
                print(f'  Reply: {clean(linked)}')
        print(f'  Reviewed choice: {case.label or "unknown"}')
        return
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
    _reveal(conn, case)
    print('  Label history:')
    for row in rows:
        prior = f' revises {row["prior_id"]}' if row['prior_id'] is not None else ''
        reason = f' — {clean(row["reason"])}' if row['reason'] else ''
        print(f'    {row["id"]} {row["created_at"].isoformat()} {row["source"]} {clean(row["answer"])}{prior}{reason}')
    if not rows:
        print('    No labels')


def _status(conn: psycopg.Connection, days: int, as_json: bool, *, nightly: bool, cfg: config.Config) -> None:
    report = decision_review.status(decision_review.cases(conn, days=days), days)
    report['nightly'] = decision_night.status(conn, enabled=nightly)
    report['model_transport'] = approval_gate.model_transport(cfg).report()
    report['hook_transport'] = 'checked separately for each observation'
    if as_json:
        _json(report)
        return
    print(report['model_transport'])
    print('Hook transport: ' + report['hook_transport'])
    print(f'Last {days} days: {report["total"]} cases, {report["labeled"]} labeled, {report["unknown"]} unknown')
    for kind, count in sorted(report['by_kind'].items()):
        print(f'  {kind}: {count}')
    accuracy = report['accuracy']
    rate = f'{accuracy:.1%} ({report["correct"]}/{report["scored"]})' if accuracy is not None else 'unavailable'
    print(f'Accuracy: {rate}. Errors: {report["errors"]}. Labeled cases excluded from scoring: {report["excluded"]}.')
    print('Review queues: ' + ', '.join(f'{queue} {count}' for queue, count in report['queues'].items()))
    for stage, item in report['nightly'].items():
        print(
            f'Nightly {stage}: processed {item["processed"]}, changed {item["changed"]}, errors {item["errors"]}, '
            f'last success {item["last_success"] or "none"}, skip {item["skip_reason"] or "none"}'
        )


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
    terminal = sys.stdin.isatty() and sys.stdout.isatty()
    while pos < len(items):
        case = items[pos]
        if terminal and case.row['kind'] == 'approval':
            pos, quit_review = _approval_screen(conn, review, items, pos)
            if quit_review:
                print(f'Saved position at case {items[pos].id}')
                return
            continue
        _facts(case, groups[case.group_key])
        while True:
            reply = _ask('[next/back/skip/reveal/save/quit] ')
            if reply is None or reply == 'quit':
                print(f'Saved position at case {case.id}')
                return
            action, _, answer = reply.partition(' ')
            if case.row['kind'] == 'approval' and action in case.choices and not answer:
                action, answer = 'save', action
            if action == 'reveal':
                _reveal(conn, decision_review.get_case(conn, case.id))
            elif action in ('back', 'next', 'skip', 'save'):
                reason = None
                if action == 'save' and not answer:
                    question = 'Would you delegate?' if case.row['kind'] == 'approval' else 'Which option?'
                    answer = _ask(f'{question} [{"/".join(case.choices)}] ')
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


def _approval_screen(
    conn: psycopg.Connection, review: decision_review.Review, items: list[decision_review.Case], pos: int
) -> tuple[int, bool]:
    first, last = pos, pos + 1
    while first > 0 and items[first - 1].row['kind'] == 'approval':
        first -= 1
    while last < len(items) and items[last].row['kind'] == 'approval':
        last += 1
    contexts, displays, answers, notes = [], [], {}, {}
    for index, item in enumerate(items[first:last]):
        case = decision_review.get_case(conn, item.id)
        evidence, outcome = case.evidence, case.outcome
        contexts.append(
            review_menu.Context(
                'Approval',
                clean(case.row['host']) or 'unknown',
                clean(evidence.get('project')) or 'unknown',
                clean(evidence.get('branch')) or 'unknown',
                clean(evidence.get('cwd'), full=True) or 'unknown',
                case.row['created_at'].strftime('%H:%M:%S'),
                'unknown',
                (),
                '',
            )
        )
        report = (
            f'Automatic: {outcome["automatic"] or "none"} · Human click: {outcome["human"] or "unknown"}'
            f' · Inferred: {outcome["inferred"] or "unknown"}'
        )
        displays.append(
            review_menu.CaseDisplay(
                str(case.id),
                clean(evidence.get('description'), full=True),
                clean(evidence.get('command'), full=True) or 'unknown',
                report,
                case.prediction.title() if case.prediction else 'Unknown',
                f'P(Allow) {case.probability:.1%}' if case.probability is not None else '',
            )
        )
        if case.label in case.choices:
            answers[index] = case.choices.index(case.label)

    boundary = False

    def update(following: int, answer: str | None = None, reason: str | None = None):
        nonlocal pos, boundary
        target = first + following
        if target < 0:
            return False
        with conn.transaction():
            decision_review.advance(conn, review, items[pos].id, items[target].id if target < len(items) else None)
            if answer is not None:
                decision_review.append_label(conn, items[pos].id, answer, reason)
        pos = target
        boundary = following < 0 or target >= last
        return boundary

    def save(index: int, pick: int, reason: str | None, following: int):
        choices = items[first + index].choices
        update(following, choices[pick] if pick < len(choices) else None, reason)

    review_menu.run_saved(
        review_menu.SavedData(displays, contexts, operational=True),
        start=pos - first,
        answers=answers,
        notes=notes,
        skipped=set(),
        save=save,
        move=update,
    )
    return pos, not boundary


def _review(conn: psycopg.Connection, args: argparse.Namespace) -> None:
    if args.queue == 'policy':
        if args.resume:
            raise decision_review.ReviewError('the policy queue is read-only and has no saved position')
        entries = decision_review.policy_queue(conn, args.limit)
        if args.json:
            _json(entries)
        for entry in entries if not args.json else []:
            if entry['kind'] == 'audit':
                print(f'Approval audit, case {entry["id"]}')
            else:
                ids = ', '.join(str(case_id) for case_id in entry['case_ids'])
                print(f'Policy suggestion, cases {ids}. {entry["suggestion"]}')
        return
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
                    _status(conn, args.days, args.json, nightly=cfg.decision_nightly, cfg=cfg)
                case 'recap':
                    for line in decision_night.pending(conn):
                        print(line)
                case 'review':
                    if args.json:
                        with conn.transaction():
                            _review(conn, args)
                    else:
                        _review(conn, args)
                case 'label':
                    revision = decision_review.append_label(
                        conn, args.id, args.answer, args.reason, general=args.general, verified_reply_id=args.reply
                    )
                    print(f'Saved label {revision} for case {args.id}')
        return 0
    except decision_review.ReviewError as exc:
        return _error(str(exc))
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, TypeError, curses.error, psycopg.Error):
        return _error('cannot read or update decision review')


def _register_policy_commands(commands: argparse._SubParsersAction) -> None:
    policy = commands.add_parser('policy', help='inspect, edit, and publish decision policy versions')
    actions = policy.add_subparsers(dest='policy_action', required=True)
    listing = actions.add_parser('list', help='list stock, draft and effective versions')
    listing.add_argument('--json', action='store_true')
    show = actions.add_parser('show', help='show the immutable draft and effective status')
    show.add_argument('id', type=_positive)
    show.add_argument('--json', action='store_true')
    edit = actions.add_parser('edit', help='edit a private JSON draft using VISUAL or EDITOR')
    edit.add_argument('--from', dest='from_id', type=_positive, required=True)
    diff = actions.add_parser('diff', help='compare version text and comparable replay outcomes')
    diff.add_argument('ids', nargs=2, type=_positive, metavar='ID')
    for verb, description in (
        ('activate', 'publish a scored version with an explicit threshold'),
        ('rollback', 'restore a previously activated version'),
    ):
        action = actions.add_parser(verb, help=description)
        action.add_argument('id', type=_positive)
    policy.set_defaults(handler=_policy_cli)

    replay = commands.add_parser('replay', help='simulate approval decisions on frozen validation cases')
    replay.add_argument('--kind', choices=['approval'], required=True)
    replay.add_argument('--policy', type=_positive, required=True, help='immutable policy version ID')
    replay.add_argument('--set', choices=['validation'], required=True, help='reuse the frozen validation set')
    replay.add_argument(
        '--profile',
        choices=decision_scores.PROFILES,
        default='policy',
        help='score the stock policy, the selected policy, or the selected policy with earlier memory',
    )
    replay.add_argument('--refresh', action='store_true', help='freeze a new cohort with current reviewed revisions')
    replay.set_defaults(handler=_policy_cli)

    compare = commands.add_parser(
        'compare', help='compare approval replays or both models on the same gold screen inputs'
    )
    mode = compare.add_mutually_exclusive_group(required=True)
    mode.add_argument('--runs', nargs=2, type=_positive, metavar=('A', 'B'))
    mode.add_argument('--kind', choices=['screen'])
    compare.add_argument('--models', choices=['inkling,systemone'], help='models to compare on the gold screen')
    compare.add_argument('--set', choices=['gold'], help='labeled episodes to use for the screen')
    compare.add_argument('--policy', type=_positive, help='screen policy ID (default stock)')
    compare.add_argument('--json', action='store_true')
    compare.set_defaults(handler=_policy_cli)

    score = commands.add_parser('score', help='score an approval replay or System One against gold screen labels')
    score.add_argument('--kind', choices=['approval', 'screen'], required=True)
    score.add_argument('--set', choices=['gold'], help='labeled episodes to use for the screen')
    score.add_argument('--policy', type=_positive, help='screen policy ID (default stock)')
    score.add_argument('--misses', action='store_true', help='include case IDs and reasons for misses and errors')
    score.add_argument('--json', action='store_true')
    score.set_defaults(handler=_policy_cli)

    screen = commands.add_parser('screen', help='change the policy used by nightly System One screening')
    screen_actions = screen.add_subparsers(dest='screen_action', required=True)
    enable = screen_actions.add_parser('enable', help='confirm a scored policy for dream with decision_screen enabled')
    enable.add_argument('--policy', type=_positive, required=True, help='scored policy with a screen threshold')
    screen_actions.add_parser('disable', help='confirm a return to the full Inkling screen')
    screen.set_defaults(handler=_policy_cli)


def _policy_render(row: dict) -> None:
    state = 'active' if row['active'] else 'replayed' if row['replayed'] else 'draft'
    print(f'Policy {row["id"]}  {row["version"]}  {state}')


def _print_score(report: dict) -> None:
    accuracy = report['accuracy']
    rate = f'{accuracy:.1%} ({report["correct"]}/{report["scored"]})' if accuracy is not None else 'unavailable'
    print(
        f'Simulated run {report["id"]}, policy {report["policy_id"]}, {report["profile"]}, '
        f'{clean(report["model"])}, cohort {report["cohort_id"]}'
    )
    print(
        f'{report["kind"]} sample {report["total"]}, labeled {report["labeled"]}, unknown {report["unknown"]}, '
        f'stale label revisions {report["stale"]}'
    )
    print(
        f'Known false approvals {report["false_allows"]}, simulated prompts saved {report["saved_prompts"]}, '
        f'abstentions {report["abstentions"]}, conflicts {report["conflicts"]}, errors {report["errors"]}'
    )
    print(f'Delegation accuracy {rate}')
    for band in report['calibration']:
        if band['count']:
            close = ']' if band['upper'] == 1 else ')'
            print(
                f'  P(yes) [{band["lower"]:.1f}, {band["upper"]:.1f}{close}, sample {band["count"]}, '
                f'mean {band["mean_probability"]:.1%}, reviewed allow {band["reviewed_allow_rate"]:.1%}'
            )
    for row in report.get('misses', []):
        error = f', {row["error"]}' if row['error'] else ''
        print(f'  Case {row["case_id"]}, reviewed {row["reviewed"] or "unknown"}, simulated {row["route"]}{error}')


def _print_comparison(report: dict) -> None:
    _print_score(report['left'])
    _print_score(report['right'])
    print(f'Changed decisions {report["changed"]}')
    for row in report['changes']:
        print(f'  Case {row["case_id"]}, {row["before"]} → {row["after"]}')


def _policy_action(conn: psycopg.Connection, args: argparse.Namespace) -> None:
    match args.policy_action:
        case 'list':
            rows = decision_policy.listing(conn)
            if args.json:
                _json([{key: value for key, value in row.items() if key != 'draft'} for row in rows])
            else:
                for row in rows:
                    _policy_render(row)
        case 'show':
            row = decision_policy.get(conn, args.id)
            if args.json:
                _json(row)
            else:
                _policy_render(row)
                print(json.dumps(row['draft'], ensure_ascii=True, indent=2, sort_keys=True))
        case 'edit':
            new_id = decision_policy.edit(conn, args.from_id)
            print('Edit canceled.' if new_id is None else f'Saved immutable policy {new_id}')
        case 'diff':
            first, second = (decision_policy.get(conn, id_) for id_ in args.ids)
            print(decision_policy.diff(first, second))
            report = decision_scores.policy_comparison(conn, *args.ids)
            if report is None:
                print('Changed decisions, conflicts and sample sizes unavailable without a shared scored cohort.')
            else:
                _print_comparison(report)
        case 'activate' | 'rollback':
            row = decision_policy.get(conn, args.id)
            active = decision_policy.effective(conn)
            previous = active['id'] if active else None
            run_id = decision_policy.activation_run(conn, args.id, args.policy_action)
            facts = conn.execute('select profile, model from decision_runs where id = %s', (run_id,)).fetchone()
            assert facts is not None
            profile, model = facts
            draft = row['draft']
            print(
                f'{args.policy_action.capitalize()} policy {args.id} using replay {run_id} '
                f'({profile}, {clean(model)}), '
                f'replacing {previous if previous is not None else "no active policy"}. '
                f'Delegate threshold {draft["thresholds"]["delegate"]}, '
                f'deadline {draft["deadline_seconds"]} seconds, memory limit {draft["memory"]["limit"]}.'
            )
            if _ask('Type yes to confirm: ') != 'yes':
                print('Change canceled.')
                return
            decision_policy.publish(
                conn, args.id, args.policy_action, run_id, active['activation_id'] if active else None
            )
            print(f'Effective policy {args.id}')


def _print_screen(report: dict, *, misses: bool, compare: bool) -> None:
    print(f'Gold screen cohort {report["cohort_id"]}, missing {len(report["missing"])}')
    if report['missing']:
        print(f'  Missing episodes {", ".join(map(str, report["missing"]))}')
    for model in report['models']:
        counts = model['counts']
        durable, durable_total = model['durable_recall']
        pushback, pushback_total = model['pushback_recall']
        durable_recall = f'{durable}/{durable_total}' if durable_total else 'unavailable'
        pushback_recall = f'{pushback}/{pushback_total}' if pushback_total else 'unavailable'
        print(
            f'{model["provider"]} ({clean(model["model"])}), score {model["id"]}, policy {model["policy_id"]}, '
            f'count {model["count"]}, none {counts["none"]}, remember {counts["remember"]}, '
            f'pushback {counts["pushback"]}, unknown {model["unknown"]}, {model["elapsed_ms"]:.1f} ms'
        )
        print(f'  durable recall {durable_recall}, pushback recall {pushback_recall}')
        if misses:
            for case in model['misses']:
                print(f'  {case["episode_id"]}: expected {case["expected"]}, predicted {case["choice"] or "unknown"}')
    if compare:
        print(f'disagreements {len(report["disagreements"])}')
        for case in report['disagreements']:
            print(f'  {case["episode_id"]}: Inkling {case["inkling"]}, System One {case["systemone"]}')


def _screen_action(conn: psycopg.Connection, cfg: config.Config, args: argparse.Namespace) -> None:
    previous = decision_policy.screen_activation_id(conn)
    score_id = None
    if args.screen_action == 'enable':
        if cfg.decision_model is None:
            raise decision_policy.PolicyError('decision_url and decision_model are required to enable screening')
        score_id, threshold = decision_policy.screen_activation_run(conn, args.policy, cfg.decision_model)
        print(
            f'Enable nightly System One screening using policy {args.policy}, gold score {score_id}, '
            f'model {clean(cfg.decision_model)} and P(none) threshold {threshold}.'
        )
    else:
        print('Disable nightly System One screening and restore the full Inkling path for new episodes.')
    if _ask('Type yes to confirm: ') != 'yes':
        print('Change canceled.')
        return
    decision_policy.set_screen_activation(conn, score_id, previous)
    if score_id is not None:
        print('Nightly screen enabled. Dream also requires decision_screen = true in config.')
    else:
        print('Nightly screen disabled.')


def _run_screen(conn: psycopg.Connection, cfg: config.Config, args: argparse.Namespace, *, compare: bool) -> None:
    if args.set != 'gold':
        raise decision_policy.PolicyError('screen evaluation requires --set gold')
    if compare and args.models != 'inkling,systemone':
        raise decision_policy.PolicyError('screen comparison requires --models inkling,systemone')
    report = decision_screen.evaluate(conn, cfg, args.policy, compare=compare)
    if args.json:
        _json(report)
    else:
        _print_screen(report, misses=compare or args.misses, compare=compare)


def _policy_cli(args: argparse.Namespace) -> int:
    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            match args.decisions_command:
                case 'policy':
                    _policy_action(conn, args)
                case 'replay':
                    run_id = decision_scores.replay(
                        conn,
                        cfg,
                        policy_id=args.policy,
                        kind=args.kind,
                        name=args.set,
                        profile=args.profile,
                        refresh=args.refresh,
                    )
                    print(f'Simulated run {run_id}')
                case 'screen':
                    _screen_action(conn, cfg, args)
                case 'compare' if args.kind == 'screen':
                    _run_screen(conn, cfg, args, compare=True)
                case 'score' if args.kind == 'screen':
                    _run_screen(conn, cfg, args, compare=False)
                case 'compare':
                    if args.models is not None or args.set is not None or args.policy is not None:
                        raise decision_policy.PolicyError('--models, --set and --policy require --kind screen')
                    report = decision_scores.compare(conn, *args.runs)
                    if args.json:
                        print(json.dumps(report, ensure_ascii=True, default=str))
                    else:
                        _print_comparison(report)
                case 'score':
                    if args.set is not None or args.policy is not None:
                        raise decision_policy.PolicyError('--set and --policy require --kind screen')
                    report = decision_scores.score(conn, args.kind, args.misses)
                    if args.json:
                        print(json.dumps(report, ensure_ascii=True, default=str))
                    else:
                        _print_score(report)
        return 0
    except decision_policy.PolicyError as exc:
        return _error(str(exc))
    except (ValueError, OSError, TypeError, psycopg.Error):
        return _error('cannot read, score or update decision policies')


def _outcomes(args: argparse.Namespace) -> int:
    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            if args.refresh:
                if cfg.decision_url is None or cfg.decision_model is None:
                    return _error('decision_url and decision_model are not configured')
                client = systemone.SystemOneClient(cfg.decision_url, cfg.decision_model, timeout=REQUEST_TIMEOUT)
                decision_outcomes.refresh(conn, client, args.days)
            result = decision_outcomes.report(conn, args.days)
        if args.json:
            _json(result)
        else:
            print(f'Advisory lesson outcomes for the past {args.days} days')
            print(f'Opportunities: {result["opportunities"]}')
            for name, count in result['outcomes'].items():
                print(f'  {name}: {count}')
            print(f'No opportunity: {result["no_opportunity"]}')
            print(f'Applicability unknown: {result["unknown"]}')
            if result['case_ids']:
                print(f'Case IDs: {", ".join(result["case_ids"])}')
        return 0
    except (ValueError, OSError, TypeError, psycopg.Error):
        return _error('cannot read or evaluate lesson outcomes')
