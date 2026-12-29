"""Tests for utils.raise_for_http_status."""

import pytest
import requests

from hyundai_kia_connect_api.exceptions import (
    APIError,
    AuthenticationError,
    AuthenticationSigninError,
    RateLimitingError,
    ServiceTemporaryUnavailable,
)
from hyundai_kia_connect_api.utils import raise_for_http_status


def _response(status: int, body: str = "") -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body.encode()
    return response


@pytest.mark.parametrize("status", [200, 202, 204])
def test_any_2xx_passes(status: int) -> None:
    raise_for_http_status(_response(status), "call")


def test_expected_status_passes_and_200_fails() -> None:
    raise_for_http_status(_response(302), "signin", expected=302)
    with pytest.raises(APIError):
        raise_for_http_status(_response(200), "signin", expected=302)


@pytest.mark.parametrize(
    ("status", "error", "raised"),
    [
        (400, APIError, APIError),
        (404, AuthenticationSigninError, AuthenticationSigninError),
        (401, APIError, AuthenticationError),
        (401, AuthenticationSigninError, AuthenticationSigninError),
        (429, AuthenticationError, RateLimitingError),
        (500, APIError, ServiceTemporaryUnavailable),
        (503, AuthenticationError, ServiceTemporaryUnavailable),
    ],
)
def test_status_maps_to_exception(
    status: int, error: type[Exception], raised: type[Exception]
) -> None:
    with pytest.raises(raised) as exc_info:
        raise_for_http_status(_response(status, "x" * 300), "Login", error=error)
    assert type(exc_info.value) is raised
    assert str(exc_info.value) == f"Login failed: HTTP {status} — {'x' * 200}"
