"""Driving Insight (DI) client unit tests (EU CCI)."""

from __future__ import annotations

import datetime as dt
import json
from unittest.mock import MagicMock, patch

import requests

from hyundai_kia_connect_api.const import PressureUnit
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import (
    DailyDrivingStats,
    DayTripInfo,
    TripInfo,
    Vehicle,
)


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


def test_di_request_logs_unavailable_and_returns_none(caplog):
    caplog.set_level("DEBUG")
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
        assert api._di_request(token, vehicle, f"/tire/bound?vin={vehicle.VIN}") is None
        assert api._di_request(token, vehicle, f"/vehicle/{vehicle.VIN}") is None
    assert "DI read unavailable: /tire/bound HTTP 200" in caplog.text
    assert "DI read unavailable: /vehicle/{vin} HTTP 200" in caplog.text
    assert vehicle.VIN not in caplog.text
    assert body["resultMessage"] not in caplog.text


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


def test_ev_stats_row_date_shapes(caplog):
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
    assert "DI ev-stats skipped" in caplog.text
    assert "invalid date" in caplog.text


def test_di_totals_never_override_existing_lifetime_values():
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    vehicle.total_power_consumed = 1000000
    vehicle.total_power_regenerated = 250000
    with patch.object(api, "_di_request", return_value=_ev_stats_body()["data"]):
        api._update_di_ev_stats(_token(), vehicle)
    assert vehicle.total_power_consumed == 1000000
    assert vehicle.total_power_regenerated == 250000
    assert vehicle.energy_consumed_30d == 413480
    assert vehicle.energy_regenerated_30d == 68610


def test_ev_stats_merges_current_gspa_rows_without_losing_splits_or_days():
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    shared_date = dt.datetime(2026, 11, 23, tzinfo=api.data_timezone)
    other_date = dt.datetime(2026, 11, 22, tzinfo=api.data_timezone)
    current_gspa = [
        DailyDrivingStats(
            date=shared_date,
            total_consumed=2600,
            engine_consumption=1700,
            climate_consumption=0,
            onboard_electronics_consumption=400,
            battery_care_consumption=500,
            distance=9.0,
            distance_unit="mi",
        ),
        DailyDrivingStats(date=other_date, total_consumed=1200),
    ]
    vehicle.daily_stats = current_gspa
    data = _ev_stats_body()["data"]
    data["evDrivingInfoList"].append(
        {
            "date": "20261121",
            "powerConsumption": 1.5,
            "avrMileage": 5.0,
            "regenPower": 0.1,
        }
    )
    with patch.object(api, "_di_request", return_value=data):
        api._update_di_ev_stats(_token(), vehicle, gspa_daily_stats=current_gspa)
    assert len(vehicle.daily_stats) == 3
    shared = vehicle.daily_stats[0]
    assert shared.date == shared_date
    assert shared.total_consumed == 2600
    assert shared.engine_consumption == 1700
    assert shared.climate_consumption == 0
    assert shared.onboard_electronics_consumption == 400
    assert shared.battery_care_consumption == 500
    assert shared.regenerated_energy is None
    assert (shared.distance, shared.distance_unit) == (9.0, "mi")
    assert vehicle.daily_stats[1].date == other_date
    assert vehicle.daily_stats[2].total_consumed == 1500


def test_di_refresh_preserves_cached_gspa_row_and_prunes_old_dates():
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    vehicle.daily_stats = [
        DailyDrivingStats(
            date=dt.datetime(2026, 11, 23, tzinfo=api.data_timezone),
            total_consumed=1000,
            engine_consumption=800,
        ),
        DailyDrivingStats(
            date=dt.datetime(2026, 10, 1, tzinfo=api.data_timezone), total_consumed=2000
        ),
    ]
    with patch.object(api, "_di_request", return_value=_ev_stats_body()["data"]):
        api._update_di_ev_stats(_token(), vehicle)
    assert len(vehicle.daily_stats) == 1
    assert vehicle.daily_stats[0].total_consumed == 1000
    assert vehicle.daily_stats[0].engine_consumption == 800
    assert vehicle.daily_stats[0].regenerated_energy is None


def test_ev_stats_rounds_wh_and_rejects_nonfinite_fields():
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    body = _ev_stats_body()["data"]
    body["evStatistics"]["totalPowerConsumption"] = "NaN"
    body["evDrivingInfoList"] = [
        {
            "date": "20261123",
            "powerConsumption": "NaN",
            "avrMileage": 5.1,
            "regenPower": "inf",
        },
        {
            "date": "20261122",
            "powerConsumption": 2.01,
            "avrMileage": 5.1,
            "regenPower": 2.03,
        },
    ]
    with patch.object(api, "_di_request", return_value=body):
        api._update_di_ev_stats(_token(), vehicle)
    assert vehicle.energy_consumed_30d is None
    assert vehicle.energy_regenerated_30d == 68610
    assert vehicle.daily_stats[0].total_consumed is None
    assert vehicle.daily_stats[0].regenerated_energy is None
    assert vehicle.daily_stats[0].distance is None
    assert vehicle.daily_stats[1].total_consumed == 2010
    assert vehicle.daily_stats[1].regenerated_energy == 2030
    assert vehicle.daily_stats[1].distance == 10.3


def test_hyundai_cached_extras_pass_current_gspa_rows_to_di():
    from hyundai_kia_connect_api import HyundaiCciApiEU
    from hyundai_kia_connect_api.const import ENGINE_TYPES

    api = HyundaiCciApiEU(9, 2, "en")
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    vehicle.engine_type = ENGINE_TYPES.EV
    vehicle.odometer = (123.0, "km")
    history = {
        "drivingInfo": [
            {"drivingPeriod": 0, "totalPwrCsp": 2600, "calculativeOdo": 12}
        ],
        "drivingInfoDetail": [
            {
                "drivingDate": "20261123",
                "totalPwrCsp": 2600,
                "motorPwrCsp": 2100,
                "climatePwrCsp": 0,
                "calculativeOdo": 12,
            }
        ],
    }
    with (
        patch.object(
            api,
            "_get_driving_info",
            return_value={"drivingInfo": {"totalPwrCsp": 800000}},
        ),
        patch.object(api, "_get_driving_history", return_value=history),
        patch.object(api, "get_software_version", return_value=None),
        patch.object(api, "get_ota_updates", return_value=None),
        patch.object(api, "_get_valet_status", return_value=None),
        patch.object(api, "get_breakdowns", return_value=None),
        patch.object(api, "_di_request", return_value=_ev_stats_body()["data"]),
    ):
        api._update_vehicle_extras(_token(), vehicle)
    assert vehicle.total_power_consumed == 800000
    assert vehicle.energy_consumed_30d == 413480
    assert len(vehicle.daily_stats) == 1
    assert vehicle.daily_stats[0].total_consumed == 2600
    assert vehicle.daily_stats[0].engine_consumption == 2100
    assert vehicle.daily_stats[0].climate_consumption == 0
    assert vehicle.daily_stats[0].regenerated_energy is None


def test_di_only_rows_refresh_without_stale_totals():
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    vehicle.daily_stats = [
        DailyDrivingStats(
            date=dt.datetime(2026, 11, 23, tzinfo=api.data_timezone),
            total_consumed=1000,
        )
    ]
    with patch.object(api, "_di_request", return_value=_ev_stats_body()["data"]):
        api._update_di_ev_stats(_token(), vehicle)
    assert vehicle.daily_stats[0].total_consumed == 2550


def test_di_ev_stats_unexpected_failure_warns_without_payload(caplog):
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    with (
        patch.object(api, "_apply_di_tire_bound"),
        patch.object(api, "_update_di_trips"),
        patch.object(
            api, "_update_di_ev_stats", side_effect=RuntimeError("private response")
        ),
    ):
        api._update_di_data(_token(), vehicle)
    assert "DI ev-stats update failed (RuntimeError)" in caplog.text
    assert "private response" not in caplog.text


def test_empty_di_history_drops_di_rows_but_keeps_gspa():
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    gspa = DailyDrivingStats(
        date=dt.datetime(2026, 11, 22, tzinfo=api.data_timezone),
        engine_consumption=0,
    )
    with patch.object(
        api,
        "_di_request",
        side_effect=[_ev_stats_body()["data"], {"evDrivingInfoList": []}],
    ):
        api._update_di_ev_stats(_token(), vehicle, gspa_daily_stats=[gspa])
        assert len(vehicle.daily_stats) == 2
        api._update_di_ev_stats(_token(), vehicle)
    assert vehicle.daily_stats == [gspa]
    assert vehicle.energy_consumed_30d is None
    assert vehicle.energy_regenerated_30d is None


def test_failed_di_read_invalidates_rolling_totals_without_erasing_history(caplog):
    api = _api()
    vehicle = _vehicle_with_features("EV_ENERGY_USAGE")
    with patch.object(
        api, "_di_request", side_effect=[_ev_stats_body()["data"], None]
    ) as read:
        api._update_di_ev_stats(_token(), vehicle)
        previous = list(vehicle.daily_stats)
        api._update_di_ev_stats(_token(), vehicle)
    assert read.call_count == 2
    assert vehicle.energy_consumed_30d is None
    assert vehicle.energy_regenerated_30d is None
    assert vehicle.daily_stats == previous
    assert caplog.text.count("DI ev-stats unavailable") == 1
