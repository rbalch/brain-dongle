"""`bdongle lessons`: list the lessons the reflector learned, and show one with its history."""

import argparse
import sys
from typing import Any, LiteralString, cast

from psycopg import sql

from brain_dongle import config, db, lessons, llm
from brain_dongle.commands.episodes import format_line
from brain_dongle.commands.show import _fmt, clean
from brain_dongle.episodes import EpisodeRow
from brain_dongle.reflect import KINDS, SCOPES

STATUSES = ('candidate', 'live', 'killed', 'replaced')
HIDDEN = ('killed', 'replaced')


def _scope(scope_type: str, scope_value: str | None) -> str:
    return clean(scope_type) + (f':{clean(scope_value)}' if scope_value else '')


def _list(args: argparse.Namespace) -> int:
    cfg = config.load()
    cond, params = ['true'], []
    if args.status:
        cond.append('l.status = %s')
        params.append(args.status)
    elif not args.all:
        cond.append('l.status <> all(%s)')
        params.append(list(HIDDEN))
    if args.kind:
        cond.append('l.kind = %s')
        params.append(args.kind)
    with db.connect(cfg.database_url) as conn:
        rows = conn.execute(
            sql.SQL(
                'select l.id, l.status, l.kind, l.scope_type, l.scope_value, l.rule,'
                " count(e.*) filter (where e.stance = 'support') as support,"
                " count(e.*) filter (where e.stance = 'contradict') as contradict"
                ' from lessons l left join lesson_evidence e on e.lesson_id = l.id'
                ' where {} group by l.id order by support desc, l.id'
            ).format(sql.SQL(cast(LiteralString, ' and '.join(cond)))),
            params,
        ).fetchall()
        seen = lessons.sightings_many(conn, [r[0] for r in rows])
    for lesson_id, status, kind, scope_type, scope_value, rule, support, contradict in rows:
        n = seen[lesson_id]
        print(
            f'#{lesson_id} {clean(status)} {clean(kind)} [{_scope(scope_type, scope_value)}] {clean(rule)}'
            f' (+{support}/-{contradict}, {lessons.count(n.sessions, "session")}, {lessons.count(n.days, "day")},'
            f' {lessons.count(n.repos, "repo")})'
        )
    return 0


def _show(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        head = conn.execute(
            'select id, status, kind, scope_type, scope_value, rule, human_edited, supersedes_id,'
            ' (select id from lessons n where n.supersedes_id = l.id order by n.id limit 1)'
            ' from lessons l where id = %s',
            (args.id,),
        ).fetchone()
        if head is None:
            print(f'bdongle lessons: no lesson {args.id}', file=sys.stderr)
            return 1
        lesson_id, status, kind, scope_type, scope_value, rule, edited, supersedes, replaced_by = head
        events = conn.execute(
            'select at, action, episode_id, detail from lesson_events where lesson_id = %s order by at, id',
            (lesson_id,),
        ).fetchall()
        evidence = conn.execute(
            'select e.stance, x.id, x.started_at, s.source, s.host, x.project, x.turns, x.tool_calls, x.corrections,'
            ' x.ask_text, e.verdict, e.why from lesson_evidence e join episodes x on x.id = e.episode_id'
            ' join sessions s on s.id = x.session_id where e.lesson_id = %s order by x.id',
            (lesson_id,),
        ).fetchall()
        seen = lessons.sightings(conn, lesson_id)
        why_not = lessons.qualifies(conn, lesson_id) if status == 'candidate' else None
    print(f'#{lesson_id} {clean(status)} {clean(kind)} [{_scope(scope_type, scope_value)}]')
    print(clean(rule))
    rejected = f', {seen.rejected} rejected' if seen.rejected else ''
    print(
        f'sightings: {lessons.count(seen.episodes, "episode")}, {lessons.count(seen.sessions, "session")},'
        f' {lessons.count(seen.days, "day")}, {lessons.count(seen.repos, "repo")}, {seen.contradicts} contradicts'
        + rejected
    )
    if why_not:
        print(f'not live yet: {why_not}')
    if edited:
        print('edited by hand')
    if supersedes is not None:
        print(f'supersedes #{supersedes}')
    if replaced_by is not None:
        print(f'replaced by #{replaced_by}')
    print('events:')
    for at, action, episode_id, detail in events:
        episode = f' episode {episode_id}' if episode_id is not None else ''
        extra = f': {clean(detail)}' if detail else ''
        print(f'{_fmt(at)} {clean(action)}{episode}{extra}')
    print('evidence:')
    for stance, *episode, verdict, why in evidence:
        row = EpisodeRow(*episode)
        line = format_line(row)
        if row.started_at is not None:
            local = row.started_at.astimezone().strftime('%Y-%m-%d %H:%M')
            line = line.replace(_fmt(row.started_at), local, 1)
        if verdict == 'shown':
            line += ' ✓'
        elif verdict == 'rejected':
            line += f' ✗ {clean(why)}' if why else ' ✗'
        print(('+ ' if stance == 'support' else '- ') + line)
    return 0


def _scope_arg(text: str) -> tuple[str, str | None]:
    scope_type, sep, value = text.partition(':')
    scope_type, value = scope_type.strip(), value.strip()
    if scope_type not in SCOPES:
        raise argparse.ArgumentTypeError(f'scope type must be one of {", ".join(SCOPES)}')
    if scope_type == 'global':
        if sep:
            raise argparse.ArgumentTypeError('global takes no value')
        return 'global', None
    if not value:
        raise argparse.ArgumentTypeError(f'{scope_type} needs a value, as {scope_type}:NAME')
    return scope_type, value


def _rule_arg(text: str) -> str:
    if not text.strip():
        raise argparse.ArgumentTypeError('rule must not be empty')
    return text


def _edit(args: argparse.Namespace) -> int:
    if args.rule is None and args.kind is None and args.scope is None and args.status is None:
        print('bdongle lessons: nothing to edit', file=sys.stderr)
        return 2
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        try:
            changed = lessons.edit(conn, args.id, rule=args.rule, kind=args.kind, scope=args.scope, status=args.status)
        except lessons.LessonNotFound:
            print(f'bdongle lessons: no lesson {args.id}', file=sys.stderr)
            return 1
        except ValueError as exc:
            print(f'bdongle lessons: {exc}', file=sys.stderr)
            return 1
    print(f'edited #{args.id}: {", ".join(changed)}' if changed else f'#{args.id} unchanged')
    return 0


def _kill(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        try:
            result = lessons.kill(conn, args.id, args.reason)
        except lessons.LessonNotFound:
            print(f'bdongle lessons: no lesson {args.id}', file=sys.stderr)
            return 1
    print(f'killed #{args.id}' if result == 'killed' else f'#{args.id} was {result}')
    return 0


def _rescope(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        rows = lessons.rescope(conn, args.apply)
    for r in rows:
        label = f'#{r.lesson_id} {clean(r.status)} {clean(r.scope_type)}:{clean(r.old, limit=60)}'
        if r.outcome == 'left':
            print(f'{label} → left (no place)')
        elif r.outcome == 'skipped':
            print(f'{label} → skipped (changed)')
        else:
            print(f'{label} → {clean(r.scope_type)}:{clean(r.new)}')
    changed = sum(r.outcome == 'change' for r in rows)
    left = sum(r.outcome == 'left' for r in rows)
    print(f'{"rescoped" if args.apply else "would rescope"} {changed}, left {left}')
    return 0


def _requalify(args: argparse.Namespace) -> int:
    cfg = config.load()
    chat = None
    if cfg.judge:
        if cfg.llm_url is None or cfg.llm_model is None:
            print('bdongle lessons: judge is on but llm_url and llm_model are not configured', file=sys.stderr)
            return 1
        chat = llm.Chat(cfg.llm_url, cfg.llm_model)
    with db.connect(cfg.database_url) as conn:
        try:
            rows = lessons.requalify(conn, args.apply, chat=chat, model=cfg.llm_model)
        except llm.LLMError as exc:
            print(f'bdongle lessons: {exc}', file=sys.stderr)
            return 1
        live = conn.execute("select count(*) from lessons where status = 'live'").fetchone()
    assert live is not None
    for r in rows:
        label = f'#{r.lesson_id} {clean(r.kind)} [{_scope(r.scope_type, r.scope_value)}] {clean(r.rule, limit=60)}'
        if r.outcome == 'skipped':
            print(f'{label} → skipped (changed)')
        else:
            print(f'{label} → candidate ({clean(r.reason)})')
    demoted = sum(r.outcome == 'demote' for r in rows)
    print(f'{"demoted" if args.apply else "would demote"} {demoted}')
    print(f'kept {live[0] - (0 if args.apply else demoted)} live')
    return 0


def _help(parser: argparse.ArgumentParser) -> Any:
    def handler(args: argparse.Namespace) -> int:
        parser.print_help()
        return 2

    return handler


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('lessons', help='list and show the lessons learned from corrections')
    parser.set_defaults(handler=_help(parser))
    sub = parser.add_subparsers(dest='lessons_command', metavar='<subcommand>')
    listing = sub.add_parser('list', help='list lessons, most supported first')
    listing.add_argument('--status', choices=STATUSES, help='only this status (killed and replaced show when named)')
    listing.add_argument('--kind', choices=KINDS, help='only this kind')
    listing.add_argument('--all', action='store_true', help='include killed and replaced lessons')
    listing.set_defaults(handler=_list)
    show = sub.add_parser('show', help='print one lesson with its events and evidence')
    show.add_argument('id', type=int)
    show.set_defaults(handler=_show)
    editing = sub.add_parser('edit', help='change a lesson by hand; the reflector will not rewrite it')
    editing.add_argument('id', type=int)
    editing.add_argument('--rule', type=_rule_arg, help='the new rule text')
    editing.add_argument('--kind', choices=KINDS, help='the new kind')
    editing.add_argument('--scope', type=_scope_arg, metavar='TYPE[:VALUE]', help='global, or repo|org|language:NAME')
    editing.add_argument(
        '--status', choices=('candidate', 'live'), help='candidate or live (live revives a killed one)'
    )
    editing.set_defaults(handler=_edit)
    killing = sub.add_parser('kill', help='veto a lesson; the reflector will never revive it')
    killing.add_argument('id', type=int)
    killing.add_argument('--reason', help='why, kept in the lesson history')
    killing.set_defaults(handler=_kill)
    rescoping = sub.add_parser('rescope', help='repair stored scopes that name no place (lists unless --apply)')
    rescoping.add_argument('--apply', action='store_true', help='write the changes')
    rescoping.set_defaults(handler=_rescope)
    requalifying = sub.add_parser(
        'requalify', help='move live lessons that fail the promotion bar back to candidate (lists unless --apply)'
    )
    requalifying.add_argument('--apply', action='store_true', help='write the changes')
    requalifying.set_defaults(handler=_requalify)
