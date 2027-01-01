"""Tests for HyundaiCciApiEU._login_with_password(), login() flow, refresh_access_token(),
_get_stamp(), and _fetch_user_id()."""

import datetime as dt
import json
import logging
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from hyundai_kia_connect_api.const import (
    CCI_TOKEN_REFRESH_MARGIN_SECONDS,
    DISTANCE_UNITS,
    ENGINE_TYPES,
)
from hyundai_kia_connect_api.exceptions import (
    APIError,
    AuthenticationBlockedError,
    AuthenticationCciTokenExchangeError,
    AuthenticationCertificateError,
    AuthenticationError,
    AuthenticationRedirectError,
    AuthenticationSigninError,
    RateLimitingError,
    ServiceTemporaryUnavailable,
)
from hyundai_kia_connect_api.gspa.cipher_keys import compute_x_stamp
from hyundai_kia_connect_api.GspaApiEU import GspaApiEU, _parse_valet_mode
from hyundai_kia_connect_api.HyundaiCciApiEU import HyundaiCciApiEU
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle
from hyundai_kia_connect_api.VehicleManager import VehicleManager
from tests.fixture_helpers import FIXTURES_DIR

# ── Helpers ─────────────────────────────────────────────────────


def _mock_crypto():
    """Return patches for RSA.construct and PKCS1_v1_5.new."""
    mock_cipher = MagicMock()
    mock_cipher.encrypt.return_value = b"\x00" * 256  # fake encrypted password
    return [
        patch("hyundai_kia_connect_api.GspaApiEU.RSA.construct"),
        patch(
            "hyundai_kia_connect_api.GspaApiEU.PKCS1_v1_5.new",
            return_value=mock_cipher,
        ),
    ]


def _make_hyundai_api(brand: int = 2) -> HyundaiCciApiEU:
    """Create a HyundaiCciApiEU instance for testing (brand=2 = Hyundai)."""
    return HyundaiCciApiEU(region=1, brand=brand, language="en")


def _vehicle_with_id() -> Vehicle:
    return Vehicle(id="car-123")


def _certs_response() -> MagicMock:
    """A 200 certs response with a fake JWK."""
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "retValue": {
            "kid": "test-kid",
            "n": "AJRQISPa0AJRQISPa0AJRQISPa0AJRQISPa0AJRQISPa0A",
            "e": "AQAB",
        }
    }
    return resp


def _cci_session(certs_resp: MagicMock, signin_resp: MagicMock) -> MagicMock:
    """A mock ApiImplSession for CCI login steps 1-3 (authorize, certs, signin).

    The authorize response is a non-WAF page (empty text, clean url) so the
    WAF-detection check in _login_with_password does not trigger.
    """
    authorize_resp = MagicMock(
        status_code=200, text="", url="https://idpconnect-eu.hyundai.com/authorize"
    )
    session = MagicMock()
    session.get.side_effect = [authorize_resp, certs_resp]
    session.post.return_value = signin_resp
    return session


def _signin_resp(location: str) -> MagicMock:
    """A 302 signin response with the given Location header."""
    resp = MagicMock(status_code=302)
    resp.headers = {"location": location}
    return resp


# ── _login_with_password() error paths ─────────────────────


def test_login_with_password_certs_endpoint_fails():
    """Certs endpoint returns non-200 -> AuthenticationError."""
    api = _make_hyundai_api()
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.ApiImplSession",
                return_value=_cci_session(MagicMock(status_code=404), MagicMock()),
            )
        )
        for p in _mock_crypto():
            stack.enter_context(p)
        with pytest.raises(
            AuthenticationCertificateError, match="failed to fetch RSA certs"
        ):
            api._login_with_password("user@test.com", "password", "device-1")


def test_login_with_password_certs_missing_key_material():
    """A certificate response without RSA key fields raises a typed error."""
    api = _make_hyundai_api()
    certs_resp = MagicMock(status_code=200)
    certs_resp.json.return_value = {"retValue": {}}

    with (
        patch(
            "hyundai_kia_connect_api.GspaApiEU.ApiImplSession",
            return_value=_cci_session(certs_resp, MagicMock()),
        ),
        pytest.raises(AuthenticationCertificateError, match="missing RSA key material"),
    ):
        api._login_with_password("user@test.com", "password", "device-1")


def test_login_with_password_signin_returns_non_302():
    """Signin returns 200 instead of 302 -> AuthenticationError."""
    api = _make_hyundai_api()
    signin_resp = MagicMock(status_code=200, text="Login page")
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.ApiImplSession",
                return_value=_cci_session(_certs_response(), signin_resp),
            )
        )
        for p in _mock_crypto():
            stack.enter_context(p)
        with pytest.raises(AuthenticationSigninError, match="Signin failed"):
            api._login_with_password("user@test.com", "password", "device-1")


def test_login_with_password_signin_no_code_in_redirect():
    """Signin redirect has no code parameter -> AuthenticationError."""
    api = _make_hyundai_api()
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.ApiImplSession",
                return_value=_cci_session(
                    _certs_response(),
                    _signin_resp("https://example.com/login?no_code=true"),
                ),
            )
        )
        for p in _mock_crypto():
            stack.enter_context(p)
        with pytest.raises(
            AuthenticationRedirectError, match="unexpected redirect after signin"
        ):
            api._login_with_password("user@test.com", "password", "device-1")


def test_login_with_password_signin_error_in_redirect():
    """Signin redirect contains error parameter -> AuthenticationError."""
    api = _make_hyundai_api()
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.ApiImplSession",
                return_value=_cci_session(
                    _certs_response(),
                    _signin_resp(
                        "https://example.com/callback?error=access_denied"
                        "&error_description=Invalid+credentials"
                    ),
                ),
            )
        )
        for p in _mock_crypto():
            stack.enter_context(p)
        with pytest.raises(AuthenticationSigninError, match="Authentication rejected"):
            api._login_with_password("user@test.com", "wrong-password", "device-1")


def test_login_with_password_signin_redirect_to_login_page():
    """Signin redirects back to authorize page -> AuthenticationError."""
    api = _make_hyundai_api()
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.ApiImplSession",
                return_value=_cci_session(
                    _certs_response(),
                    _signin_resp(
                        "https://idpconnect-eu.hyundai.com/auth/api/v2/user/oauth2/authorize?state=ccsp"
                    ),
                ),
            )
        )
        for p in _mock_crypto():
            stack.enter_context(p)
        with pytest.raises(AuthenticationRedirectError, match="returned to login page"):
            api._login_with_password("user@test.com", "password", "device-1")


def test_login_with_password_waf_block_detected():
    """Authorize returns the WAF block page -> AuthenticationError with #1273 ref."""
    api = _make_hyundai_api()
    authorize_resp = MagicMock(
        status_code=200,
        text="It was classified as an abusing request and blocked",
        url="https://idpconnect-eu.hyundai.com/error?status=400",
    )
    session = MagicMock()
    session.get.return_value = authorize_resp
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.ApiImplSession",
                return_value=session,
            )
        )
        for p in _mock_crypto():
            stack.enter_context(p)
        with pytest.raises(AuthenticationBlockedError, match="abusing request"):
            api._login_with_password("user@test.com", "password", "device-1")


def test_login_with_password_cci_token_exchange_fails():
    """CCI token endpoint returns non-200 -> AuthenticationError."""
    api = _make_hyundai_api()
    token_resp = MagicMock(status_code=400, text="Bad request")
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.ApiImplSession",
                return_value=_cci_session(
                    _certs_response(),
                    _signin_resp("https://example.com/cb?code=abc123"),
                ),
            )
        )
        for p in _mock_crypto():
            stack.enter_context(p)
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.requests.post",
                return_value=token_resp,
            )
        )
        with pytest.raises(
            AuthenticationCciTokenExchangeError, match="CCI token exchange failed"
        ):
            api._login_with_password("user@test.com", "password", "device-1")


def test_login_with_password_success():
    """Full CCI login flow returns access_token, refresh_token and CCI fields."""
    api = _make_hyundai_api()  # Hyundai (brand=2)
    cci_token_resp = MagicMock(status_code=200)
    cci_token_resp.json.return_value = {
        "accessToken": "cci-access",
        "refreshToken": "CCIREFRESHTOKEN1234567890123456789012345678901234567890",
        "exchangeableAccessToken": "exch-at",
        "exchangeableRefreshToken": "exch-rt",
        "nonCcsToken": "nonccs",
        "nonCcsRefreshToken": "nonccs-rt",
        "idToken": "id-tok",
        "expiresIn": 3599,
    }
    exchange_resp = MagicMock(status_code=200)
    exchange_resp.json.return_value = {
        "accessToken": "ccs-token",
        "expiresTime": 86400,
    }
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.ApiImplSession",
                return_value=_cci_session(
                    _certs_response(),
                    _signin_resp("https://example.com/cb?code=abc123"),
                ),
            )
        )
        for p in _mock_crypto():
            stack.enter_context(p)
        stack.enter_context(
            patch(
                "hyundai_kia_connect_api.GspaApiEU.requests.post",
                side_effect=[cci_token_resp, exchange_resp],
            )
        )
        info = api._login_with_password("user@test.com", "password", "device-1")

    assert info["access_token"] == "Bearer ccs-token"
    assert (
        info["refresh_token"]
        == "CCIREFRESHTOKEN1234567890123456789012345678901234567890"
    )
    assert info["cci_access_token"] == "cci-access"
    assert info["exchangeable_token"] == "exch-at"
    assert info["non_ccs_token"] == "nonccs"
    assert info["id_token"] == "id-tok"
    # expiresTime is a TTL in seconds (86400 = 24h), so valid_until is ~24h
    # from now — not an epoch in 1970 — pulled in by the #1446 refresh
    # margin.
    now = dt.datetime.now(dt.UTC)
    assert info["valid_until"] > now
    assert (info["valid_until"] - now).total_seconds() == pytest.approx(
        86400 - CCI_TOKEN_REFRESH_MARGIN_SECONDS, abs=5
    )


def test_hyundai_constants_set_correctly():
    """Hyundai brand sets the correct CCI constants."""
    api = _make_hyundai_api()
    assert api.ONEAPP_CLIENT_ID == "4f4953b5-02e1-4dbc-8599-87e983ee1be5"
    assert api.ONEAPP_REDIRECT_URI == "https://oneapp.hyundai.com/redirect"
    assert api.CCI_API_URL == "https://cci-api-eu.hyundai.com"
    assert api.CCI_DOMAIN_API_URL == "https://cci-api-eu.hyundai.com/domain/api/"
    assert api.CCI_PACKAGE_ID == "com.hyundai.oneapp.eu"
    assert api._cci_client_name == "hyundai"


# ── login() flow routing ────────────────────────


def test_login_calls_register_device_and_fetch_user_id():
    """login() calls _register_device and _fetch_user_id after password login."""
    api = _make_hyundai_api()
    login_info = {
        "access_token": "Bearer ccs-token",
        "refresh_token": "CCIREFRESHHTOKEN1234567890123456789012345678901234567890",
        "expires_in": 3600,
        "valid_until": dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
        "cci_access_token": "cci-at",
        "exchangeable_token": "exch-at",
        "exchangeable_refresh_token": "exch-rt",
        "non_ccs_token": "nonccs",
        "non_ccs_refresh_token": "nonccs-rt",
        "id_token": "id-tok",
    }
    with (
        patch.object(api, "_login_with_password", return_value=login_info),
        patch.object(api, "_register_device") as mock_reg,
        patch.object(api, "_fetch_user_id") as mock_fetch_uid,
    ):
        token = api.login("user@test.com", "MyPassword123!", pin="1234")

    assert token.access_token == "Bearer ccs-token"
    assert token.pin == "1234"
    assert token.username == "user@test.com"
    assert token.cci_access_token == "cci-at"
    # device_id should be a UUID string
    assert token.device_id is not None
    assert len(token.device_id) == 36  # UUID format
    mock_reg.assert_called_once()
    mock_fetch_uid.assert_called_once()


# ── refresh_access_token() tests ───────────────────────────────


def _make_token(**overrides) -> Token:
    """Create a Token instance with sensible CCI defaults for testing."""
    defaults = {
        "username": "user@test.com",
        "password": "MyPassword123!",
        "access_token": "Bearer old-ccs-token",
        "refresh_token": "OLDCCIREFRESHTOKEN1234567890123456789012345678901234567",
        "device_id": "12345678-1234-1234-1234-123456789abc",
        "valid_until": dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
        "pin": "1234",
        "cci_access_token": "old-cci-at",
        "exchangeable_token": "old-exch-at",
        "exchangeable_refresh_token": "old-exch-rt",
        "non_ccs_token": "old-nonccs",
        "non_ccs_refresh_token": "old-nonccs-rt",
        "id_token": "old-id-tok",
        "user_id": "test-uid-123",
    }
    defaults.update(overrides)
    return Token(**defaults)


def test_refresh_access_token_uses_cci_refresh():
    """refresh_access_token calls _refresh_cci_token when CCI tokens are present."""
    api = _make_hyundai_api()
    new_token = _make_token(access_token="Bearer new-ccs-token")

    with patch.object(
        api, "_refresh_cci_token", return_value=new_token
    ) as mock_refresh:
        token = _make_token()
        result = api.refresh_access_token(token)

    mock_refresh.assert_called_once_with(token)
    assert result.access_token == "Bearer new-ccs-token"


def test_refresh_access_token_falls_back_on_failure():
    """When _refresh_cci_token raises, fall back to full login."""
    api = _make_hyundai_api()

    with (
        patch.object(api, "_refresh_cci_token", side_effect=Exception("Network error")),
        patch.object(
            api, "login", return_value=_make_token(access_token="Bearer from-login")
        ) as mock_login,
    ):
        token = _make_token()
        result = api.refresh_access_token(token)

    mock_login.assert_called_once_with("user@test.com", "MyPassword123!", "1234")
    assert result.access_token == "Bearer from-login"


def test_refresh_access_token_falls_back_on_missing_cci_tokens():
    """When token has no cci_access_token/non_ccs_token, fall back to full login."""
    api = _make_hyundai_api()

    with patch.object(
        api, "login", return_value=_make_token(access_token="Bearer from-login")
    ) as mock_login:
        token = _make_token(cci_access_token=None, non_ccs_token=None)
        result = api.refresh_access_token(token)

    mock_login.assert_called_once_with("user@test.com", "MyPassword123!", "1234")
    assert result.access_token == "Bearer from-login"


def test_refresh_cci_token_uses_v2_endpoint():
    """_refresh_cci_token posts to v2/auth/token-refresh.

    Live-verified 2026-09-04: v1+JSON fails (HTTP 500 code 9009);
    v2+JSON is the production-confirmed shape (iOS HAR) and returns
    HTTP 200 with the full refreshed set.
    """
    api = _make_hyundai_api()
    refresh_resp = MagicMock(status_code=200)
    refresh_resp.json.return_value = {
        "accessToken": "new-cci-at",
        "refreshToken": "new-cci-rt",
        "exchangeableAccessToken": "new-exch-at",
        "exchangeableRefreshToken": "new-exch-rt",
        "nonCcsToken": "new-nonccs",
        "nonCcsRefreshToken": "new-nonccs-rt",
        "idToken": "new-id-tok",
    }
    exchange_resp = MagicMock(status_code=200)
    exchange_resp.json.return_value = {
        "accessToken": "new-ccs-token",
        "expiresTime": 3600,
    }
    with (
        patch(
            "hyundai_kia_connect_api.GspaApiEU.requests.post",
            side_effect=[refresh_resp, exchange_resp],
        ) as mock_post,
    ):
        token = _make_token()
        result = api.refresh_access_token(token)

    # Primary refresh is the fingerprint-gated /auth route (v2); the legacy
    # domain/api route is the fallback, not the primary.
    first_call_url = mock_post.call_args_list[0].args[0]
    assert first_call_url.endswith("/auth/v2/token-refresh")
    assert "v1/auth/token-refresh" not in first_call_url
    assert result.access_token == "Bearer new-ccs-token"


# ── _get_stamp() GSPA X-Stamp ────────────────────────


def test_get_stamp_returns_valid_stamp():
    """_get_stamp returns (stamp, tsid) — both non-None for EU region."""
    api = _make_hyundai_api()
    token = _make_token()
    stamp, tsid = api._get_stamp(token)
    assert stamp is not None
    assert isinstance(stamp, str)
    assert tsid is not None
    assert isinstance(tsid, str)
    import base64

    base64.b64decode(stamp + "==")  # should not raise


def test_get_stamp_uses_user_id(monkeypatch):
    """_get_stamp propagates token.user_id into the X-Stamp payload.

    The stamp payload is encrypted, so verification is bit-exact: with
    pinned tsid/epoch, a different user_id yields a different stamp, and
    the stamp matches the reference compute_x_stamp(region=1, ...) for
    identical inputs.
    """
    api = _make_hyundai_api()
    pinned_tsid = "pinned-tsid-value"
    pinned_time = dt.datetime(2025, 6, 1, 12, 0, 0, tzinfo=dt.UTC)

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            return pinned_time

    monkeypatch.setattr(
        "hyundai_kia_connect_api.GspaApiEU.create_tsid", lambda device_id: pinned_tsid
    )
    monkeypatch.setattr(
        "hyundai_kia_connect_api.GspaApiEU.dt",
        SimpleNamespace(datetime=_FakeDateTime, UTC=dt.UTC),
    )
    epoch_seconds = int(pinned_time.timestamp())

    stamp_uid, _ = api._get_stamp(_make_token(user_id="my-test-uid"))
    stamp_empty, _ = api._get_stamp(_make_token(user_id=""))

    assert stamp_uid != stamp_empty
    assert stamp_uid == compute_x_stamp(
        region=1, tsid=pinned_tsid, epoch_seconds=epoch_seconds, user_id="my-test-uid"
    )


# ── _fetch_user_id() JWT extraction ────────────────────


def test_fetch_user_id_from_ccs_token_jwt():
    """_fetch_user_id extracts uid from CCS token JWT."""
    api = _make_hyundai_api()
    # Create a fake JWT with uid claim in payload
    import base64

    header = base64.b64encode(b'{"alg":"RS256"}').decode().rstrip("=")
    payload = (
        base64.b64encode(b'{"uid":"test-uid-456","sub":"user-123"}')
        .decode()
        .rstrip("=")
    )
    fake_jwt = f"{header}.{payload}.signature"

    token = _make_token(access_token="Bearer " + fake_jwt, user_id=None)
    api._fetch_user_id(token)

    assert token.user_id == "test-uid-456"


def test_fetch_user_id_fallback_to_id_token_sub():
    """When CCS token has no uid, fall back to id_token's sub claim."""
    api = _make_hyundai_api()
    import base64

    # CCS token JWT without uid
    ccs_header = base64.b64encode(b'{"alg":"RS256"}').decode().rstrip("=")
    ccs_payload = base64.b64encode(b'{"sub":"ccs-sub"}').decode().rstrip("=")
    ccs_jwt = f"{ccs_header}.{ccs_payload}.sig"

    # id_token JWT with sub
    id_header = base64.b64encode(b'{"alg":"RS256"}').decode().rstrip("=")
    id_payload = base64.b64encode(b'{"sub":"id-sub-789"}').decode().rstrip("=")
    id_jwt = f"{id_header}.{id_payload}.sig"

    token = _make_token(
        access_token="Bearer " + ccs_jwt,
        id_token=id_jwt,
        user_id=None,
    )
    api._fetch_user_id(token)

    assert token.user_id == "id-sub-789"


def test_fetch_user_id_preserves_existing():
    """When user_id is already set, _fetch_user_id does not overwrite."""
    api = _make_hyundai_api()
    token = _make_token(user_id="existing-uid")
    api._fetch_user_id(token)
    assert token.user_id == "existing-uid"


# ── test_token() ────────────────────────


def test_test_token_returns_true_on_200():
    """test_token returns True when CCI API returns 200."""
    api = _make_hyundai_api()
    token = _make_token()
    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get",
        return_value=MagicMock(status_code=200),
    ):
        assert api.test_token(token) is True


def test_test_token_returns_false_on_non_200():
    """test_token returns False when CCI API returns non-200."""
    api = _make_hyundai_api()
    token = _make_token()
    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get",
        return_value=MagicMock(status_code=401),
    ):
        assert api.test_token(token) is False


@pytest.mark.parametrize("seconds_left", [5, 11, 30, 120])
def test_ccs_guard_accepts_every_token_check_and_refresh_leaves(seconds_left):
    """Whatever check_and_refresh_token() keeps or rotates, the GSPA request
    guard must accept it, so a command cannot fail with "CCS token expired"."""
    api = _make_hyundai_api()
    manager = VehicleManager(
        region=1,
        brand=2,
        username="u",
        password="p",
        pin="1234",
        geocode_api_enable=False,
    )
    manager.api = api
    manager.token = _make_token(
        valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(seconds=seconds_left)
    )
    fresh = _make_token(valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1))
    with (
        patch.object(api, "refresh_access_token", return_value=fresh),
        patch(
            "hyundai_kia_connect_api.GspaApiEU.requests.get",
            return_value=MagicMock(status_code=200),
        ),
    ):
        manager.check_and_refresh_token()
    api._validate_ccs_token(manager.token)


# ── get_vehicles() CCI parsing ────────────────────────


def test_get_vehicles_parses_cci_response():
    """get_vehicles parses CCI available-vehicles response into Vehicle list."""
    api = _make_hyundai_api()
    token = _make_token()
    mock_response = MagicMock(status_code=200)
    mock_response.json.return_value = [
        {
            "ccspCarId": "car-123",
            "vin": "VIN12345",
            "vehicleNameView": "My Ioniq",
            "vehicleModelName": "Ioniq 5",
            "isCcs": True,
            "isCcsOpen": True,
            "isEv": True,
        }
    ]
    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get",
        return_value=mock_response,
    ):
        vehicles = api.get_vehicles(token)

    assert len(vehicles) == 1
    v = vehicles[0]
    assert v.id == "car-123"
    assert v.VIN == "VIN12345"
    assert v.name == "My Ioniq"
    assert v.model == "Ioniq 5"
    assert v.ccu_ccs2_protocol_support == 2  # isCcs + isCcsOpen
    assert v.engine_type == ENGINE_TYPES.EV


# ── update_vehicle_with_cached_state() CCS2 mapping ────────────


def test_update_vehicle_with_cached_state_populates_vehicle():
    """update_vehicle_with_cached_state fetches GSPA stored-status and maps
    CCS2 fields including the 4 R1 field gaps (drive_mode,
    oil_level_warning_is_on, battery_auxiliary_fail_warning_is_on,
    supports_valet_mode)."""
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="test-id")
    vehicle.id = "car-123"
    vehicle.engine_type = ENGINE_TYPES.EV

    ccs2_state = {
        "Date": "Tue, 24 Jun 2025 16:18:10 GMT",
        "Offset": 0,
        "Drivetrain": {
            "Odometer": 12345,
            "FuelSystem": {"DTE": {"Total": 300, "Unit": 1}},
        },
        "Electronics": {"Battery": {"Level": 85}},
        "Chassis": {
            "DrivingMode": {"State": "ECO"},
            "Engine": {"OilLevel": {"Status": 0}},
            "Battery": {"Auxiliary": {"State": 0}},
            "Axle": {
                "Row1": {
                    "Left": {"Tire": {"Pressure": 230, "PressureLow": 0}},
                    "Right": {"Tire": {"Pressure": 235, "PressureLow": 0}},
                },
                "Row2": {
                    "Left": {"Tire": {"Pressure": 225, "PressureLow": 0}},
                    "Right": {"Tire": {"Pressure": 240, "PressureLow": 0}},
                },
                "Tire": {"PressureUnit": 1, "PressureLow": 0},
            },
        },
        "Green": {
            "BatteryManagement": {
                "BatteryRemain": {"Ratio": 78, "Value": 78},
            },
        },
        "Location": {
            "GeoCoord": {"Latitude": 50.0, "Longitude": 19.0},
            "TimeStamp": {
                "Year": 2025,
                "Mon": 6,
                "Day": 24,
                "Hour": 16,
                "Min": 18,
                "Sec": 10,
            },
        },
    }

    with (
        patch.object(
            api,
            "get_stored_status",
            return_value={"state": {"Vehicle": ccs2_state}},
        ),
        patch.object(api, "_get_driving_info", return_value=None),
        patch.object(api, "_get_driving_history", return_value=None),
        # the cached-update path also runs the GSPA query reads
        # (software-version / OTA / valet) — keep them out of this
        # stored-status test so no live HTTP is attempted
        patch.object(api, "_update_vehicle_gspa_data", MagicMock()),
    ):
        api.update_vehicle_with_cached_state(token, vehicle)

    # R1 field gaps
    assert vehicle.drive_mode == "ECO"
    assert vehicle.oil_level_warning_is_on is False
    assert vehicle.battery_auxiliary_fail_warning_is_on is False

    # Other mapped fields (odometer is a property: tuple (value, unit) -> float)
    assert vehicle.odometer == 12345
    assert vehicle.odometer_unit == DISTANCE_UNITS[1]
    assert vehicle.car_battery_percentage == 85
    assert vehicle.ev_battery_percentage == 78


# ── smart_key_battery_warning_is_on (FOB.LowBattery) ───────────


@pytest.mark.parametrize(
    ("low_battery", "expected"),
    [
        (None, None),
        (0, False),
        (False, False),
        (1, True),
        (True, True),
    ],
)
def test_fob_low_battery_bool_or_none(low_battery, expected):
    """Electronics.FOB.LowBattery uses bool_or_none: an absent/unset
    value maps to None (unknown), not False (C3 review finding)."""
    api = _make_hyundai_api()
    vehicle = Vehicle(id="test-id")
    state = {
        "Drivetrain": {"FuelSystem": {"DTE": {"Unit": 1}}},
        "Electronics": {"FOB": {"LowBattery": low_battery}},
    }
    api._update_vehicle_properties_ccs2(vehicle, state)
    assert vehicle.smart_key_battery_warning_is_on is expected


def test_prewakeup_sends_action_body():
    """The app's prewakeup call carries {"action": "prewakeup"}
    (PreWakeupApiRequest, Moshi default "prewakeup") — mirror it."""
    api = _make_hyundai_api()
    token = Token(username="test-user", password="test-pass")
    token.access_token = "ccs-token"
    token.valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    vehicle = Vehicle(id="test-id")
    vehicle.id = "test123"
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"rc": "0000", "rs": {}}
    with (
        patch.object(HyundaiCciApiEU, "_get_authenticated_headers") as headers,
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
    ):
        headers.return_value = {"Authorization": "Bearer ccs-token"}
        post.return_value = resp
        result = api.prewakeup(token, vehicle)
    assert result == {}
    assert post.call_args.args[0].endswith("/gspa/v1/remote/vehicles/test123/prewakeup")
    assert post.call_args.kwargs["json"] == {"action": "prewakeup"}


def test_prewakeup_failure_returns_none():
    """prewakeup is best-effort: any failure is swallowed to None."""
    api = _make_hyundai_api()
    token = Token(username="test-user", password="test-pass")
    token.access_token = "ccs-token"
    token.valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    with (
        patch.object(HyundaiCciApiEU, "_get_authenticated_headers"),
        patch(
            "hyundai_kia_connect_api.GspaApiEU.requests.post",
            side_effect=OSError("offline"),
        ),
    ):
        assert api.prewakeup(token, Vehicle(id="test-id")) is None


def test_refresh_4111_logs_info_not_warning(caplog):
    """CCI 4111 (credentials expired) is an expected lifecycle event:
    log INFO, skip the WARNING, fall back to full login."""
    api = _make_hyundai_api()
    token = _make_token()
    with (
        patch.object(
            api,
            "_refresh_cci_token",
            side_effect=AuthenticationError(
                'CCI token refresh failed: HTTP 401 — {"code":"4111"}'
            ),
        ),
        patch.object(api, "login", return_value=token) as login,
        caplog.at_level(logging.DEBUG),
    ):
        result = api.refresh_access_token(token)
    assert result is token  # login() mocked return value
    assert login.called
    refresh_warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "refresh" in r.message.lower()
    ]
    assert refresh_warnings == []
    assert any(
        r.levelno == logging.INFO and "4111" in r.message for r in caplog.records
    )


def test_refresh_failure_warning_includes_response_reason(caplog):
    """A generic (non-4111) refresh failure logs the server's reason —
    without it, a ~4h token wall has no visible cause in HA logs (#1338)."""
    api = _make_hyundai_api()
    token = _make_token()
    body = 'CCI token refresh failed: HTTP 400 — {"code":"4121","message":"expired"}'
    with (
        patch.object(api, "_refresh_cci_token", side_effect=AuthenticationError(body)),
        patch.object(api, "login", return_value=token) as login,
        caplog.at_level(logging.DEBUG),
    ):
        result = api.refresh_access_token(token)
    assert result is token
    assert login.called
    refresh_warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "refresh" in r.message.lower()
    ]
    assert len(refresh_warnings) == 1
    assert "HTTP 400" in refresh_warnings[0].message
    assert "4121" in refresh_warnings[0].message


# ── _update_vehicle_gspa_data() — sw/ota reads on cached path ──


def test_update_vehicle_gspa_data_populates_sw_ota():
    """GSPA query reads populate software_version / ota_update_available
    on the cached-update path."""
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="test-id")
    vehicle.id = "car-123"
    with (
        patch.object(
            api, "get_software_version", return_value={"softwareVersion": "ABC123"}
        ),
        patch.object(
            api,
            "get_ota_updates",
            return_value={"otaUpdateList": [{"id": "x"}]},
        ),
        patch.object(api, "get_breakdowns", return_value=None),
        patch.object(api, "_get_valet_status", return_value={"valetMode": 2}),
    ):
        api._update_vehicle_gspa_data(token, vehicle)
    assert vehicle.software_version == "ABC123"
    assert vehicle.ota_update_available is True


def test_update_vehicle_gspa_data_reads_live_software_key():
    """The live response answers currentHeadUnitVersion, not softwareVersion
    (Santa Fe EU CCI 2026-11) — the parse must read the live key."""
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="test-id")
    vehicle.id = "car-123"
    with (
        patch.object(
            api,
            "get_software_version",
            return_value={"currentHeadUnitVersion": "SV1.EUR.ccNC.001.002.260312"},
        ),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(api, "get_breakdowns", return_value=None),
        patch.object(api, "_get_valet_status", return_value={"valetMode": 2}),
    ):
        api._update_vehicle_gspa_data(token, vehicle)
    assert vehicle.software_version == "SV1.EUR.ccNC.001.002.260312"


def test_update_vehicle_gspa_data_reads_map_version():
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="test-id")
    vehicle.id = "car-123"
    with (
        patch.object(
            api,
            "get_software_version",
            return_value={
                "currentHeadUnitVersion": "SV1.EUR.ccNC.001.002.260312",
                "currentMapVersion": "EUR.18.47.47.400.941.0",
            },
        ),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(api, "get_breakdowns", return_value=None),
        patch.object(api, "_get_valet_status", return_value={"valetMode": 2}),
    ):
        api._update_vehicle_gspa_data(token, vehicle)
    assert vehicle.map_version == "EUR.18.47.47.400.941.0"


def test_update_vehicle_gspa_data_failure_sets_unknown():
    """HA convention: a failed sw/ota read leaves the field as unknown
    (None), not stale."""
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="test-id")
    vehicle.id = "car-123"
    with (
        patch.object(api, "get_software_version", side_effect=APIError("boom")),
        patch.object(api, "get_ota_updates", side_effect=APIError("boom")),
        patch.object(api, "get_breakdowns", return_value=None),
        patch.object(api, "_get_valet_status", return_value={"valetMode": 2}),
    ):
        api._update_vehicle_gspa_data(token, vehicle)
    assert vehicle.ota_update_available is None
    assert vehicle._ota_checked is True  # checked — don't retry until force refresh


def test_update_vehicle_gspa_data_wires_breakdown_count():
    """dtc_count counts the breakdown entries and works regardless of the
    per-item field set; descriptions only materialize when dtcList lands
    (see PR note: item-level field names await a real capture)."""
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="car-123")

    with (
        patch.object(api, "get_software_version", return_value=None),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(
            api,
            "get_breakdowns",
            return_value={"breakdown": [{"ecuName": "ABS", "dtcList": ["C1234"]}]},
        ),
        patch.object(api, "_get_valet_status", return_value={"valetMode": 2}),
    ):
        api._update_vehicle_gspa_data(token, vehicle)

    assert vehicle.dtc_count == 1
    assert vehicle.dtc_descriptions == {"ABS": ["C1234"]}


def test_update_vehicle_gspa_data_breakdowns_empty_is_a_real_zero():
    """An empty breakdown list (real capture: Kia CCI run 5, plus the live
    probe on a Santa Fe HEV) is a known result: zero active breakdowns,
    not unknown."""
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="car-123")

    with (
        patch.object(api, "get_software_version", return_value=None),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(api, "get_breakdowns", return_value={"breakdown": []}),
        patch.object(api, "_get_valet_status", return_value={"valetMode": 2}),
    ):
        api._update_vehicle_gspa_data(token, vehicle)

    assert vehicle.dtc_count == 0
    assert vehicle.dtc_descriptions == {}


def test_parse_breakdowns_unknown_shape_stays_unknown():
    """A response without the breakdown list leaves the fields unknown."""
    api = _make_hyundai_api()
    vehicle = Vehicle(id="car-123")

    api._parse_breakdowns(vehicle, {"updateDate": "2026-11-03"})

    assert vehicle.dtc_count is None
    assert vehicle.dtc_descriptions is None


def test_update_vehicle_gspa_data_breakdowns_failure_stays_unknown():
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="car-123")

    with (
        patch.object(api, "get_software_version", return_value=None),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(api, "get_breakdowns", side_effect=APIError("boom")),
        patch.object(api, "_get_valet_status", return_value={"valetMode": 2}),
    ):
        api._update_vehicle_gspa_data(token, vehicle)

    assert vehicle.dtc_count is None
    assert vehicle.dtc_descriptions is None


def test_update_vehicle_gspa_data_populates_valet_mode():
    """valetMode maps through the app's ValetMode enum (ACTIVE=0,
    IGN_OFF=1, INACTIVE=2; myHyundai 1.4.0 ValetMode)."""
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="car-123")

    with (
        patch.object(api, "get_software_version", return_value=None),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(api, "get_breakdowns", return_value=None),
        patch.object(api, "_get_valet_status", return_value={"valetMode": 0}),
    ):
        api._update_vehicle_gspa_data(token, vehicle)

    assert vehicle.valet_mode_active is True
    assert vehicle._valet_failed is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (0, True),
        (1, True),
        (2, False),
        (-1, None),
        (3, None),
        ("active", None),
        (None, None),
    ],
)
def test_parse_valet_mode(raw: object, expected: bool | None) -> None:
    """ACTIVE/IGN_OFF/INACTIVE map; anything else stays unknown."""
    assert _parse_valet_mode(raw) is expected


def test_update_vehicle_gspa_data_valet_failure_circuits():
    """A failing valet read leaves the field unknown and stops retrying
    until force refresh resets the flag."""
    api = _make_hyundai_api()
    token = _make_token()
    vehicle = Vehicle(id="car-123")
    with (
        patch.object(api, "get_software_version", return_value=None),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(api, "get_breakdowns", return_value=None),
        patch.object(api, "_get_valet_status", side_effect=APIError("boom")),
    ):
        api._update_vehicle_gspa_data(token, vehicle)
    assert vehicle.valet_mode_active is None
    assert vehicle._valet_failed is True

    with (
        patch.object(api, "get_software_version", return_value=None),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(api, "get_breakdowns", return_value=None),
        patch.object(api, "_get_valet_status") as queued,
    ):
        api._update_vehicle_gspa_data(token, vehicle)
    queued.assert_not_called()


def test_get_valet_status_swallows_transport_error():
    """A non-auth failure on the valet read returns None."""
    api = _make_hyundai_api()
    token = _make_token()

    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get",
        side_effect=ConnectionError("boom"),
    ):
        assert api._get_valet_status(token, _vehicle_with_id()) is None


def test_get_valet_status_reraises_auth_error():
    """An expired token propagates (the caller refreshes and retries)."""
    api = _make_hyundai_api()
    token = _make_token()

    with (
        patch(
            "hyundai_kia_connect_api.GspaApiEU.requests.get",
            side_effect=AuthenticationError("expired"),
        ),
        pytest.raises(AuthenticationError),
    ):
        api._get_valet_status(token, _vehicle_with_id())


# ── force_refresh_vehicle_state() — shared poll + Hyundai extras ──


def test_force_refresh_resets_flags_and_loads_extras():
    api = _make_hyundai_api()
    vehicle = Vehicle(id="test-id")
    vehicle._ota_checked = True
    vehicle._valet_failed = True
    with (
        patch.object(GspaApiEU, "force_refresh_vehicle_state") as shared,
        patch.object(api, "_update_vehicle_extras") as extras,
    ):
        api.force_refresh_vehicle_state(_make_token(), vehicle)
    shared.assert_called_once()
    extras.assert_called_once()
    assert vehicle._ota_checked is False
    assert vehicle._valet_failed is False


def test_force_refresh_failure_skips_extras():
    """A failed shared refresh propagates; flags and extras stay untouched."""
    api = _make_hyundai_api()
    vehicle = Vehicle(id="test-id")
    vehicle._ota_checked = True
    with (
        patch.object(
            GspaApiEU, "force_refresh_vehicle_state", side_effect=APIError("timeout")
        ),
        patch.object(api, "_update_vehicle_extras") as extras,
        pytest.raises(APIError),
    ):
        api.force_refresh_vehicle_state(_make_token(), vehicle)
    extras.assert_not_called()
    assert vehicle._ota_checked is True


def test_refresh_cci_token_carries_mqtt_client_id():
    """The registered push client id survives the CCI token refresh.

    Live finding (1909, fellek overnight run): the connstate poll keys
    on the client id; a mint without it returns UNKNOWN for the whole
    session.
    """
    api = _make_hyundai_api()
    refresh_resp = MagicMock(status_code=200)
    refresh_resp.json.return_value = {
        "accessToken": "new-cci-at",
        "refreshToken": "new-cci-rt",
    }
    exchange_resp = MagicMock(status_code=200)
    exchange_resp.json.return_value = {
        "accessToken": "new-ccs-token",
        "expiresTime": 3600,
    }
    with (
        patch(
            "hyundai_kia_connect_api.GspaApiEU.requests.post",
            side_effect=[refresh_resp, exchange_resp],
        ),
    ):
        token = _make_token(mqtt_client_id="reg-client-id")
        result = api.refresh_access_token(token)

    assert result.mqtt_client_id == "reg-client-id"


# ── _update_vehicle_driving_history() (30-day stats) ──────────


def test_driving_history_malformed_day_is_skipped():
    """A day entry without drivingDate raises KeyError and is skipped,
    not propagated: one bad row must not nuke the whole 30-day list."""
    api = HyundaiCciApiEU(9, 2, "en")
    vehicle = Vehicle(id="test-id")
    state = {
        "drivingInfo": [
            {"drivingPeriod": 0, "totalPwrCsp": 100.0, "calculativeOdo": 400.0},
        ],
        "drivingInfoDetail": [
            {"drivingDate": "20261108", "totalPwrCsp": 10.0, "calculativeOdo": 40.0},
            {"totalPwrCsp": 20.0},
        ],
    }

    api._update_vehicle_driving_history(vehicle, state)

    assert len(vehicle.daily_stats) == 1
    assert vehicle.daily_stats[0].date.day == 8


def test_update_vehicle_profile_derives_supports_from_carinfo():
    """The carinfo profile read rides the ApiImpl.update_vehicle_profile hook.

    VehicleManager.initialize_vehicles invokes the hook once per vehicle;
    this pins both live captures end to end (the cached-update snapshot
    harness no longer reads the profile).
    """
    api = _make_hyundai_api()
    expected = {
        "lamp_off": True,
        "climate_start": False,
        "climate_stop": False,
        "engine_start": False,
        "engine_stop": False,
        "engine_climate_start": False,
        "engine_climate_stop": False,
        "charge_start": False,
        "charge_stop": False,
        "charge_port_open": False,
        "charge_port_close": False,
        "hazard": False,
        "horn_light": False,
        "frunk_open": False,
        "battery_conditioning": False,
        "door_lock": None,
        "door_unlock": None,
    }
    for name in ("tucson", "santa_fe"):
        vehicle = Vehicle(id="car-123")
        fixture = json.loads(
            (
                FIXTURES_DIR
                / "updates"
                / "responses"
                / f"eu_hyundai_gspa_carinfo_profile{'_tucson' if name == 'tucson' else ''}.json"
            ).read_text(encoding="utf-8")
        )
        session = MagicMock(status_code=200, json=lambda: {"resMsg": {}})
        with (
            patch.object(api, "_gspa_get", return_value=fixture["data"]),
            patch.object(api, "session") as legacy_session,
        ):
            legacy_session.get.return_value = session
            api.update_vehicle_profile(_make_token(), vehicle)
        for item, value in expected.items():
            assert getattr(vehicle.supports, item, "__missing__") == value, name


def test_cached_gspa_data_does_not_read_carinfo():
    """The capability read lives on the profile hook; the cached-update
    path no longer reads the carinfo profile."""
    api = _make_hyundai_api()
    vehicle = Vehicle(id="car-123")
    with (
        patch.object(api, "get_software_version", return_value=None),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(api, "get_breakdowns", return_value=None),
        patch.object(api, "_get_valet_status", return_value=None),
        patch.object(api, "_update_capabilities_from_carinfo") as carinfo,
    ):
        api._update_vehicle_gspa_data(_make_token(), vehicle)
    carinfo.assert_not_called()


@pytest.mark.parametrize("status", [403, 429, 503])
def test_token_validation_does_not_report_expiry_for_other_http_errors(status):
    api = _make_hyundai_api()
    error = (
        RateLimitingError
        if status == 429
        else ServiceTemporaryUnavailable
        if status >= 500
        else APIError
    )
    with (
        patch(
            "hyundai_kia_connect_api.GspaApiEU.requests.get",
            return_value=MagicMock(status_code=status, headers={}),
        ),
        pytest.raises(error),
    ):
        api.test_token(_make_token())


def test_token_validation_timeout_is_transient():
    api = _make_hyundai_api()
    with (
        patch(
            "hyundai_kia_connect_api.GspaApiEU.requests.get",
            side_effect=requests.Timeout,
        ),
        pytest.raises(ServiceTemporaryUnavailable),
    ):
        api.test_token(_make_token())
