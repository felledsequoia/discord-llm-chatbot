import pytest

from bot import url_classifier


@pytest.mark.asyncio
async def test_detect_url_content_type_returns_none_on_403_and_does_not_raise(
    monkeypatch,
) -> None:
    captured: dict = {}

    class _Resp:
        status_code = 403
        headers = {"content-type": "text/html", "content-length": "123"}

    class _Client:
        def __init__(self, *args, **kwargs) -> None:
            captured["headers"] = kwargs.get("headers")

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def head(self, url: str):
            return _Resp()

    def _fake_client(*args, **kwargs):
        return _Client(*args, **kwargs)

    monkeypatch.setattr(url_classifier.httpx, "AsyncClient", _fake_client)

    ct, cl = await url_classifier.detect_url_content_type("https://example.com")

    assert ct is None
    assert cl is None
    assert captured.get("headers") == url_classifier.URL_HTTP_HEADERS


@pytest.mark.asyncio
async def test_download_url_to_temp_applies_url_http_headers(monkeypatch) -> None:
    captured: dict = {}

    class _StreamResp:
        headers = {"content-length": "3"}

        def raise_for_status(self) -> None:
            return None

        async def aiter_bytes(self, chunk_size: int = 65536):
            yield b"abc"

    class _StreamCtx:
        async def __aenter__(self):
            return _StreamResp()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _Client:
        def __init__(self, *args, **kwargs) -> None:
            captured["headers"] = kwargs.get("headers")

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def stream(self, method: str, url: str):
            return _StreamCtx()

    monkeypatch.setattr(url_classifier.httpx, "AsyncClient", _Client)

    path, err = await url_classifier.download_url_to_temp("https://example.com/file.pdf")

    assert err is None
    assert path is not None
    assert captured.get("headers") == url_classifier.URL_HTTP_HEADERS
    path.unlink(missing_ok=True)
