"""Loopback fake for the native System One endpoint."""

import json
import threading
from collections.abc import Callable
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def answers_for(body: dict[str, Any]) -> dict[str, Any]:
    answers = {}
    for name, question in body['questions'].items():
        kind = question['type']
        criteria = question.get('criteria')
        if kind == 'noul':
            answer = {'noul': 0.9, 'probabilities': {'yes': 0.9, 'no': 0.1}}
        elif kind == 'choice':
            choice = 'inspect' if 'inspect' in criteria else next(iter(criteria))
            answer = {'choice': choice, 'probabilities': {key: float(key == choice) for key in criteria}}
        else:
            answer = {
                'score': 1.5,
                'legend': {str(index): level for index, level in enumerate(criteria)},
                'probabilities': {'0': 0.0, '1': 0.5, '2': 0.5},
            }
        answers[name] = dict(answer, type=kind)
    return {'model': 'synthetic-model', 'answers': answers, 'diagnostics': {'synthetic': True}}


class FakeSystemOne:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, Any]]] = []
        self.reply: Callable[[dict[str, Any]], dict[str, Any]] = answers_for
        self.errors: dict[str, tuple[int, bytes]] = {}
        self.stall = False
        self.release = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.respond({})

            def do_POST(self) -> None:
                self.respond(json.loads(self.rfile.read(int(self.headers['Content-Length']))))

            def respond(self, body: dict[str, Any]) -> None:
                fake.requests.append((self.command, self.path, body))
                if fake.stall:
                    fake.release.wait(15)
                if self.command in fake.errors:
                    status, data = fake.errors[self.command]
                else:
                    status = 200
                    data = json.dumps(fake.reply(body)).encode() if self.command == 'POST' else b''
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                with suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write(data)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
