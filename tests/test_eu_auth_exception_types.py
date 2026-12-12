"""Check typed EU authentication errors and CCS exchange failures."""

import datetime as dt
from unittest.mock import MagicMock, patch

import pytest

from hyundai_kia_connect_api.exceptions import (
    AuthenticationBlockedError,
    AuthenticationCciTokenExchangeError,
    AuthenticationCcsTokenExchangeError,
    AuthenticationCertificateError,
    AuthenticationError,
    AuthenticationInvalidCredentialsError,
    AuthenticationRedirectError,
    AuthenticationSigninError,
    AuthenticationTokenExchangeError,
    AuthenticationTokenExpiredError,
    ServiceTemporaryUnavailable,
)
from hyundai_kia_connect_api.HyundaiCciApiEU import HyundaiCciApiEU


@pytest.mark.parametrize(
    "error_type",
    [
        AuthenticationBlockedError,
        AuthenticationCciTokenExchangeError,
        AuthenticationCcsTokenExchangeError,
        AuthenticationInvalidCredentialsError,
        AuthenticationTokenExpiredError,
        AuthenticationCertificateError,
        AuthenticationRedirectError,
        AuthenticationSigninError,
        AuthenticationTokenExchangeError,
    ],
)
def test_child_error_is_authentication_error(
    error_type: type[AuthenticationError],
) -> None:
    assert issubclass(error_type, AuthenticationError)


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (200, AuthenticationCcsTokenExchangeError),  # 200 without a CCS token
        # A server error is not a failed authentication stage.
        (503, ServiceTemporaryUnavailable),
    ],
)
def test_ccs_exchange_failure_has_typed_exception(
    status: int, error_type: type[Exception]
) -> None:
    api = HyundaiCciApiEU(region=9, brand=2, language="en")
    response = MagicMock(status_code=status, text="upstream failure")
    response.json.return_value = {}

    with (
        patch.object(api, "_cci_fp_headers", return_value={}),
        patch("hyundai_kia_connect_api.cci_auth.requests.post", return_value=response),
        pytest.raises(error_type),
    ):
        api._exchange_ccs_token("test-device", "access", "non-ccs", "exchangeable")


def test_expired_ccs_token_has_typed_exception() -> None:
    api = HyundaiCciApiEU(region=9, brand=2, language="en")
    token = MagicMock(
        access_token="Bearer test",
        valid_until=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=2),
    )

    with pytest.raises(AuthenticationTokenExpiredError):
        api._validate_ccs_token(token)
