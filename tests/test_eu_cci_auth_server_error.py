"""HTTP 5xx on the EU CCI login and token refresh is a server error.

Responses are served at the urllib3 layer, so the real refresh and login
code runs end to end and every request that reaches the wire is recorded.
"""

import base64
import io
import json
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from Crypto.PublicKey import RSA
from urllib3 import HTTPResponse
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

from hyundai_kia_connect_api.const import REGION_EUROPE_CCI
from hyundai_kia_connect_api.exceptions import ServiceTemporaryUnavailable
from hyundai_kia_connect_api.HyundaiCciApiEU import HyundaiCciApiEU
from hyundai_kia_connect_api.KiaUvoApiEU import KiaUvoApiEU
from hyundai_kia_connect_api.Token import Token

# refresh_access_token and the password login exist twice: region 1
# (KiaUvoApiEU) and the GSPA region (the CCI classes share GspaApiEU's).
_APIS: dict[str, Callable[[], Any]] = {
    "eu": lambda: KiaUvoApiEU(region=1, brand=2, language="en"),
    "gspa": lambda: HyundaiCciApiEU(REGION_EUROPE_CCI, 2, "en"),
}

SERVER_ERROR_BODY = {"code": 9001, "message": "External service error", "errors": []}
REFRESH_PATH = "/auth/v2/token-refresh"


class Wire:
    """Queued raw HTTP responses; records each request that reached the wire.

    A request with nothing queued gets a 404, so an unexpected call (such as
    a fallback login) shows up in ``paths`` instead of crashing the test.
    """

    def __init__(self) -> None:
        self._queue: list[tuple[int, bytes, dict[str, str]]] = []
        self.paths: list[str] = []

    def queue(
        self, status: int, body: Any = None, headers: dict[str, str] | None = None
    ) -> None:
        raw = json.dumps(body).encode() if body else b""
        self._queue.append((status, raw, headers or {}))

    def serve(
        self, _conn: Any, method: str, url: str, *_: Any, **__: Any
    ) -> HTTPResponse:
        self.paths.append(urlsplit(url).path)
        status, raw, headers = self._queue.pop(0) if self._queue else (404, b"", {})
        return HTTPResponse(
            body=io.BytesIO(raw),
            headers=headers,
            status=status,
            preload_content=False,
            request_method=method,
            request_url=url,
        )


@pytest.fixture
def wire() -> Iterator[Wire]:
    w = Wire()
    with (
        patch.object(HTTPConnectionPool, "_make_request", new=w.serve),
        # Behind an HTTPS proxy, urllib3 opens the tunnel before _make_request.
        patch.object(HTTPSConnectionPool, "_prepare_proxy"),
    ):
        yield w


@pytest.fixture(params=list(_APIS))
def api(request: pytest.FixtureRequest) -> Any:
    return _APIS[request.param]()


def _certs_body() -> dict[str, Any]:
    key = RSA.generate(2048)

    def b64(value: int) -> str:
        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return {"retValue": {"kid": "kid-1", "n": b64(key.n), "e": b64(key.e)}}


def _token() -> Token:
    return Token(
        username="user@example.invalid",
        password="secret",
        access_token="Bearer ccs-at",
        refresh_token="cci-rt",
        device_id="device-1",
        cci_access_token="cci-at",
        exchangeable_token="ex-at",
        exchangeable_refresh_token="ex-rt",
        non_ccs_token="non-ccs",
        non_ccs_refresh_token="non-ccs-rt",
        id_token="id-t",
    )


def test_refresh_server_error_does_not_fall_back_to_password_login(
    api: Any, wire: Wire
) -> None:
    # No stub on login(): before the fix, the 502 fell through to a full
    # password login (authorize, certs, signin) against the failing server.
    wire.queue(502, SERVER_ERROR_BODY)

    with pytest.raises(ServiceTemporaryUnavailable, match="HTTP 502"):
        api.refresh_access_token(_token())

    assert wire.paths == [REFRESH_PATH]


def test_rejected_refresh_still_falls_back_to_login(api: Any, wire: Wire) -> None:
    wire.queue(400, {"code": 9034, "message": "credentials expired"})

    with patch.object(api, "login") as login:
        api.refresh_access_token(_token())

    assert wire.paths == [REFRESH_PATH]
    login.assert_called_once()


def test_authorize_server_error_is_not_a_credentials_error(
    api: Any, wire: Wire
) -> None:
    # Before the fix, a failed authorize left no session cookies, signin
    # bounced back to authorize and raised "returned to login page".
    wire.queue(503)
    wire.queue(200, _certs_body())
    wire.queue(302, headers={"Location": "/auth/api/v2/user/oauth2/authorize"})

    with pytest.raises(ServiceTemporaryUnavailable, match="authorize"):
        api._login_with_password("user@example.invalid", "secret", "device-1")

    assert len(wire.paths) == 1
    assert wire.paths[0].endswith("/oauth2/authorize")


@pytest.mark.parametrize("code", [9035, 9036, 9037])
def test_security_rejection_does_not_retry_other_routes_or_login(api, wire, code):
    from hyundai_kia_connect_api.exceptions import PolicyRestrictionError

    wire.queue(400, {"code": code, "message": "security rejection"})
    with pytest.raises(PolicyRestrictionError, match=str(code)):
        api.refresh_access_token(_token())
    assert wire.paths == [REFRESH_PATH]


def test_refresh_rate_limit_no_login(api, wire):
    from hyundai_kia_connect_api.exceptions import RateLimitingError

    wire.queue(429, {"code": 429}, {"Retry-After": "120"})
    with pytest.raises(RateLimitingError) as failure:
        api.refresh_access_token(_token())
    assert failure.value.retry_after == 120
    assert wire.paths == [REFRESH_PATH]


def test_expired_refresh_jwt_uses_normal_login_directly(api, wire):
    token = _token()
    payload = (
        base64.urlsafe_b64encode(json.dumps({"exp": 1}).encode()).decode().rstrip("=")
    )
    token.non_ccs_refresh_token = f"header.{payload}.signature"
    with patch.object(api, "login", return_value=token) as login:
        assert api.refresh_access_token(token) is token
    login.assert_called_once()
    assert wire.paths == []
