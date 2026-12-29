"""The Slack Web API client. Errors never carry the token or any response text."""

import http.client
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError, SlackClientError

# The SDK logs message bodies, socket frames and raw exceptions even before our handlers run.
PRIVATE_LOGGER = logging.getLogger('brain_dongle.slack.private')
PRIVATE_LOGGER.disabled = True

TIMEOUT = 10
ERROR_CODE = re.compile(r'[a-z_]{1,64}')
FAILURES = (SlackClientError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError)


class SlackError(Exception):
    """A Slack call failed. The message is safe to print."""


@dataclass(frozen=True)
class Identity:
    user: str
    user_id: str
    team: str


def client(token: str) -> WebClient:
    base = os.environ.get('BDONGLE_SLACK_API_URL')
    if base:
        return WebClient(
            token=token, base_url=base if base.endswith('/') else base + '/', timeout=TIMEOUT, logger=PRIVATE_LOGGER
        )
    return WebClient(token=token, timeout=TIMEOUT, logger=PRIVATE_LOGGER)


def short_error(exc: Exception) -> str:
    """The Slack error code when `exc` is a SlackApiError with a plain code, else the exception type name."""
    if isinstance(exc, SlackApiError):
        code = exc.response.get('error')
        if isinstance(code, str) and ERROR_CODE.fullmatch(code):
            return code
    return type(exc).__name__


def _error(exc: Exception) -> SlackError:
    return SlackError(short_error(exc))


def _field(reply: Any, key: str) -> str:
    value = reply.get(key)
    if not isinstance(value, str) or not value:
        raise SlackError('malformed Slack reply')
    return value


def whoami(web: WebClient) -> Identity:
    try:
        reply = web.auth_test()
        return Identity(user=_field(reply, 'user'), user_id=_field(reply, 'user_id'), team=_field(reply, 'team'))
    except FAILURES as exc:
        raise _error(exc) from None


def post(web: WebClient, channel: str, text: str) -> str:
    try:
        return _field(web.chat_postMessage(channel=channel, text=text), 'ts')
    except FAILURES as exc:
        raise _error(exc) from None
