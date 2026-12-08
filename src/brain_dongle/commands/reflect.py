"""`bdongle reflect`: run the reflector on one episode and print what it makes of it."""

import argparse
import sys
from typing import Any

import psycopg

from brain_dongle import config, db, embed, lessons, llm, reflect
from brain_dongle.commands.show import clean


class _Recording(llm.Chat):
    """A chat that remembers each request's messages, for `--prompt`."""

    def __init__(self, url: str, model: str) -> None:
        super().__init__(url, model)
        self.sent: list[tuple[str, list[dict[str, Any]]]] = []

    def complete_json(self, messages: list[dict[str, Any]], name: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.sent.append((name, messages))
        return super().complete_json(messages, name, schema)


def _print_prompts(sent: list[tuple[str, list[dict[str, Any]]]]) -> None:
    for name, messages in sent:
        print(f'--- prompt {name} ---')
        for message in messages:
            print(f'[{clean(message.get("role"))}]')
            print(clean(message.get('content'), full=True))


def _print_result(r: reflect.Reflection, stored: bool, full: bool) -> None:
    print(f'episode {r.episode_id} {clean(r.model)} {clean(r.prompt_version)}{" (stored)" if stored else ""}')
    print(f'signal {clean(r.signal)}: {clean(r.why, full=full)}')
    if not r.is_correction:
        print('lesson no')
        return
    scope = clean(r.scope_type)
    if r.scope_value:
        scope += ':' + clean(r.scope_value, full=full)
    label = 'lesson yes (pushback)' if r.signal == 'pushback' else 'lesson yes'
    print(f'{label}: {clean(r.kind)} [{scope}] {clean(r.lesson, full=full)}')


NOT_STORED = 'lesson not stored: embed_url and embed_model are not configured'


def _lesson_line(conn: psycopg.Connection, cfg: config.Config, chat: llm.Chat, r: reflect.Reflection) -> str | None:
    """Apply a saved correction as a lesson; the line to print, or None for a non-correction."""
    if not r.is_correction:
        return None
    if cfg.embed_url is None or cfg.embed_model is None:
        return NOT_STORED
    embedder = embed.Embedder(cfg.embed_url, cfg.embed_model)
    if cfg.judge:  # the judge promotes, so a reinforce only adds evidence
        applied = lessons.apply(conn, chat, embedder, cfg.embed_model, r, promote=False)
    else:
        applied = lessons.apply(conn, chat, embedder, cfg.embed_model, r)
    if applied is None:
        return 'lesson already applied'
    return f'lesson {applied.action} #{applied.lesson_id} ({applied.status})'


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    if cfg.llm_url is None or cfg.llm_model is None:
        print('bdongle reflect: llm_url and llm_model are not configured', file=sys.stderr)
        return 1
    with db.connect(cfg.database_url) as conn:
        ctx = reflect.load(conn, args.episode)
        if ctx is None:
            print(f'bdongle reflect: no episode {args.episode}', file=sys.stderr)
            return 1
        if not args.again:
            found = reflect.get(conn, args.episode, cfg.llm_model)
            if found is not None:
                _print_result(found, True, args.prompt)
                chat = _Recording(cfg.llm_url, cfg.llm_model)
                return _finish(conn, cfg, chat, found, args)
        chat = _Recording(cfg.llm_url, cfg.llm_model)
        try:
            result = reflect.reflect(chat, ctx)
        except llm.LLMError as exc:
            print(f'bdongle reflect: {exc}', file=sys.stderr)
            return 1
        if not args.dry_run:
            reflect.save(conn, result)
        line, error = _apply(conn, cfg, chat, result, args)
        if args.prompt:
            _print_prompts(chat.sent)
        _print_result(result, False, args.prompt)
    return _report(line, error)


def _apply(
    conn: psycopg.Connection, cfg: config.Config, chat: llm.Chat, r: reflect.Reflection, args: argparse.Namespace
) -> tuple[str | None, str | None]:
    if args.dry_run:
        return None, None
    try:
        return _lesson_line(conn, cfg, chat, r), None
    except (llm.LLMError, embed.EmbedError) as exc:
        return None, str(exc)


def _report(line: str | None, error: str | None) -> int:
    if error is not None:
        print(f'bdongle reflect: {error}', file=sys.stderr)
        return 1
    if line is not None:
        print(line)
    return 0


def _finish(
    conn: psycopg.Connection, cfg: config.Config, chat: _Recording, found: reflect.Reflection, args: argparse.Namespace
) -> int:
    line, error = _apply(conn, cfg, chat, found, args)
    if args.prompt:
        if chat.sent:
            _print_prompts(chat.sent)
        else:
            print('stored result; no request was sent, so there is no prompt (use --again to resend)')
    return _report(line, error)


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('reflect', help='run the reflector on one episode')
    parser.add_argument('episode', type=int, help='episode id')
    parser.add_argument('--dry-run', action='store_true', help='print the result without saving it')
    parser.add_argument('--again', action='store_true', help='ask the model again even if a result is stored')
    parser.add_argument('--prompt', action='store_true', help='print each request before the result')
    parser.set_defaults(handler=run)
