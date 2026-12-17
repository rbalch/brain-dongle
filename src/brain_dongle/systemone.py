"""Client for the native System One API."""

import asyncio
import http.client as http_client
import ipaddress
import json
import math
import socket
import threading
from contextlib import suppress
from time import monotonic
from typing import Any, TypeGuard

import httpx2

from brain_dongle.approval_transport import Transport, TransportBlocked, verify_peer

MAX_INPUT_TOKENS = 32_767
MAX_OPTIONS = 256
MAX_QUESTIONS = 512
PROBABILITY_TOLERANCE = 1e-5


class SystemOneError(RuntimeError):
    """Transport, HTTP status, or response validation failure."""


def _expected_keys(question: dict[str, Any]) -> list[str]:
    kind, criteria = question.get('type'), question.get('criteria')
    if kind == 'noul':
        return ['yes', 'no']
    if kind == 'choice' and isinstance(criteria, dict) and criteria:
        if len(criteria) > MAX_OPTIONS:
            raise ValueError(f'System One accepts at most {MAX_OPTIONS} options per question')
        return list(criteria)
    if kind == 'score' and isinstance(criteria, list) and len(criteria) >= 2:
        if len(criteria) > MAX_OPTIONS:
            raise ValueError(f'System One accepts at most {MAX_OPTIONS} options per question')
        return [str(index) for index in range(len(criteria))]
    raise ValueError('System One needs a noul, a choice with options, or a score with ordered levels')


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, abs_tol=PROBABILITY_TOLERANCE)


def _in_range(value: object, maximum: int) -> TypeGuard[int | float]:
    # The bounds also exclude NaN and infinities. Check before arithmetic on untrusted numbers.
    return (type(value) is int or type(value) is float) and 0 <= value <= maximum


def _validate_answer(question: dict[str, Any], keys: list[str], answer: object) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get('type') != question['type']:
        raise SystemOneError('System One reply has a missing answer or wrong answer type')
    probabilities = answer.get('probabilities')
    if not isinstance(probabilities, dict) or probabilities.keys() != set(keys):
        raise SystemOneError('System One answer has the wrong probability keys')
    if not all(_in_range(value, 1) for value in probabilities.values()) or not _close(
        math.fsum(probabilities.values()), 1
    ):
        raise SystemOneError('System One answer has invalid probabilities')
    kind = question['type']
    clean = {'type': kind, 'probabilities': probabilities}
    if kind == 'noul':
        yes = answer.get('noul')
        if not _in_range(yes, 1) or not _close(yes, probabilities['yes']):
            raise SystemOneError('System One answer has an inconsistent noul probability')
        clean['noul'] = probabilities['yes']
    elif kind == 'choice':
        winner = answer.get('choice')
        if (
            not isinstance(winner, str)
            or winner not in probabilities
            or not _close(probabilities[winner], max(probabilities.values()))
        ):
            raise SystemOneError('System One answer has an invalid winning choice')
        clean['choice'] = winner
    else:
        legend = dict(zip(keys, question['criteria'], strict=True))
        if answer.get('legend') != legend:
            raise SystemOneError('System One answer has the wrong score legend')
        score = answer.get('score')
        expected = math.fsum(int(key) * probabilities[key] for key in keys)
        if not _in_range(score, len(keys) - 1) or not _close(score, expected):
            raise SystemOneError('System One answer has an inconsistent score')
        clean.update(score=score, legend=legend)
    return clean


class SystemOneClient:
    def __init__(self, base_url: str, model: str, *, timeout: float = 5.0, transport: Transport | None = None) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('System One timeout must be positive and finite')
        self.base_url = base_url.rstrip('/')
        self.model = model
        self.timeout = timeout
        self.transport = transport

    def _tailnet_request(self, method: str, path: str, body: dict[str, Any] | None, ends_at: float) -> bytes:
        assert self.transport is not None
        transport = self.transport

        def remaining() -> float:
            value = ends_at - monotonic()
            if value <= 0:
                raise TimeoutError
            return value

        family = socket.AF_INET6 if ipaddress.ip_address(transport.address).version == 6 else socket.AF_INET
        if not hasattr(socket, 'SO_BINDTODEVICE'):
            raise TransportBlocked('Tailscale interface binding unavailable')
        with socket.socket(family, socket.SOCK_STREAM) as sock:

            def expire() -> None:
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                    sock.close()

            timer = threading.Timer(remaining(), expire)
            timer.daemon = True
            timer.start()
            try:
                sock.settimeout(remaining())
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b'tailscale0\0')
                verify_peer(transport, ends_at)
                sock.settimeout(remaining())
                sock.connect((transport.address, transport.port))
                verify_peer(transport, ends_at)
                sock.settimeout(remaining())
                conn = http_client.HTTPConnection(transport.hostname, transport.port, timeout=remaining())
                conn.sock = sock
                data = json.dumps(body).encode() if body is not None else None
                remaining()
                conn.request(
                    method, path, body=data, headers={'Host': transport.host_header, 'Content-Type': 'application/json'}
                )
                response = conn.getresponse()
                if not 200 <= response.status < 300:
                    raise SystemOneError(f'System One {method} {path}: HTTP {response.status}')
                return response.read() if method == 'POST' else b''
            finally:
                timer.cancel()

    async def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> bytes:
        try:
            if self.transport and self.transport.kind == 'tailscale':
                ends_at = monotonic() + self.timeout
                async with asyncio.timeout(self.timeout):
                    return await asyncio.to_thread(self._tailnet_request, method, path, body, ends_at)
            async with (
                asyncio.timeout(self.timeout),
                httpx2.AsyncClient(trust_env=False, follow_redirects=False, timeout=self.timeout) as http,
                http.stream(
                    method,
                    (self.transport.url if self.transport else self.base_url) + path,
                    json=body,
                    headers={'Host': self.transport.host_header} if self.transport else None,
                    extensions={'sni_hostname': self.transport.hostname} if self.transport else None,
                ) as response,
            ):
                if not response.is_success:
                    detail = ' (request exceeds service limits)' if response.status_code == 413 else ''
                    raise SystemOneError(f'System One {method} {path}: HTTP {response.status_code}{detail}')
                return await response.aread() if method == 'POST' else b''
        except (TimeoutError, httpx2.TimeoutException):
            raise SystemOneError(f'System One {method} {path}: request timed out') from None
        except TransportBlocked as exc:
            raise SystemOneError(str(exc)) from None
        except (httpx2.RequestError, httpx2.InvalidURL, OSError, http_client.HTTPException):
            raise SystemOneError(f'System One {method} {path}: connection failed') from None

    def health(self) -> None:
        asyncio.run(self._request('GET', '/health'))

    def ask(self, state: Any, questions: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return asyncio.run(self.ask_async(state, questions))

    async def ask_async(self, state: Any, questions: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        body = self.request_body(state, questions)
        if not 1 <= len(questions) <= MAX_QUESTIONS:
            raise ValueError(f'System One needs between 1 and {MAX_QUESTIONS} questions')
        keys = {name: _expected_keys(question) for name, question in questions.items()}
        raw = await self._request('POST', '/v1/systemone', body)
        try:
            reply = json.loads(raw)
        except (ValueError, RecursionError):
            raise SystemOneError('System One reply is invalid JSON') from None
        if not isinstance(reply, dict) or reply.get('model') != self.model:
            raise SystemOneError('System One reply does not match the configured model')
        answers = reply.get('answers')
        if not isinstance(answers, dict) or answers.keys() != questions.keys():
            raise SystemOneError('System One reply has the wrong answer names')
        return {name: _validate_answer(question, keys[name], answers[name]) for name, question in questions.items()}

    def request_body(self, state: Any, questions: dict[str, dict[str, Any]]) -> dict[str, Any]:
        return {'state': state, 'model': self.model, 'questions': questions}
