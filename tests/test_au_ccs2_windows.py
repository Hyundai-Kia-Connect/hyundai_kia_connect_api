"""AU window control: CCS2 vehicles use /ccs2/control/windowcurtain, as the app does."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any
from unittest.mock import patch

import pytest
import requests

from hyundai_kia_connect_api.ApiImpl import WindowRequestOptions
from hyundai_kia_connect_api.const import (
    BRAND_HYUNDAI,
    BRAND_KIA,
    BRANDS,
    ENGINE_TYPES,
    REGION_AUSTRALIA,
    REGIONS,
    SEAT_LOCATION,
    WINDOW_STATE,
)
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle
from hyundai_kia_connect_api.VehicleManager import VehicleManager

_BODY = {"retCode": "S", "resCode": "0000", "msgId": "MSG-1"}
_PIN_BODY = {"controlToken": "control", "expiresTime": 600}
_PATH = "/api/v2/spa/vehicles/VEHICLE-ID/"


def _key(mapping: dict[int, str], value: str) -> int:
    return next(k for k, v in mapping.items() if v == value)


def _send_windows(
    brand: str,
    ccs2: int,
    options: WindowRequestOptions,
    driver_seat_location: SEAT_LOCATION | None = None,
) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    def fake_request(
        self: requests.Session, method: str, url: str, **kwargs: Any
    ) -> requests.Response:
        sent.append({"method": method.upper(), "url": url, "body": kwargs.get("json")})
        response = requests.Response()
        response.status_code = 200
        response.url = url
        answer = _PIN_BODY if "/user/pin" in url else _BODY
        response._content = json.dumps(answer).encode()
        return response

    api = VehicleManager.get_implementation_by_region_brand(
        _key(REGIONS, REGION_AUSTRALIA), _key(BRANDS, brand), "en"
    )
    token = Token(
        username="user",
        password="password",
        pin="1234",
        access_token="Bearer access",
        refresh_token="refresh",
        device_id="0123456789abcdef0123456789abcdef",
        valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
    )
    vehicle = Vehicle(
        id="VEHICLE-ID",
        VIN="VIN0000000000000",
        year=2024,
        engine_type=ENGINE_TYPES.EV,
        ccu_ccs2_protocol_support=ccs2,
        driver_seat_location=driver_seat_location,
    )
    with patch.object(requests.Session, "request", fake_request):
        assert api.set_windows_state(token, vehicle, options) == "MSG-1"
    return sent


_ALL = WindowRequestOptions(
    front_left=WINDOW_STATE.CLOSED,
    front_right=WINDOW_STATE.CLOSED,
    back_left=WINDOW_STATE.CLOSED,
    back_right=WINDOW_STATE.CLOSED,
)


def _window_calls(sent: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in sent if r["url"].endswith("windowcurtain")]


@pytest.mark.parametrize("brand", [BRAND_KIA, BRAND_HYUNDAI])
def test_au_ccs2_close_all_matches_the_app(brand: str) -> None:
    calls = _window_calls(_send_windows(brand, 1, _ALL))
    assert len(calls) == 1
    assert calls[0]["method"] == "POST"
    assert calls[0]["url"].endswith(_PATH + "ccs2/control/windowcurtain")
    # Body the Kia Connect AU app sends for "close all windows" (RHD car).
    assert calls[0]["body"] == {
        "drvSeatWindow": 0,
        "psgSeatWindow": 0,
        "rlSeatWindow": 0,
        "rrSeatWindow": 0,
        "drvSeatLoc": "R",
    }


def test_au_ccs2_front_sides_swap_on_rhd() -> None:
    options = WindowRequestOptions(
        front_left=WINDOW_STATE.OPEN, front_right=WINDOW_STATE.VENTILATION
    )
    (call,) = _window_calls(_send_windows(BRAND_KIA, 1, options))
    # Right-hand drive: the driver's seat is the front-right window.
    assert call["body"] == {
        "psgSeatWindow": 1,
        "drvSeatWindow": 2,
        "drvSeatLoc": "R",
    }


def test_au_ccs2_curtains_follow_vehicle_driver_seat_location() -> None:
    options = WindowRequestOptions(
        front_left=WINDOW_STATE.OPEN,
        rear_left_curtain=WINDOW_STATE.CLOSED,
        rear_right_curtain=WINDOW_STATE.OPEN,
    )
    (call,) = _window_calls(
        _send_windows(BRAND_KIA, 1, options, driver_seat_location=SEAT_LOCATION.LEFT)
    )
    assert call["body"] == {
        "drvSeatWindow": 1,
        "rlSeatWindowCurtain": 0,
        "rrSeatWindowCurtain": 1,
        "drvSeatLoc": "L",
    }


def test_au_non_ccs2_windows_keep_legacy_endpoint() -> None:
    (call,) = _window_calls(_send_windows(BRAND_HYUNDAI, 0, _ALL))
    assert call["url"].endswith(_PATH + "control/windowcurtain")
    assert call["body"] == {
        "backLeft": 0,
        "backRight": 0,
        "frontLeft": 0,
        "frontRight": 0,
    }
