"""GSPA location responses from a sleeping vehicle, with coordinates redacted."""

import datetime as dt
from unittest.mock import MagicMock, patch

import pytest
import requests

from hyundai_kia_connect_api.exceptions import (
    APIError,
    AuthenticationError,
    RateLimitingError,
    RequestTimeoutError,
)
from hyundai_kia_connect_api.GspaApiEU import GspaApiEU
from hyundai_kia_connect_api.HyundaiCciApiEU import HyundaiCciApiEU
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle
from hyundai_kia_connect_api.VehicleManager import VehicleManager

POLL_BODY = {
    "data": {
        "coord": {"lat": 52.52, "lon": 13.405, "type": 0, "alt": 0.0},
        "head": 270,
        "speed": {"value": 511, "unit": 0},
        "time": "20261112225947",
    },
    "metaInfo": {"retCode": "S", "resCode": "200-000", "message": "Success"},
}

POLL_BODY_WITH_FIX = {
    "data": {
        "coord": {"lat": 52.52, "lon": 13.405, "type": 0, "alt": 0.0},
        "head": 270,
        "speed": {"value": 0, "unit": 0},
        "time": "20261112230153",
    },
    "metaInfo": {"retCode": "S", "resCode": "200-000", "message": "Success"},
}


def _token() -> Token:
    return Token(
        username="user@test.com",
        password="MyPassword123!",
        access_token="Bearer ccs-token",
        refresh_token="REFRESHTOKEN1234567890123456789012345678901234567890",
        device_id="12345678-1234-1234-1234-123456789abc",
        valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
        user_id="test-uid-123",
    )


def _vehicle() -> Vehicle:
    vehicle = Vehicle(id="test-id")
    vehicle.id = "test123"
    return vehicle


def _api() -> GspaApiEU:
    return HyundaiCciApiEU(9, 2, "en")


def _manager() -> VehicleManager:
    manager = VehicleManager(9, 2, "user", "password", "1234", token=_token())
    vehicle = _vehicle()
    vehicle.location = (51.0, 12.0, dt.datetime(2026, 11, 12, 21, tzinfo=dt.UTC))
    manager.vehicles[vehicle.id] = vehicle
    return manager


def _resp(status_code: int, body: dict) -> MagicMock:
    resp = MagicMock(status_code=status_code)
    resp.json.return_value = body
    return resp


def test_manager_refresh_location_updates_vehicle_without_inventing_fix_time():
    manager = _manager()
    vehicle = manager.get_vehicle("test123")
    before = dt.datetime.now(dt.UTC)
    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get",
        return_value=_resp(200, POLL_BODY_WITH_FIX),
    ) as request:
        assert manager.update_vehicle_location(vehicle.id) is True
    assert (vehicle.location_latitude, vehicle.location_longitude) == (52.52, 13.405)
    assert vehicle.location_last_updated_at is None
    assert before <= vehicle.location_last_received_at <= dt.datetime.now(dt.UTC)
    assert vehicle.last_scanned_at is None
    request.assert_called_once()
    assert request.call_args.kwargs["timeout"] == (5, 145)
    assert request.call_args.args[0].endswith(
        "/gspa/v1/location/vehicles/test123/update-status"
    )


@pytest.mark.parametrize(
    "body",
    [
        POLL_BODY,
        {
            "data": {"coord": {"lat": 52.52, "lon": 13.405}},
            "metaInfo": {"retCode": "S"},
        },
        {
            "data": {"coord": {"lat": "NaN", "lon": 13.405}, "speed": {"value": 0}},
            "metaInfo": {"retCode": "S"},
        },
        {
            "data": {"coord": {"lat": 91, "lon": 13.405}, "speed": {"value": 0}},
            "metaInfo": {"retCode": "S"},
        },
    ],
)
def test_unusable_fix_keeps_last_position_and_timestamps(body):
    manager = _manager()
    vehicle = manager.get_vehicle("test123")
    previous = vehicle.location_last_updated_at
    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get", return_value=_resp(200, body)
    ):
        assert manager.update_vehicle_location(vehicle.id) is False
    assert (vehicle.location_latitude, vehicle.location_longitude) == (51.0, 12.0)
    assert vehicle.location_last_updated_at == previous
    assert vehicle.location_last_received_at is None


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (403, "403-006", "Invalid request id"),
        (400, "400-004", "Duplicated request"),
    ],
)
def test_duplicate_is_not_retried(status, code, message):
    manager = _manager()
    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get",
        return_value=_resp(
            status,
            {
                "data": {},
                "metaInfo": {"retCode": "F", "resCode": code, "message": message},
            },
        ),
    ) as request:
        assert manager.update_vehicle_location("test123") is False
    request.assert_called_once()


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, AuthenticationError),
        (429, RateLimitingError),
        (403, AuthenticationError),
        (500, APIError),
    ],
)
def test_errors_are_not_reported_as_no_fix(status, error):
    manager = _manager()
    with (
        patch(
            "hyundai_kia_connect_api.GspaApiEU.requests.get",
            return_value=_resp(
                status, {"metaInfo": {"retCode": "F", "resCode": "unknown"}}
            ),
        ),
        pytest.raises(error),
    ):
        manager.update_vehicle_location("test123")


def test_timeout_is_not_retried():
    manager = _manager()
    with (
        patch(
            "hyundai_kia_connect_api.GspaApiEU.requests.get",
            side_effect=requests.exceptions.ReadTimeout("timed out"),
        ) as request,
        pytest.raises(RequestTimeoutError),
    ):
        manager.update_vehicle_location("test123")
    request.assert_called_once()


def test_disabled_vehicle_does_not_send_location_request():
    manager = _manager()
    manager.get_vehicle("test123").enabled = False
    with patch("hyundai_kia_connect_api.GspaApiEU.requests.get") as request:
        assert manager.update_vehicle_location("test123") is False
    request.assert_not_called()


def test_cached_location_cannot_overwrite_fresh_poll():
    manager = _manager()
    vehicle = manager.get_vehicle("test123")
    api = manager.api
    assert isinstance(api, GspaApiEU)
    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get",
        return_value=_resp(200, POLL_BODY_WITH_FIX),
    ):
        assert manager.update_vehicle_location(vehicle.id)
    receipt = vehicle.location_last_received_at
    old = {"coord": {"lat": 51.0, "lon": 12.0}, "time": "20261112210001.384"}
    with patch.object(api, "_get_location_stored_status", return_value=old):
        api._update_vehicle_gspa_location(_token(), vehicle)
    assert (vehicle.location_latitude, vehicle.location_longitude) == (52.52, 13.405)
    assert vehicle.location_last_updated_at is None
    assert vehicle.location_last_received_at == receipt

    # Later the cache supplies a verifiable time (ISO is also supported).
    fresh_time = dt.datetime.now(dt.UTC)
    fresh = {
        "coord": {"lat": 52.52, "lon": 13.405},
        "time": fresh_time.isoformat(),
    }
    with patch.object(api, "_get_location_stored_status", return_value=fresh):
        api._update_vehicle_gspa_location(_token(), vehicle)
    assert vehicle.location_last_updated_at == fresh_time
    assert vehicle.location_last_received_at == receipt


def test_manager_only_geocodes_a_successful_poll():
    manager = _manager()
    manager.geocode_api_enable = True
    with (
        patch.object(
            manager.api, "update_vehicle_location", create=True, return_value=False
        ),
        patch.object(manager.api, "update_geocoded_location") as geocode,
    ):
        assert manager.update_vehicle_location("test123") is False
        geocode.assert_not_called()
    with (
        patch.object(
            manager.api, "update_vehicle_location", create=True, return_value=True
        ),
        patch.object(manager.api, "update_geocoded_location") as geocode,
    ):
        assert manager.update_vehicle_location("test123") is True
        geocode.assert_called_once()


def test_embedded_old_location_cannot_overwrite_fresh_poll():
    manager = _manager()
    vehicle = manager.get_vehicle("test123")
    api = manager.api
    assert isinstance(api, GspaApiEU)
    with patch(
        "hyundai_kia_connect_api.GspaApiEU.requests.get",
        return_value=_resp(200, POLL_BODY_WITH_FIX),
    ):
        assert manager.update_vehicle_location(vehicle.id)
    api._update_vehicle_properties_ccs2(
        vehicle,
        {
            "Location": {
                "GeoCoord": {"Latitude": 51.0, "Longitude": 12.0},
                "TimeStamp": {
                    "Year": 2026,
                    "Mon": 11,
                    "Day": 12,
                    "Hour": 21,
                    "Min": 0,
                    "Sec": 0,
                },
            }
        },
    )
    assert (vehicle.location_latitude, vehicle.location_longitude) == (52.52, 13.405)
    assert vehicle.location_last_updated_at is None


def test_unsupported_region_does_not_send_request():
    from hyundai_kia_connect_api.ApiImpl import ApiImpl

    manager = _manager()
    manager.api = ApiImpl()
    with pytest.raises(NotImplementedError):
        manager.update_vehicle_location("test123")


def test_geocoder_timeout_keeps_fix_and_discards_previous_address():
    manager = _manager()
    manager.geocode_api_enable = True
    vehicle = manager.get_vehicle("test123")
    vehicle.geocode = ("Old address", None)
    vehicle._geocode_latitude = 51.0
    vehicle._geocode_longitude = 12.0
    with patch(
        "requests.get",
        side_effect=[_resp(200, POLL_BODY_WITH_FIX), requests.Timeout()],
    ):
        assert manager.update_vehicle_location(vehicle.id) is True
    assert (vehicle.location_latitude, vehicle.location_longitude) == (52.52, 13.405)
    assert vehicle.location_last_received_at is not None
    assert vehicle.geocode == (None, None)
    assert vehicle._geocode_latitude is None
    assert vehicle._geocode_longitude is None
