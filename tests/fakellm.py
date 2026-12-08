"""A stdlib fake of an OpenAI-compatible `POST /v1/chat/completions` server, for tests and Try it.

Run `python tests/fakellm.py [--mode MODE] [--replies FILE.json] [--delay S] [--fail-from N] [--cut-when TEXT]
[--fail-when TEXT]`: line one is the URL, then `request <name>` per chat request.

`cut_when` / `fail_when` act per request: a request whose text contains the marker gets a reply cut off
(`finish_reason: length`) or an HTTP 500. Every other request is answered as usual.

It also serves `GET /metrics` like vLLM: `vllm:num_requests_running` is `fake.running` (other users) plus the chat
requests in flight here. A request leaves the in-flight count before its reply is written.
"""

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODES = ('500', 'nonjson', 'badcontent', 'nocontent', 'cutoff', 'hang', 'nometrics')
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
    'judge': {'shows': True, 'says_everywhere': False, 'why': 'fake'},
    'remember': {
        'lesson': 'Run make check before every push.',
        'kind': 'workflow',
        'scope_type': 'global',
        'scope_value': None,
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
    def __init__(
        self,
        mode: str | None = None,
        replies: dict[str, Any] | None = None,
        echo: bool = False,
        delay: float = 0.0,
        fail_from: int | None = None,
        cut_when: str | None = None,
        fail_when: str | None = None,
    ) -> None:
        assert mode is None or mode in MODES
        self.requests: list[dict[str, Any]] = []
        self.replies = replies if replies is not None else {}
        self.release = threading.Event()
        self.delay = delay
        self.fail_from = fail_from
        self.cut_when = cut_when
        self.fail_when = fail_when
        self.running = 0
        self.in_flight = 0
        self.max_in_flight = 0
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path != '/metrics' or mode == 'nometrics':
                    self._send(404, b'{}')
                    return
                with fake.lock:
                    total = float(fake.running + fake.in_flight)
                line = f'vllm:num_requests_running{{engine="0",model_name="fake"}} {total}\n'
                self._send(200, line.encode(), 'text/plain')

            def do_POST(self) -> None:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
                with fake.lock:
                    fake.requests.append(body)
                    number = len(fake.requests)
                    fake.in_flight += 1
                    fake.max_in_flight = max(fake.max_in_flight, fake.in_flight)
                self.counted = True
                try:
                    self._chat(body, number)
                finally:
                    self._leave()

            def _leave(self) -> None:
                with fake.lock:
                    if getattr(self, 'counted', False):
                        fake.in_flight -= 1
                        self.counted = False

            def _chat(self, body: dict[str, Any], number: int) -> None:
                name = (body.get('response_format') or {}).get('json_schema', {}).get('name', '')
                if echo:
                    print(f'request {name}', flush=True)
                if self.path != '/v1/chat/completions':
                    self._send(404, b'{}')
                    return
                if mode == 'hang':
                    fake.release.wait()
                    return
                if fake.delay:
                    time.sleep(fake.delay)
                text = _joined(body)
                if (
                    mode == '500'
                    or (fake.fail_from is not None and number >= fake.fail_from)
                    or (fake.fail_when is not None and fake.fail_when in text)
                ):
                    self._send(500, json.dumps({'error': BODY_MARKER}).encode())
                    return
                if mode == 'nonjson':
                    self._send(200, f'<html>{BODY_MARKER}</html>'.encode())
                    return
                content: Any = json.dumps(pick(fake.replies, name, text))
                finish = 'stop'
                if mode == 'badcontent':
                    content = f'not json {BODY_MARKER}'
                elif mode == 'nocontent':
                    content = None
                elif mode == 'cutoff' or (fake.cut_when is not None and fake.cut_when in text):
                    finish = 'length'
                choice = {'index': 0, 'message': {'role': 'assistant', 'content': content}, 'finish_reason': finish}
                self._send(200, json.dumps({'choices': [choice]}).encode())

            def _send(self, code: int, payload: bytes, kind: str = 'application/json') -> None:
                self._leave()  # the in-flight count drops before the reply is written
                self.send_response(code)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)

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
    parser.add_argument('--delay', type=float, default=0.0)
    parser.add_argument('--fail-from', type=int)
    parser.add_argument('--cut-when')
    parser.add_argument('--fail-when')
    args = parser.parse_args()
    replies = None
    if args.replies:
        with open(args.replies) as f:
            replies = json.load(f)
    fake = FakeLLM(
        args.mode,
        replies,
        echo=True,
        delay=args.delay,
        fail_from=args.fail_from,
        cut_when=args.cut_when,
        fail_when=args.fail_when,
    ).start()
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
