from collections.abc import Iterator

import pytest

from brain_dongle import llm
from brain_dongle.llm import Chat, LLMError
from tests.fakellm import BODY_MARKER, FakeLLM

SCHEMA = {
    'type': 'object',
    'properties': {'signal': {'type': 'string'}, 'why': {'type': 'string'}},
    'required': ['signal', 'why'],
}
MESSAGES = [{'role': 'system', 'content': 'sys'}, {'role': 'user', 'content': 'hello'}]


def serve(mode: str | None = None, replies: dict | None = None) -> Iterator[FakeLLM]:
    server = FakeLLM(mode, replies).start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def fake() -> Iterator[FakeLLM]:
    yield from serve(replies={'screen': {'signal': 'none', 'why': 'fine'}})


def test_request_shape_and_result(fake: FakeLLM) -> None:
    chat = Chat(fake.url, 'fake-llm')
    assert chat.complete_json(MESSAGES, 'screen', SCHEMA) == {'signal': 'none', 'why': 'fine'}
    (request,) = fake.requests
    assert request['model'] == 'fake-llm'
    assert request['max_tokens'] == 16384
    assert request['messages'] == MESSAGES
    assert request['response_format'] == {
        'type': 'json_schema',
        'json_schema': {'name': 'screen', 'schema': SCHEMA, 'strict': True},
    }


@pytest.mark.parametrize(
    ('mode', 'message'),
    [
        ('500', 'HTTP 500'),
        ('nonjson', 'bad response: not JSON'),
        ('badcontent', 'bad response: not JSON'),
        ('nocontent', 'bad response: no content'),
        ('cutoff', 'bad response: cut off'),
    ],
)
def test_failures_are_one_short_message(mode: str, message: str) -> None:
    for fake in serve(mode, {'screen': {'signal': 'none', 'why': 'x'}}):
        with pytest.raises(LLMError) as caught:
            Chat(fake.url, 'm').complete_json(MESSAGES, 'screen', SCHEMA)
        assert str(caught.value) == message
        assert BODY_MARKER not in str(caught.value)


def test_missing_required_key() -> None:
    for fake in serve(replies={'screen': {'signal': 'none'}}):
        with pytest.raises(LLMError, match=r'^bad response: missing why$'):
            Chat(fake.url, 'm').complete_json(MESSAGES, 'screen', SCHEMA)


@pytest.mark.parametrize('reply', [[1, 2], 'text', 3])
def test_content_that_is_not_an_object(reply: object) -> None:
    for fake in serve(replies={'screen': [{'reply': reply}]}):
        with pytest.raises(LLMError, match=r'^bad response: not JSON$'):
            Chat(fake.url, 'm').complete_json(MESSAGES, 'screen', SCHEMA)


def test_too_large_response(monkeypatch: pytest.MonkeyPatch, fake: FakeLLM) -> None:
    monkeypatch.setattr('brain_dongle.llm.RESPONSE_MAX', 10)
    with pytest.raises(LLMError, match=r'^bad response: too large$'):
        Chat(fake.url, 'm').complete_json(MESSAGES, 'screen', SCHEMA)


def test_refused_connection() -> None:
    server = FakeLLM().start()
    url = server.url
    server.stop()
    with pytest.raises(LLMError, match=r'^ConnectionRefusedError$'):
        Chat(url, 'm').complete_json(MESSAGES, 'screen', SCHEMA)


def test_hang_times_out_with_the_exception_type() -> None:
    for fake in serve('hang'):
        with pytest.raises(LLMError, match=r'^TimeoutError$'):
            Chat(fake.url, 'm', timeout=1).complete_json(MESSAGES, 'screen', SCHEMA)


def test_defaults_are_named_constants() -> None:
    assert llm.MAX_TOKENS == 16384
    assert llm.TIMEOUT == 900
    chat = Chat('http://x/', 'm')
    assert (chat.max_tokens, chat.timeout) == (16384, 900)


def test_given_max_tokens_reaches_the_request(fake: FakeLLM) -> None:
    Chat(fake.url, 'm', max_tokens=123).complete_json(MESSAGES, 'screen', SCHEMA)
    (request,) = fake.requests
    assert request['max_tokens'] == 123
