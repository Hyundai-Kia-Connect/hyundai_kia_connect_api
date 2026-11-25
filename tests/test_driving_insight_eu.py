"""Driving Insight (DI) client unit tests (EU CCI)."""

from __future__ import annotations

import datetime as dt
import json
from unittest.mock import MagicMock, patch

import requests

from hyundai_kia_connect_api.const import PressureUnit
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import DayTripInfo, TripInfo, Vehicle


def _api():
    from hyundai_kia_connect_api import KiaCciApiEU

    return KiaCciApiEU(9, 1, "en")


def _token() -> Token:
    return Token(
        username="u",
        password="p",
        access_token="Bearer access",
        device_id="0123456789abcdef0123456789abcdef",
        cci_access_token="cci-token",
    )


def _answered(body: dict, status: int = 200):
    def fake(url, **kwargs):  # requests.get
        response = requests.Response()
        response.status_code = status
        response.url = url
        response._content = b"" if body is None else json.dumps(body).encode()
        return response

    return fake


def test_di_request_logs_unavailable_and_returns_none():
    api = _api()
    vehicle = Vehicle(id="VEHICLE-1", name="EV", VIN="TESTVIN0000000001")
    token = _token()
    token.di_access_token = "DI"
    token.di_token_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    body = {
        "status": "fail",
        "resultCode": 400000,
        "resultMessage": "nope",
        "data": None,
    }
    with patch(
        "hyundai_kia_connect_api.driving_insight_eu.requests.get", _answered(body)
    ):
        assert api._di_request(token, vehicle, "/tire/bound") is None


def test_ensure_di_token_exchanges_and_caches():
    api = _api()
    token = _token()
    with patch.object(
        api,
        "_exchange_ccs_token",
        return_value=("DIACCESS", dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)),
    ) as exchange:
        assert api._ensure_di_token(token) is True
        assert token.di_access_token == "DIACCESS"
        exchange.assert_called_once()
        assert exchange.call_args.kwargs.get("service_type") == "DI"


def test_ensure_di_token_false_on_exchange_failure():
    api = _api()
    token = _token()
    with patch.object(api, "_exchange_ccs_token", side_effect=Exception("down")):
        assert api._ensure_di_token(token) is False
    assert token.di_access_token is None


def _bound_body() -> dict:
    return {
        "status": "success",
        "resultCode": 200000,
        "resultMessage": "success",
        "data": {
            "firstFl": 2.3,
            "firstFr": 2.2,
            "firstRl": 2.3,
            "firstRr": 2.3,
            "firstUnit": 2,
            "tireTime": "20261115120245",
        },
    }


def _vehicle_with_features(*features: str) -> Vehicle:
    vehicle = Vehicle(id="VEHICLE-1", name="SF", VIN="TESTVIN0000000001")
    vehicle.driving_insight_supported_features = list(features)
    vehicle.tire_pressure_unit = PressureUnit.BAR
    return vehicle


def test_di_tire_bound_fills_display_unit_values():
    api = _api()
    vehicle = _vehicle_with_features("TIRE_PRESSURE")
    token = _token()
    token.di_access_token = "DI"
    token.di_token_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    with patch(
        "hyundai_kia_connect_api.driving_insight_eu.requests.get",
        _answered(_bound_body()),
    ):
        api._apply_di_tire_bound(token, vehicle)
    assert vehicle.tire_pressure_front_left == 2.3
    assert vehicle.tire_pressure_front_right == 2.2
    assert vehicle.tire_pressure_last_updated_at is not None


def test_di_tire_bound_skips_without_the_feature():
    api = _api()
    vehicle = _vehicle_with_features("TRIPS")
    token = _token()
    token.di_access_token = "DI"
    token.di_token_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    with patch(
        "hyundai_kia_connect_api.driving_insight_eu.requests.get",
        MagicMock(side_effect=_answered(_bound_body())),
    ) as get:
        api._apply_di_tire_bound(token, vehicle)
    get.assert_not_called()
    assert vehicle.tire_pressure_front_left is None


def test_di_tire_bound_unit_mismatch_skips_the_fill():
    api = _api()
    vehicle = _vehicle_with_features("TIRE_PRESSURE")
    vehicle.tire_pressure_unit = PressureUnit.PSI
    token = _token()
    token.di_access_token = "DI"
    token.di_token_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    with patch(
        "hyundai_kia_connect_api.driving_insight_eu.requests.get",
        _answered(_bound_body()),
    ):
        api._apply_di_tire_bound(token, vehicle)
    assert vehicle.tire_pressure_front_left is None


def _days_body(recent: str = "20261124") -> dict:
    return {
        "status": "success",
        "resultCode": 200000,
        "resultMessage": "success",
        "data": {
            "recentTripDate": recent,
            "tripDays": {
                "month": recent[:6],
                "trips": [{"day": 1, "tripCnt": 5}, {"day": 2, "tripCnt": 2}],
            },
        },
    }


def _trip_day_body() -> dict:
    return {
        "status": "success",
        "resultCode": 200000,
        "resultMessage": "success",
        "data": {
            "summary": {"totalDrvTime": 64, "totalDrvDist": 57.4},
            "content": [
                {
                    "ignOnTime": "2026-11-15T12:58:38+02:00",
                    "ignOffTime": "2026-11-15T13:02:46+02:00",
                    "drvDist": 2.0,
                    "drvTime": 4,
                    "avgSpeed": 32.0,
                    "maxSpeed": 68.0,
                    "idleTime": 0,
                },
            ],
        },
    }


def test_di_trips_fill_month_and_day_info():
    api = _api()
    vehicle = _vehicle_with_features("TRIPS")
    token = _token()
    token.di_access_token = "DI"
    token.di_token_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    answers = {
        "trip/days/recent": _days_body(),
        "drive-history/trip": _trip_day_body(),
        "odometer": {
            "status": "success",
            "resultCode": 200000,
            "resultMessage": "success",
            "data": {"value": 13520},
        },
    }

    def route(url, **kwargs):
        for needle, body in answers.items():
            if needle in url:
                return _answered(body)(url, **kwargs)
        raise AssertionError(f"unexpected DI url {url}")

    with patch(
        "hyundai_kia_connect_api.driving_insight_eu.requests.get",
        MagicMock(side_effect=route),
    ) as get:
        api._update_di_trips(token, vehicle)
    requested = " ".join(str(c.args[0]) for c in get.call_args_list)
    assert vehicle.month_trip_info is not None
    assert vehicle.month_trip_info.day_list[0].trip_count == 5
    assert vehicle.day_trip_info is not None
    assert vehicle.day_trip_info.trip_list[0].drive_time == 4
    # odometer read only when the stored-status carried none: this vehicle
    # starts with no odometer, so one read happens
    assert "odometer" in requested


def test_di_trips_skip_day_read_when_same_day_count_matches():
    api = _api()
    vehicle = _vehicle_with_features("TRIPS")
    vehicle.day_trip_info = DayTripInfo(
        yyyymmdd="20261124",
        summary=TripInfo(drive_time=1),
        trip_list=[TripInfo(drive_time=4)],
    )
    token = _token()
    token.di_access_token = "DI"
    token.di_token_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    days = _days_body()
    days["data"]["tripDays"]["trips"].append({"day": 24, "tripCnt": 1})
    with patch(
        "hyundai_kia_connect_api.driving_insight_eu.requests.get",
        MagicMock(side_effect=_answered(days)),
    ) as get:
        api._update_di_trips(token, vehicle)
    requested = " ".join(str(c.args[0]) for c in get.call_args_list)
    assert "drive-history/trip?" not in requested
    assert vehicle.month_trip_info is not None  # month still fills


def test_di_trips_refetch_day_read_when_count_grows():
    """Same day, more trips uploaded than the cached read holds: the day
    read refreshes (cdnninja, #1641) — a day-keyed skip would freeze the
    day's list until midnight."""
    api = _api()
    vehicle = _vehicle_with_features("TRIPS")
    vehicle.day_trip_info = DayTripInfo(
        yyyymmdd="20261124",
        summary=TripInfo(drive_time=1),
        trip_list=[TripInfo(drive_time=4)],
    )
    token = _token()
    token.di_access_token = "DI"
    token.di_token_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    days = _days_body()
    days["data"]["tripDays"]["trips"].append({"day": 24, "tripCnt": 2})
    with patch(
        "hyundai_kia_connect_api.driving_insight_eu.requests.get",
        MagicMock(side_effect=_answered(days)),
    ) as get:
        api._update_di_trips(token, vehicle)
    requested = " ".join(str(c.args[0]) for c in get.call_args_list)
    assert "drive-history/trip?" in requested


def test_di_trip_parses_iso_capture_timestamps():
    """Live captures carry ISO-8601 ignOnTime/ignOffTime with offsets; the
    legacy compact 14-digit form stays supported."""
    from hyundai_kia_connect_api.driving_insight_eu import _di_trip

    iso = _di_trip(
        {
            "ignOnTime": "2026-11-20T15:04:07+01:00",
            "ignOffTime": "2026-11-20T16:04:07+02:00",
            "drvTime": 4,
            "drvDist": 2.0,
            "avgSpeed": 32.0,
            "maxSpeed": 68.0,
            "idleTime": 0,
        }
    )
    assert iso.hhmmss == "150407"
    assert iso.end_hhmmss == "160407"
    compact = _di_trip({"ignOnTime": "20261120150407", "drvTime": 4})
    assert compact.hhmmss == "150407"


def _ev_stats_body() -> dict:
    return {
        "status": "success",
        "resultCode": 200000,
        "resultMessage": "success",
        "data": {
            "evStatistics": {"totalPowerConsumption": 413.48, "totalRegenPower": 68.61},
            "evDrivingInfoList": [
                {
                    "date": "20261123",
                    "powerConsumption": 2.55,
                    "avrMileage": 5.1,
                    "regenPower": 0.42,
                },
            ],
        },
    }


def test_ev_stats_rows_scale_once():
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    token = _token()
    token.di_access_token = "DI"
    token.di_token_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    with patch(
        "hyundai_kia_connect_api.driving_insight_eu.requests.get",
        MagicMock(side_effect=_answered(_ev_stats_body())),
    ):
        api._update_di_ev_stats(token, vehicle)
    assert vehicle.total_power_consumed == 413480
    row = vehicle.daily_stats[0]
    assert row.total_consumed == 2550  # 2.55 kWh = 2550 Wh, scaled once
    assert row.regenerated_energy == 420
    assert row.distance == 13.0  # 2.55 kWh x 5.1 km/kWh


def test_ev_stats_row_date_shapes():
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    token = _token()
    token.di_access_token = "DI"
    token.di_token_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    body = _ev_stats_body()
    body["data"]["evDrivingInfoList"] = [
        {
            "date": "20261123",
            "powerConsumption": 1.0,
            "avrMileage": 5.0,
            "regenPower": 0.0,
        },
        {
            "date": "2026-11-23",
            "powerConsumption": 2.0,
            "avrMileage": 5.0,
            "regenPower": 0.0,
        },
    ]
    with patch(
        "hyundai_kia_connect_api.driving_insight_eu.requests.get",
        MagicMock(side_effect=_answered(body)),
    ):
        api._update_di_ev_stats(token, vehicle)
    assert [r.date.strftime("%Y%m%d") for r in vehicle.daily_stats] == ["20261123"]
