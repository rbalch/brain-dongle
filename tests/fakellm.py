"""A stdlib fake of an OpenAI-compatible `POST /v1/chat/completions` server, for tests and Try it.

Run `python tests/fakellm.py [--mode MODE] [--replies FILE.json]`: line one is the URL, then `request <name>` per
request.
"""

import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODES = ('500', 'nonjson', 'badcontent', 'nocontent', 'cutoff', 'hang')
BODY_MARKER = 'FAKE-BODY-MUST-NOT-LEAK'
DEFAULTS: dict[str, dict[str, Any]] = {
    'screen': {'signal': 'none', 'why': 'fake'},
    'lesson': {
        'is_correction': False,
        'lesson': '',
        'kind': 'behavior',
        'scope_type': 'global',
        'scope_value': '',
        'why': 'fake',
    },
}


def _joined(body: dict[str, Any]) -> str:
    return '\n'.join(str(m.get('content', '')) for m in body.get('messages', []))


def pick(replies: dict[str, Any], name: str, text: str) -> dict[str, Any]:
    entry = replies.get(name)
    if isinstance(entry, dict):
        return entry
    if isinstance(entry, list):
        for rule in entry:
            if rule.get('contains') is None or rule['contains'] in text:
                return rule['reply']
    return DEFAULTS.get(name, {})


class FakeLLM:
    def __init__(self, mode: str | None = None, replies: dict[str, Any] | None = None, echo: bool = False) -> None:
        assert mode is None or mode in MODES
        self.requests: list[dict[str, Any]] = []
        self.replies = replies if replies is not None else {}
        self.release = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
                fake.requests.append(body)
                name = (body.get('response_format') or {}).get('json_schema', {}).get('name', '')
                if echo:
                    print(f'request {name}', flush=True)
                if self.path != '/v1/chat/completions':
                    self._send(404, b'{}')
                    return
                if mode == 'hang':
                    fake.release.wait()
                    return
                if mode == '500':
                    self._send(500, json.dumps({'error': BODY_MARKER}).encode())
                    return
                if mode == 'nonjson':
                    self._send(200, f'<html>{BODY_MARKER}</html>'.encode())
                    return
                content: Any = json.dumps(pick(fake.replies, name, _joined(body)))
                finish = 'stop'
                if mode == 'badcontent':
                    content = f'not json {BODY_MARKER}'
                elif mode == 'nocontent':
                    content = None
                elif mode == 'cutoff':
                    finish = 'length'
                choice = {'index': 0, 'message': {'role': 'assistant', 'content': content}, 'finish_reason': finish}
                self._send(200, json.dumps({'choices': [choice]}).encode())

            def _send(self, code: int, payload: bytes) -> None:
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.server.server_address[1]}/v1/'

    def names(self) -> list[str]:
        return [r['response_format']['json_schema']['name'] for r in self.requests]

    def start(self) -> 'FakeLLM':
        self.thread.start()
        return self

    def stop(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=MODES)
    parser.add_argument('--replies')
    args = parser.parse_args()
    replies = None
    if args.replies:
        with open(args.replies) as f:
            replies = json.load(f)
    fake = FakeLLM(args.mode, replies, echo=True).start()
    print(fake.url, flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        fake.stop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
