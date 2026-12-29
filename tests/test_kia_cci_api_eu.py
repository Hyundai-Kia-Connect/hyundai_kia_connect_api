"""Tests for KiaCciApiEU — brand constants, cipher selection, the login
stub flow, the shared get_vehicles path, and the NotImplementedError
cached-state parser stub (zero network)."""

import datetime as dt
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest

from hyundai_kia_connect_api.exceptions import APIError, AuthenticationError
from hyundai_kia_connect_api.gspa.cipher_keys import kia_cipher
from hyundai_kia_connect_api.KiaCciApiEU import KiaCciApiEU

# ── Helpers ─────────────────────────────────────────────────────


def _make_kia_api() -> KiaCciApiEU:
    """Create a KiaCciApiEU instance for testing (brand=1 = Kia)."""
    return KiaCciApiEU(region=9, brand=1, language="en")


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
        status_code=200, text="", url="https://idpconnect-eu.kia.com/authorize"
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


# ── Brand constants and cipher selection ─────────────────────


def test_kia_constants_set_correctly():
    """Kia brand sets the correct CCI constants."""
    api = _make_kia_api()
    assert api.ONEAPP_CLIENT_ID == "01b36c86-79e8-486c-8009-15f2ad88d670"
    assert api.ONEAPP_REDIRECT_URI == "https://oneapp.kia.com/redirect"
    assert api.CCI_API_URL == "https://cci-api-eu.kia.com"
    assert api.CCI_DOMAIN_API_URL == "https://cci-api-eu.kia.com/domain/api/"
    assert api.CCI_PACKAGE_ID == "com.kia.oneapp.eu"
    assert api.GSPA_BASE_URL == "https://gspa-ccs-eu.kia.com/"
    assert api.LOGIN_FORM_HOST == "https://idpconnect-eu.kia.com"
    assert api.REQUEST_ID_HEADER == "X-Request-Id"
    assert api.DEVICE_ID_HEADER == "X-Userdevice-Id"
    assert api._cci_client_name == "kia"
    assert api.CCSP_API_URL == "https://gspa-ccs-eu.kia.com"


def test_kia_cipher_is_kia_instance():
    """Kia brand selects the kia cipher instance, not hyundai."""
    api = _make_kia_api()
    assert api.CIPHER_BRAND == "kia"
    assert api._get_cipher() is kia_cipher()  # lazy: first use = load


# ── _login_with_password() happy path (stub — zero network) ──────────


def test_kia_login_with_password_success():
    """Kia CCI login flow returns access_token and refresh_token."""
    api = _make_kia_api()
    cci_token_resp = MagicMock(status_code=200)
    cci_token_resp.json.return_value = {
        "accessToken": "cci-access",
        "refreshToken": "KCIREFRESHTOKEN1234567890123456789012345678901234567890",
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
        info = api._login_with_password("user@kia.com", "password", "device-1")

    assert info["access_token"] == "Bearer ccs-token"
    assert (
        info["refresh_token"]
        == "KCIREFRESHTOKEN1234567890123456789012345678901234567890"
    )
    assert info["cci_access_token"] == "cci-access"
    assert info["id_token"] == "id-tok"


# ── Vehicle list (shared with Hyundai — same CCI envelope) ────────


def test_kia_get_vehicles_shared_path():
    """Kia get_vehicles hits the Kia CCI domain and parses the shared
    ccspCarId/ccspVehicle envelope (inherited from GspaApiEU)."""
    api = _make_kia_api()
    token = MagicMock(device_id="dev-1", cci_access_token="cci-tok")
    token.non_ccs_token = "nonccs"
    token.exchangeable_token = "exch"
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "contents": [
            {
                "ccspCarId": "car-123",
                "vin": "KNAB25120R0123456",
                "vehicleNameView": "Kia EV3",
                "vehicleModelName": "EV3",
                "isEv": True,
            }
        ]
    }
    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get", return_value=resp
    ) as g:
        vehicles = api.get_vehicles(token)

    assert g.call_args[0][0] == (
        "https://cci-api-eu.kia.com/domain/api/v1/vehicle/available-vehicles?detail=true"
    )
    assert len(vehicles) == 1
    assert vehicles[0].id == "car-123"
    assert vehicles[0].VIN == "KNAB25120R0123456"
    assert vehicles[0].name == "Kia EV3"
    assert vehicles[0].model == "EV3"


def test_kia_update_cached_state_requires_ccs_token():
    """update_vehicle_with_cached_state is implemented (D5) and rejects a
    token without CCS credentials before any network call."""
    api = _make_kia_api()
    token = MagicMock()
    token.access_token = None
    token.exchangeable_token = None
    with pytest.raises(APIError):
        api.update_vehicle_with_cached_state(token, MagicMock())


def test_kia_prewakeup_sends_action_body():
    """prewakeup (inherited from GspaApiEU) posts the app-confirmed shape
    {"action": "prewakeup"} to the brand-global prewakeup path — accepted
    with HTTP 202 on a Kia EV6 (2026-09-23). Best-effort: any failure is
    swallowed to None."""
    api = _make_kia_api()
    token = MagicMock()
    token.access_token = "Bearer ccs-token"
    vehicle = MagicMock()
    vehicle.id = "test123"
    vehicle.ccu_ccs2_protocol_support = 2
    with (
        patch.object(KiaCciApiEU, "_get_authenticated_headers") as headers,
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
    ):
        headers.return_value = {"Authorization": "Bearer ccs-token"}
        post.return_value = MagicMock(
            status_code=200, json=lambda: {"rc": "0000", "rs": {}}
        )
        result = api.prewakeup(token, vehicle)
    assert post.call_args.args[0].endswith("/gspa/v1/remote/vehicles/test123/prewakeup")
    assert post.call_args.kwargs["json"] == {"action": "prewakeup"}
    assert result == {}


def _stored(last_update: int) -> dict:
    # String like the wire and the stored-status fixtures.
    return {"lastUpdateTime": str(last_update), "state": {"Vehicle": {}}}


# Local clock at the wake request: 100 s → 100_000 ms.
_REQUESTED_AT = 100_000


def _force_refresh(api, statuses):
    """Run force_refresh_vehicle_state with the clock and sleep patched."""
    with (
        patch.object(KiaCciApiEU, "prewakeup", return_value={}),
        patch.object(KiaCciApiEU, "_request_status_upload"),
        patch.object(KiaCciApiEU, "get_stored_status", side_effect=statuses) as status,
        patch.object(KiaCciApiEU, "_update_vehicle_properties_ccs2") as parse,
        patch("hyundai_kia_connect_api.GspaApiEU.time", return_value=100.0),
        patch("hyundai_kia_connect_api.GspaApiEU.sleep") as sleep,
    ):
        api.force_refresh_vehicle_state(MagicMock(), MagicMock())
    return status, parse, sleep


def test_kia_force_refresh_applies_first_newer_status():
    """Poll until lastUpdateTime is after the wake, then apply that status."""
    api = _make_kia_api()
    status, parse, sleep = _force_refresh(
        api, [_stored(_REQUESTED_AT - 60_000), _stored(_REQUESTED_AT + 7_000)]
    )
    assert status.call_count == 2
    assert [c.args[0] for c in sleep.call_args_list] == [
        KiaCciApiEU.FORCE_REFRESH_INITIAL_DELAY,
        KiaCciApiEU.FORCE_REFRESH_POLL_INTERVAL,
    ]
    parse.assert_called_once()


def test_kia_force_refresh_accepts_status_within_clock_tolerance():
    api = _make_kia_api()
    status, parse, _ = _force_refresh(api, [_stored(_REQUESTED_AT - 4_000)])
    assert status.call_count == 1
    parse.assert_called_once()


def test_kia_force_refresh_keeps_polling_after_failed_read():
    api = _make_kia_api()
    status, parse, _ = _force_refresh(api, [None, _stored(_REQUESTED_AT + 1_000)])
    assert status.call_count == 2
    parse.assert_called_once()


def test_kia_force_refresh_raises_when_prewakeup_fails():
    """prewakeup returns None on failure: raise, read nothing, apply nothing."""
    api = _make_kia_api()
    with (
        patch.object(KiaCciApiEU, "prewakeup", return_value=None),
        patch.object(KiaCciApiEU, "_request_status_upload") as upload,
        patch.object(KiaCciApiEU, "get_stored_status") as status,
        patch.object(KiaCciApiEU, "_update_vehicle_properties_ccs2") as parse,
        patch("hyundai_kia_connect_api.GspaApiEU.sleep"),
        pytest.raises(APIError),
    ):
        api.force_refresh_vehicle_state(MagicMock(), MagicMock())
    upload.assert_not_called()
    status.assert_not_called()
    parse.assert_not_called()


def test_kia_force_refresh_raises_after_timeout_without_applying():
    """No newer status within the budget: the state is unknown, so raise."""
    api = _make_kia_api()
    attempts = 1 + (
        (KiaCciApiEU.FORCE_REFRESH_TIMEOUT - KiaCciApiEU.FORCE_REFRESH_INITIAL_DELAY)
        // KiaCciApiEU.FORCE_REFRESH_POLL_INTERVAL
    )
    stale = _stored(_REQUESTED_AT - 6_000)
    with (
        patch.object(KiaCciApiEU, "prewakeup", return_value={}),
        patch.object(KiaCciApiEU, "_request_status_upload"),
        patch.object(KiaCciApiEU, "get_stored_status", return_value=stale) as status,
        patch.object(KiaCciApiEU, "_update_vehicle_properties_ccs2") as parse,
        patch("hyundai_kia_connect_api.GspaApiEU.time", return_value=100.0),
        patch("hyundai_kia_connect_api.GspaApiEU.sleep") as sleep,
        pytest.raises(APIError, match="last status from 1970-01-01T00:01:34"),
    ):
        api.force_refresh_vehicle_state(MagicMock(), MagicMock())
    assert status.call_count == attempts
    assert sleep.call_count == attempts
    parse.assert_not_called()


def test_kia_force_refresh_requests_status_upload_after_wake():
    """A Kia Niro EV accepts prewakeup but uploads no new status until
    update-status is called, so force refresh calls it right after the wake."""
    api = _make_kia_api()
    calls = MagicMock()
    with (
        patch.object(KiaCciApiEU, "prewakeup", return_value={}) as wake,
        patch.object(KiaCciApiEU, "_request_status_upload") as upload,
        patch.object(
            KiaCciApiEU, "get_stored_status", return_value=_stored(_REQUESTED_AT)
        ) as status,
        patch.object(KiaCciApiEU, "_update_vehicle_properties_ccs2"),
        patch("hyundai_kia_connect_api.GspaApiEU.time", return_value=100.0),
        patch("hyundai_kia_connect_api.GspaApiEU.sleep"),
    ):
        calls.attach_mock(wake, "prewakeup")
        calls.attach_mock(upload, "upload")
        calls.attach_mock(status, "status")
        api.force_refresh_vehicle_state(MagicMock(), MagicMock())
    assert [c[0] for c in calls.mock_calls] == ["prewakeup", "upload", "status"]


def test_kia_force_refresh_upload_time_counts_against_budget():
    """A slow update-status reply shortens the poll so the total stays at
    FORCE_REFRESH_TIMEOUT."""
    api = _make_kia_api()
    stale = _stored(_REQUESTED_AT - 6_000)
    with (
        patch.object(KiaCciApiEU, "prewakeup", return_value={}),
        patch.object(KiaCciApiEU, "_request_status_upload"),
        patch.object(KiaCciApiEU, "get_stored_status", return_value=stale) as status,
        patch.object(KiaCciApiEU, "_update_vehicle_properties_ccs2"),
        # Wake at 100 s, upload request returns at 130 s.
        patch("hyundai_kia_connect_api.GspaApiEU.time", side_effect=[100.0, 130.0]),
        patch("hyundai_kia_connect_api.GspaApiEU.sleep"),
        pytest.raises(APIError),
    ):
        api.force_refresh_vehicle_state(MagicMock(), MagicMock())
    assert status.call_count == 1 + (
        (
            KiaCciApiEU.FORCE_REFRESH_TIMEOUT
            - KiaCciApiEU.FORCE_REFRESH_INITIAL_DELAY
            - 30
        )
        // KiaCciApiEU.FORCE_REFRESH_POLL_INTERVAL
    )


def test_kia_request_status_upload_calls_update_status():
    """update-status is requested without a query argument, as the apps do."""
    api = _make_kia_api()
    vehicle = MagicMock()
    with patch.object(KiaCciApiEU, "_gspa_get") as get:
        api._request_status_upload(MagicMock(), vehicle)
    assert get.call_args.args[2] == "status/vehicles/{carId}/update-status"
    assert get.call_args.kwargs.get("params") is None


def test_kia_request_status_upload_is_best_effort():
    """A failed upload request is swallowed: the stored-status poll decides."""
    api = _make_kia_api()
    with patch.object(KiaCciApiEU, "_gspa_get", side_effect=APIError("400-004")):
        api._request_status_upload(MagicMock(), MagicMock())


def test_kia_request_status_upload_propagates_auth_error():
    api = _make_kia_api()
    with (
        patch.object(KiaCciApiEU, "_gspa_get", side_effect=AuthenticationError("x")),
        pytest.raises(AuthenticationError),
    ):
        api._request_status_upload(MagicMock(), MagicMock())


def test_kia_force_refresh_expired_token_raises_before_wake():
    """The token check in prewakeup covers force refresh: an expired token
    raises before any request, wait or status read."""
    api = _make_kia_api()
    token = MagicMock()
    token.access_token = "Bearer ccs-token"
    token.valid_until = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(KiaCciApiEU, "get_stored_status") as status,
        patch("hyundai_kia_connect_api.GspaApiEU.sleep") as sleep,
        pytest.raises(AuthenticationError),
    ):
        api.force_refresh_vehicle_state(token, MagicMock())
    post.assert_not_called()
    status.assert_not_called()
    sleep.assert_not_called()


# ── VehicleManager wiring ────────────────────────────────


def test_vehicle_manager_routes_kia_to_kia_cci():
    """VehicleManager.get_implementation_by_region_brand routes Kia EU CCI."""
    from hyundai_kia_connect_api.VehicleManager import VehicleManager

    # REGION_EUROPE_CCI = 9, BRAND_KIA = 1
    api = VehicleManager.get_implementation_by_region_brand(9, 1, "en")
    assert isinstance(api, KiaCciApiEU)


def test_vehicle_manager_routes_genesis_to_genesis_cci():
    """Genesis EU CCI routes to GenesisCciApiEU (auth live-verified,
    GSPA reads gated until a vehicle-attached live run)."""
    from hyundai_kia_connect_api.GenesisCciApiEU import GenesisCciApiEU
    from hyundai_kia_connect_api.VehicleManager import VehicleManager

    # REGION_EUROPE_CCI = 9, BRAND_GENESIS = 3
    api = VehicleManager.get_implementation_by_region_brand(9, 3, "en")
    assert isinstance(api, GenesisCciApiEU)


def test_kia_schedule_reservation_charge_na_gated():
    """schedule_reservation_charge_na is implemented (inherited from
    GspaApiEU) but stays gated on Kia until live verification (D6)."""
    api = _make_kia_api()
    with pytest.raises(NotImplementedError):
        api.schedule_reservation_charge_na(
            MagicMock(), MagicMock(), [1], dt.time(9, 0), dt.time(12, 0)
        )
