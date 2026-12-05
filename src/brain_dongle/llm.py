"""Structured JSON replies from an OpenAI-compatible chat server."""

import http.client
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

RESPONSE_MAX = 16 * 1024 * 1024


MAX_TOKENS = 16384
TIMEOUT = 900


class LLMError(Exception):
    """A failed chat request. The message is never the response body or the model's text."""


class Chat:
    def __init__(self, url: str, model: str, timeout: float = TIMEOUT, max_tokens: int = MAX_TOKENS) -> None:
        self.url = url
        self.model = model
        self.timeout = timeout
        self.max_tokens = max_tokens

    def complete_json(self, messages: list[dict[str, Any]], name: str, schema: dict[str, Any]) -> dict[str, Any]:
        payload = {
            'model': self.model,
            'messages': messages,
            'max_tokens': self.max_tokens,
            'response_format': {'type': 'json_schema', 'json_schema': {'name': name, 'schema': schema, 'strict': True}},
        }
        request = urllib.request.Request(
            self.url + 'chat/completions',
            data=json.dumps(payload).encode(),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(RESPONSE_MAX + 1)
        except urllib.error.HTTPError as exc:
            raise LLMError(f'HTTP {exc.code}') from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            raise LLMError(type(reason if isinstance(reason, BaseException) else exc).__name__) from None
        except (OSError, http.client.HTTPException) as exc:
            raise LLMError(type(exc).__name__) from None
        if len(raw) > RESPONSE_MAX:
            raise LLMError('bad response: too large')
        return _content(raw, schema)


def _loads(raw: str | bytes) -> Any:
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise LLMError('bad response: not JSON') from None


def _content(raw: bytes, schema: dict[str, Any]) -> dict[str, Any]:
    body = _loads(raw)
    choices = body.get('choices') if isinstance(body, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else None
    if not isinstance(choice, dict):
        raise LLMError('bad response: no content')
    if choice.get('finish_reason') == 'length':
        raise LLMError('bad response: cut off')
    message = choice.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    if not isinstance(content, str) or not content:
        raise LLMError('bad response: no content')
    result = _loads(content)
    if not isinstance(result, dict):
        raise LLMError('bad response: not JSON')
    for key in schema.get('required', []):
        if key not in result:
            raise LLMError(f'bad response: missing {key}')
    return result


_RUNNING = re.compile(r'^vllm:num_requests_running(?:\{[^}]*\})?[ \t]+(\S+)[ \t]*$', re.MULTILINE)
METRICS_MAX = 4 * 1024 * 1024


def running(url: str, timeout: float = 5) -> int | None:
    """Requests the server is running now, summed over all label sets; None when it cannot be read.

    Reads `/metrics` at the server root (not under `/v1/`). Never raises and never prints the body.
    """
    try:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.hostname:
            return None
        root = f'{parts.scheme}://{parts.netloc}/metrics'
        with urllib.request.urlopen(root, timeout=timeout) as response:
            raw = response.read(METRICS_MAX + 1)
        if len(raw) > METRICS_MAX:
            return None
        samples = _RUNNING.findall(raw.decode('utf-8', 'replace'))
        if not samples:
            return None
        total = sum(float(sample) for sample in samples)
        if not math.isfinite(total):
            return None
        return int(total)
    except (OSError, ValueError, http.client.HTTPException):
        return None
