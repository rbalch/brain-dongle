"""`bdongle serve`: run the HTTP daemon that hands lessons to agents on any host."""

import argparse
import sys
from typing import Any

import uvicorn

from brain_dongle import config, secrets, server


def _fail(message: str) -> int:
    print(f'bdongle serve: {message}', file=sys.stderr)
    return 1


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    try:
        token = secrets.load(cfg).serve_token
    except secrets.SecretsError as exc:
        return _fail(str(exc))
    if token is None:
        return _fail('no serve_token in secrets')
    host = args.host if args.host is not None else cfg.serve_host
    port = args.port if args.port is not None else cfg.serve_port
    app = server.build_app(cfg, token)
    print(f'listening on {host}:{port}', file=sys.stderr, flush=True)
    uvicorn.run(app, host=host, port=port, log_level='warning', proxy_headers=False)
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('serve', help='run the HTTP server agents call for lessons')
    parser.add_argument('--host', help='address to listen on (default: serve_host in config)')
    parser.add_argument('--port', type=int, help='port to listen on (default: serve_port in config)')
    parser.set_defaults(handler=run)
