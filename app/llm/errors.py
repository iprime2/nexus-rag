"""Turns an SDK exception into a ``ProviderError`` event (GD3's fallback rule).

Retryable: 408, 409, 429 and every 5xx (529 is Anthropic's "overloaded"),
timeouts and lost connections. Everything else (400, 401, 403, 404, 422)
would fail the same way on the next try or the next provider.

Both SDKs share these exception names; the message never includes the
provider's response body, so no request text ends up in logs.
"""

import anthropic
import openai

from app.llm.models import ProviderError

_RETRYABLE_STATUSES = frozenset({408, 409, 429})

STATUS_ERRORS = (openai.APIStatusError, anthropic.APIStatusError)
CONNECTION_ERRORS = (openai.APIConnectionError, anthropic.APIConnectionError)  # incl. timeouts


def from_status(status: int) -> ProviderError:
    return ProviderError(
        message=f"The model API answered HTTP {status}.",
        retryable=status in _RETRYABLE_STATUSES or status >= 500,
        status=status,
    )


def from_connection(error: Exception) -> ProviderError:
    return ProviderError(
        message=f"The model API could not be reached ({type(error).__name__}).", retryable=True
    )
