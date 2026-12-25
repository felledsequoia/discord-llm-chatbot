"""The X API says how long to wait. That number must reach whoever retries."""

import httpx
import pytest

from bot.exceptions import APIError
from bot.x_api_client import XApiClient


async def test_the_wait_the_x_api_asks_for_is_passed_on() -> None:
    client = XApiClient(bearer_token=None, timeout_ms=500)
    answer = httpx.Response(429, headers={"retry-after": "17"}, content=b"{}", request=httpx.Request("GET", "https://api.twitter.com/2/tweets/123"))
    try:
        with pytest.raises(APIError) as error:
            await client._raise_for_status(answer)
    finally:
        await client.aclose()
    assert error.value.retry_after_seconds == 17
