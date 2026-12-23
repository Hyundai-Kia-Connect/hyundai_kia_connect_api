"""Tests for check_action_status in KiaUvoApiCA."""

from unittest.mock import MagicMock, patch

import pytest

from hyundai_kia_connect_api.const import ORDER_STATUS
from hyundai_kia_connect_api.exceptions import InvalidAPIResponseError
from hyundai_kia_connect_api.KiaUvoApiCA import KiaUvoApiCA
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle


def _status_body(api_result: str) -> dict:
    return {
        "responseHeader": {"responseCode": 0},
        "result": {"transaction": {"apiResult": api_result, "apiStatusCode": "S"}},
    }


class _FakeResponse:
    def __init__(self, json_data):
        self._payload = json_data

    def json(self):
        return self._payload


def _make_token():
    return Token(
        username="test-user",
        password="test-pass",
        pin="1234",
        access_token="Bearer access",
        refresh_token="refresh",
        device_id="0123456789abcdef0123456789abcdef",
    )


def _make_vehicle():
    return Vehicle(
        id="test-id",
        name="Ioniq 5",
        model="IONIQ 5",
        key="test-key",
    )


def _make_api():
    api = object.__new__(KiaUvoApiCA)
    api.brand = 2  # BRAND_HYUNDAI
    api.API_URL = "https://mybluelink.ca/tods/api/"
    api._sessions = MagicMock()
    return api


class TestCheckActionStatus:
    def test_single_request_per_poll(self):
        """One rmtsts POST per poll tick; the CA apps poll the same way."""
        api = _make_api()
        api.sessions.post.return_value = _FakeResponse(_status_body("C"))
        vehicle = _make_vehicle()
        token = _make_token()

        with patch.object(api, "_get_pin_token", return_value=""):
            result = api.check_action_status(token, vehicle, "tx-123")

        assert result == ORDER_STATUS.SUCCESS
        assert api.sessions.post.call_count == 1
        url = api.sessions.post.call_args[0][0]
        assert url == "https://mybluelink.ca/tods/api/rmtsts"

    def test_pending(self):
        api = _make_api()
        api.sessions.post.return_value = _FakeResponse(_status_body("P"))
        vehicle = _make_vehicle()
        token = _make_token()

        with patch.object(api, "_get_pin_token", return_value=""):
            result = api.check_action_status(token, vehicle, "tx-123")

        assert result == ORDER_STATUS.PENDING

    def test_error_envelope(self):
        api = _make_api()
        api.sessions.post.return_value = _FakeResponse(
            {"responseHeader": {"responseCode": 1}}
        )
        vehicle = _make_vehicle()
        token = _make_token()

        with patch.object(api, "_get_pin_token", return_value=""):
            result = api.check_action_status(token, vehicle, "tx-123")

        assert result == ORDER_STATUS.FAILED

    def test_unexpected_transaction_shape(self):
        api = _make_api()
        api.sessions.post.return_value = _FakeResponse(
            {"responseHeader": {"responseCode": 0}, "result": {}}
        )
        vehicle = _make_vehicle()
        token = _make_token()

        with (
            patch.object(api, "_get_pin_token", return_value=""),
            pytest.raises(InvalidAPIResponseError),
        ):
            api.check_action_status(token, vehicle, "tx-123")

    def test_synchronous_poll_recurses_until_done(self):
        api = _make_api()
        api.sessions.post.side_effect = [
            _FakeResponse(_status_body("P")),
            _FakeResponse(_status_body("C")),
        ]
        vehicle = _make_vehicle()
        token = _make_token()

        with (
            patch.object(api, "_get_pin_token", return_value=""),
            patch("hyundai_kia_connect_api.KiaUvoApiCA.time.sleep"),
        ):
            result = api.check_action_status(
                token, vehicle, "tx-123", synchronous=True, timeout=60
            )

        assert result == ORDER_STATUS.SUCCESS
        assert api.sessions.post.call_count == 2
