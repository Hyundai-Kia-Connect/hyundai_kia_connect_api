"""KiaUvoApiEU: end of the CCI session read from the nonCcsRefreshToken exp.

A password-created CCI session ends at login + 4 h; the refresh after that
answers 9034 (#1338). The library reads the exp, re-checks the token before
the session ends and logs in again instead of sending a hopeless refresh.
"""

import base64
import datetime as dt
import json
import logging
from unittest.mock import MagicMock, patch

import pytest

from hyundai_kia_connect_api.const import (
    CCI_MIN_LOGIN_INTERVAL_SECONDS,
    CCI_TOKEN_REFRESH_MARGIN_SECONDS,
    CCI_TOKEN_ROTATION_FLOOR_SECONDS,
)
from hyundai_kia_connect_api.exceptions import ServiceTemporaryUnavailable
from hyundai_kia_connect_api.KiaUvoApiEU import KiaUvoApiEU
from hyundai_kia_connect_api.Token import Token

POST = "hyundai_kia_connect_api.KiaUvoApiEU.requests.post"
GATE_BODY = '{"code":9035,"message":"Unusual activity has been detected"}'


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _jwt(claims: object) -> str:
    header = _b64(b'{"alg":"RS256","typ":"Refresh"}')
    return f"{header}.{_b64(json.dumps(claims).encode())}.signature"


def _jwt_ending_in(delta: dt.timedelta) -> str:
    return _jwt({"exp": int((dt.datetime.now(dt.UTC) + delta).timestamp())})


def _api() -> KiaUvoApiEU:
    return KiaUvoApiEU(region=1, brand=1, language="en")


def _token(non_ccs_refresh_token: str) -> Token:
    return Token(
        username="user@example.com",
        password="MyPassword123!",
        access_token="Bearer ccs-at",
        refresh_token="cci-rt",
        device_id="dev-1",
        valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(minutes=5),
        pin="1234",
        cci_access_token="cci-at",
        exchangeable_token="ex-at",
        exchangeable_refresh_token="ex-rt",
        non_ccs_token="non-ccs",
        non_ccs_refresh_token=non_ccs_refresh_token,
        id_token="id-t",
    )


def _resp(status: int, text: str) -> MagicMock:
    resp = MagicMock(status_code=status, text=text, headers={})
    resp.json.return_value = json.loads(text) if status == 200 else {}
    return resp


def _refresh_resp(non_ccs_refresh_token: str) -> MagicMock:
    return _resp(
        200,
        json.dumps(
            {
                "accessToken": "cci-at-new",
                "refreshToken": "cci-rt-new",
                "nonCcsToken": "non-ccs-new",
                "exchangeableAccessToken": "ex-at-new",
                "exchangeableRefreshToken": "ex-rt-new",
                "nonCcsRefreshToken": non_ccs_refresh_token,
                "idToken": "id-t-new",
            }
        ),
    )


def _close(a: dt.datetime, b: dt.datetime) -> bool:
    return abs((a - b).total_seconds()) < 5


# ── 1. reading the session end ──────────────────────────────────


def test_session_end_reads_exp():
    assert KiaUvoApiEU._cci_session_end(_jwt({"exp": 1765647476})) == (
        dt.datetime(2025, 12, 13, 17, 37, 56, tzinfo=dt.UTC)
    )


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "opaque-refresh-token-94-chars",
        "a.!!!not-base64!!!.c",
        f"a.{_b64(b'not json')}.c",
        f"a.{_b64(b'[1, 2]')}.c",
        _jwt({"sub": "no-exp"}),
        _jwt({"exp": "soon"}),
        _jwt({"exp": 10**20}),
    ],
)
def test_session_end_unreadable_is_none(raw):
    assert KiaUvoApiEU._cci_session_end(raw) is None


# ── 2. capping valid_until ──────────────────────────────────────


def test_cap_follows_session_end_before_ccs_expiry():
    now = dt.datetime.now(dt.UTC)
    ccs = now + dt.timedelta(minutes=54)
    capped = _api()._cci_cap_valid_until(ccs, _jwt_ending_in(dt.timedelta(minutes=30)))
    expected = now + dt.timedelta(minutes=30, seconds=-CCI_TOKEN_REFRESH_MARGIN_SECONDS)
    assert _close(capped, expected)


def test_cap_keeps_ccs_expiry_when_session_lasts_longer():
    ccs = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=54)
    assert (
        _api()._cci_cap_valid_until(ccs, _jwt_ending_in(dt.timedelta(hours=2))) == ccs
    )


def test_cap_keeps_ccs_expiry_without_session_end():
    ccs = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=54)
    assert _api()._cci_cap_valid_until(ccs, "opaque") == ccs


def test_cap_floor_applies():
    now = dt.datetime.now(dt.UTC)
    ccs = now + dt.timedelta(minutes=54)
    capped = _api()._cci_cap_valid_until(ccs, _jwt_ending_in(dt.timedelta(minutes=1)))
    expected = now + dt.timedelta(seconds=CCI_TOKEN_ROTATION_FLOOR_SECONDS)
    assert _close(capped, expected)


def test_login_caps_valid_until():
    api = _api()
    now = dt.datetime.now(dt.UTC)
    with (
        patch.object(api, "_get_stamp", return_value="stamp"),
        patch.object(api, "_get_device_id", return_value="dev-1"),
        patch.object(api, "_get_cookies", return_value={}),
        patch.object(api, "_set_session_language"),
        patch.object(
            api,
            "_login_with_password",
            return_value={
                "access_token": "Bearer ccs",
                "refresh_token": "cci-rt",
                "valid_until": now + dt.timedelta(minutes=54),
                "non_ccs_refresh_token": _jwt_ending_in(dt.timedelta(minutes=20)),
            },
        ),
    ):
        token = api.login("user@example.com", "MyPassword123!", pin="1234")

    expected = now + dt.timedelta(minutes=20, seconds=-CCI_TOKEN_REFRESH_MARGIN_SECONDS)
    assert _close(token.valid_until, expected)


@patch(POST)
def test_refresh_caps_valid_until(mock_post):
    now = dt.datetime.now(dt.UTC)
    new_rt = _jwt_ending_in(dt.timedelta(minutes=24))
    mock_post.side_effect = [
        _refresh_resp(new_rt),
        _resp(200, '{"accessToken":"ccs-new","expiresTime":3600}'),
    ]
    token = _api().refresh_access_token(_token(_jwt_ending_in(dt.timedelta(hours=1))))

    assert token.access_token == "Bearer ccs-new"
    assert token.non_ccs_refresh_token == new_rt
    expected = now + dt.timedelta(minutes=24, seconds=-CCI_TOKEN_REFRESH_MARGIN_SECONDS)
    assert _close(token.valid_until, expected)


# ── 3. session at its end ───────────────────────────────────────


@patch(POST)
def test_session_ending_logs_in_without_refresh(mock_post, caplog):
    api = _api()
    new_token = _token("fresh")
    token = _token(_jwt_ending_in(dt.timedelta(minutes=5)))
    with (
        patch.object(api, "login", return_value=new_token) as mock_login,
        caplog.at_level(logging.DEBUG),
    ):
        result = api.refresh_access_token(token)

    assert result is new_token
    mock_post.assert_not_called()
    mock_login.assert_called_once_with("user@example.com", "MyPassword123!", "1234")
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(
        r.levelno == logging.INFO and "session ends" in r.message
        for r in caplog.records
    )


def test_session_already_ended_logs_in_without_refresh():
    api = _api()
    token = _token(_jwt_ending_in(dt.timedelta(minutes=-10)))
    with (
        patch.object(api, "_refresh_cci_token") as mock_refresh,
        patch.object(api, "login", return_value=_token("fresh")) as mock_login,
    ):
        api.refresh_access_token(token)

    mock_refresh.assert_not_called()
    mock_login.assert_called_once()


def test_healthy_session_refreshes():
    api = _api()
    token = _token(_jwt_ending_in(dt.timedelta(hours=1)))
    refreshed = _token("refreshed")
    with (
        patch.object(api, "_refresh_cci_token", return_value=refreshed) as mock_refresh,
        patch.object(api, "login") as mock_login,
    ):
        assert api.refresh_access_token(token) is refreshed

    mock_refresh.assert_called_once_with(token)
    mock_login.assert_not_called()


# ── 4. error codes ──────────────────────────────────────────────


@patch(POST)
def test_9034_logs_info_and_logs_in(mock_post, caplog):
    mock_post.return_value = _resp(
        400, '{"code":9034,"message":"You have been logged out for security reasons"}'
    )
    api = _api()
    with (
        patch.object(api, "login", return_value=_token("fresh")) as mock_login,
        caplog.at_level(logging.DEBUG),
    ):
        api.refresh_access_token(_token("opaque"))

    mock_login.assert_called_once()
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(
        r.levelno == logging.INFO and "9034" in r.message for r in caplog.records
    )


@patch(POST)
def test_other_4xx_stays_warning(mock_post, caplog):
    mock_post.return_value = _resp(400, '{"code":9013,"message":"Invalid request"}')
    api = _api()
    with (
        patch.object(api, "login", return_value=_token("fresh")) as mock_login,
        caplog.at_level(logging.DEBUG),
    ):
        api.refresh_access_token(_token("opaque"))

    mock_login.assert_called_once()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "HTTP 400" in warnings[0].message


@patch(POST)
def test_5xx_is_raised_without_login(mock_post, caplog):
    mock_post.return_value = _resp(502, '{"code":9001,"message":"Bad gateway"}')
    api = _api()
    with (
        patch.object(api, "login") as mock_login,
        caplog.at_level(logging.DEBUG),
        pytest.raises(ServiceTemporaryUnavailable),
    ):
        api.refresh_access_token(_token("opaque"))

    mock_login.assert_not_called()
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize("code", [9035, 9036, 9037])
@patch(POST)
def test_gate_codes_still_fall_back_to_legacy(mock_post, code):
    mock_post.side_effect = [
        _resp(400, GATE_BODY.replace("9035", str(code))),
        _refresh_resp("opaque-new"),
        _resp(200, '{"accessToken":"ccs-new","expiresTime":3600}'),
    ]
    api = _api()
    with patch.object(api, "login") as mock_login:
        token = api.refresh_access_token(_token("opaque"))

    mock_login.assert_not_called()
    assert token.access_token == "Bearer ccs-new"
    legacy_url = mock_post.call_args_list[1].args[0]
    assert legacy_url.endswith("/domain/api/v2/auth/token-refresh")


# ── 5. minimum interval between automatic logins ────────────────


def _logged_in_ago(api: KiaUvoApiEU, seconds: float) -> None:
    api._cci_last_login = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=seconds)


def test_login_starts_the_interval():
    api = _api()
    info = {
        "access_token": "Bearer ccs",
        "refresh_token": "cci-rt",
        "valid_until": dt.datetime.now(dt.UTC) + dt.timedelta(minutes=54),
    }
    with (
        patch.object(api, "_get_stamp", return_value="stamp"),
        patch.object(api, "_get_device_id", return_value="dev-1"),
        patch.object(api, "_get_cookies", return_value={}),
        patch.object(api, "_set_session_language"),
        patch.object(api, "_login_with_password", return_value=info) as mock_password,
    ):
        assert api._cci_login_allowed()
        api.login("user@example.com", "MyPassword123!", pin="1234")
        assert not api._cci_login_allowed()
        # An explicit login is never held back.
        api.login("user@example.com", "MyPassword123!", pin="1234")

    assert mock_password.call_count == 2


def test_failed_login_does_not_start_the_interval():
    api = _api()
    with (
        patch.object(api, "_get_stamp", return_value="stamp"),
        patch.object(api, "_get_device_id", return_value="dev-1"),
        patch.object(api, "_get_cookies", return_value={}),
        patch.object(api, "_set_session_language"),
        patch.object(
            api, "_login_with_password", side_effect=ServiceTemporaryUnavailable("502")
        ),
        pytest.raises(ServiceTemporaryUnavailable),
    ):
        api.login("user@example.com", "MyPassword123!", pin="1234")

    assert api._cci_login_allowed()


def test_session_ending_soon_after_login_refreshes_first():
    api = _api()
    _logged_in_ago(api, 60)
    refreshed = _token("refreshed")
    with (
        patch.object(api, "_refresh_cci_token", return_value=refreshed) as mock_refresh,
        patch.object(api, "login") as mock_login,
    ):
        token = _token(_jwt_ending_in(dt.timedelta(minutes=5)))
        assert api.refresh_access_token(token) is refreshed

    mock_refresh.assert_called_once_with(token)
    mock_login.assert_not_called()


@pytest.mark.parametrize("code", [9013, 9034])
@patch(POST)
def test_rejected_refresh_soon_after_login_waits(mock_post, code):
    mock_post.return_value = _resp(400, json.dumps({"code": code, "message": "no"}))
    api = _api()
    _logged_in_ago(api, CCI_MIN_LOGIN_INTERVAL_SECONDS - 60)
    with (
        patch.object(api, "login") as mock_login,
        pytest.raises(ServiceTemporaryUnavailable, match=f"{code}.*next login"),
    ):
        api.refresh_access_token(_token("opaque"))

    mock_login.assert_not_called()


@patch(POST)
def test_retries_while_login_is_on_hold_send_nothing(mock_post):
    mock_post.return_value = _resp(400, '{"code":9034,"message":"logged out"}')
    api = _api()
    _logged_in_ago(api, 60)
    token = _token(_jwt_ending_in(dt.timedelta(minutes=5)))
    with patch.object(api, "login", return_value=_token("fresh")) as mock_login:
        for _ in range(3):
            with pytest.raises(ServiceTemporaryUnavailable):
                api.refresh_access_token(token)
        assert mock_post.call_count == 1
        mock_login.assert_not_called()

        _logged_in_ago(api, CCI_MIN_LOGIN_INTERVAL_SECONDS + 1)
        api.refresh_access_token(token)

    assert mock_post.call_count == 1
    mock_login.assert_called_once()


@patch(POST)
def test_rejected_refresh_after_interval_logs_in(mock_post):
    mock_post.return_value = _resp(400, '{"code":9034,"message":"logged out"}')
    api = _api()
    _logged_in_ago(api, CCI_MIN_LOGIN_INTERVAL_SECONDS + 1)
    new_token = _token("fresh")
    with patch.object(api, "login", return_value=new_token) as mock_login:
        assert api.refresh_access_token(_token("opaque")) is new_token

    mock_login.assert_called_once()
