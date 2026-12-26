"""Driving Insight (DI) client unit tests (EU CCI)."""

from __future__ import annotations

import datetime as dt
import json
from unittest.mock import MagicMock, patch

import requests

from hyundai_kia_connect_api.const import PressureUnit
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle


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
