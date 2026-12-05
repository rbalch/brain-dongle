"""A stdlib fake of the Slack Web API for tests and Try it. Run `python tests/fakeslack.py [--error CODE]`."""

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

Call = tuple[str, dict[str, Any], str | None]

AUTH_TEST = {
    'ok': True,
    'user': 'brain-dongle',
    'user_id': 'UFAKEBOT01',
    'team': 'Fake Team',
    'team_id': 'TFAKE0001',
}


class FakeSlack:
    def __init__(self, error: str | None = None, raw: bytes | None = None, status: int = 200) -> None:
        self.calls: list[Call] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(length).decode()
                if 'json' in (self.headers.get('Content-Type') or ''):
                    fields = json.loads(body or '{}')
                else:
                    fields = {k: v[0] for k, v in parse_qs(body).items()}
                if not self.path.startswith('/api/') or '/' in self.path[5:]:
                    self.send_response(404)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                method = self.path[5:]
                fake.calls.append((method, fields, self.headers.get('Authorization')))
                code, payload = 200, b''
                if raw is not None:
                    code, payload = status, raw
                elif error is not None:
                    payload = json.dumps({'ok': False, 'error': error}).encode()
                elif method == 'auth.test':
                    payload = json.dumps(AUTH_TEST).encode()
                else:
                    reply = {'ok': True, 'channel': fields.get('channel'), 'ts': '1700000000.000100'}
                    payload = json.dumps(reply).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        self._thread.start()
        self.url = f'http://127.0.0.1:{self._server.server_address[1]}/api/'

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--error')
    fake = FakeSlack(error=parser.parse_args().error)
    print(fake.url, flush=True)
    seen = 0
    while True:
        while seen < len(fake.calls):
            method, fields, _ = fake.calls[seen]
            print(method, json.dumps(fields), flush=True)
            seen += 1
        time.sleep(0.1)


if __name__ == '__main__':
    main()
