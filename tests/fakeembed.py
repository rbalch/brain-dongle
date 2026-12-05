"""A stdlib fake of an OpenAI-compatible `POST /v1/embeddings` server, for tests and Try it.

Run `python tests/fakeembed.py [--mode MODE] [--fail-from N]`: line one is the URL, then one line per request.
"""

import argparse
import hashlib
import json
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DIMS = 2048
MODES = (
    '500',
    'nonjson',
    'wronglen',
    'short',
    'nodata',
    'noembedding',
    'noindex',
    'nan',
    'big',
    'bigint',
    'deep',
    'hang',
)
BODY_MARKER = 'FAKE-BODY-MUST-NOT-LEAK'


def vector(text: str, dims: int = DIMS) -> list[float]:
    """Deterministic floats in [-1, 1) derived from the text's hash."""
    out: list[float] = []
    block = 0
    while len(out) < dims:
        digest = hashlib.sha256(f'{block}:{text}'.encode()).digest()
        out.extend(v / 2**31 - 1.0 for (v,) in struct.iter_unpack('>I', digest))
        block += 1
    return out[:dims]


class FakeEmbed:
    def __init__(
        self,
        mode: str | None = None,
        fail_from: int | None = None,
        echo: bool = False,
        fixed: dict[str, list[float]] | None = None,
    ) -> None:
        assert mode is None or mode in MODES
        self.requests: list[dict[str, Any]] = []
        self.inputs: list[str] = []
        self.fixed = fixed if fixed is not None else {}
        self.release = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length) or b'{}')
                fake.requests.append(body)
                fake.inputs.extend(body.get('input', []))
                if echo:
                    print(f'request model={body.get("model")} inputs={len(body.get("input", []))}', flush=True)
                if self.path != '/v1/embeddings':
                    self._send(404, b'{}')
                    return
                n = len(fake.requests)
                if mode == 'hang':
                    fake.release.wait()
                    return
                if mode == '500' or (fail_from is not None and n >= fail_from):
                    self._send(500, json.dumps({'error': BODY_MARKER}).encode())
                    return
                if mode == 'nonjson':
                    self._send(200, f'<html>{BODY_MARKER}</html>'.encode())
                    return
                if mode == 'deep':
                    self._send(200, b'[' * 100000)
                    return
                texts = body['input']
                data: list[dict[str, Any]] = [
                    {'object': 'embedding', 'index': i, 'embedding': fake.fixed.get(t) or vector(t)}
                    for i, t in enumerate(texts)
                ]
                # Out of order on purpose: clients must sort by `index`.
                data.reverse()
                if mode == 'wronglen':
                    data[0]['embedding'] = data[0]['embedding'][:-1]
                elif mode == 'short':
                    data = data[:-1]
                elif mode == 'noembedding':
                    del data[0]['embedding']
                elif mode == 'nan':
                    data[0]['embedding'][3] = float('nan')
                elif mode == 'big':
                    data[0]['embedding'][3] = 70000.0
                elif mode == 'bigint':
                    data[0]['embedding'][3] = 10**400
                elif mode == 'noindex':
                    del data[0]['index']
                payload: dict[str, Any] = {'object': 'list', 'model': body.get('model'), 'data': data}
                if mode == 'nodata':
                    payload = {'object': 'list', 'note': BODY_MARKER}
                self._send(200, json.dumps(payload).encode())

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
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.server.server_address[1]}/v1/'

    def start(self) -> 'FakeEmbed':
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
    parser.add_argument('--fail-from', type=int)
    args = parser.parse_args()
    fake = FakeEmbed(args.mode, args.fail_from, echo=True).start()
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
