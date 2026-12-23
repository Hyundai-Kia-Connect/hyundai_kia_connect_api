"""CCS2 window control is shared by ApiImplType1.

Driver/passenger mapping follows ``_get_drv_seat_loc``: EU and CN use the
odometer unit (miles means right-hand drive), and India forces right-hand
drive the same way Australia does. Vehicles without CCS2 keep the legacy
endpoint. Australia itself is covered in ``test_au_ccs2_windows``.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any
from unittest.mock import patch

import requests

from hyundai_kia_connect_api.ApiImpl import WindowRequestOptions
from hyundai_kia_connect_api.const import (
    BRAND_KIA,
    BRANDS,
    ENGINE_TYPES,
    LENGTH_KILOMETERS,
    LENGTH_MILES,
    REGION_CHINA,
    REGION_EUROPE,
    REGION_INDIA,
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
    region: str,
    ccs2: int,
    options: WindowRequestOptions,
    odometer_unit: str | None = None,
    driver_seat_location: SEAT_LOCATION | None = None,
) -> dict[str, Any]:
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
        _key(REGIONS, region), _key(BRANDS, BRAND_KIA), "en"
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
    vehicle._odometer_unit = odometer_unit
    with patch.object(requests.Session, "request", fake_request):
        assert api.set_windows_state(token, vehicle, options) == "MSG-1"
    calls = [r for r in sent if r["url"].endswith("windowcurtain")]
    assert len(calls) == 1
    return calls[0]


_FRONT = WindowRequestOptions(
    front_left=WINDOW_STATE.OPEN,
    front_right=WINDOW_STATE.VENTILATION,
    back_left=WINDOW_STATE.CLOSED,
    back_right=WINDOW_STATE.OPEN,
)


def test_eu_ccs2_lhd_keeps_physical_front_sides() -> None:
    call = _send_windows(REGION_EUROPE, 1, _FRONT, LENGTH_KILOMETERS)
    assert call["method"] == "POST"
    assert call["url"].endswith(_PATH + "ccs2/control/windowcurtain")
    assert call["body"] == {
        "drvSeatWindow": 1,
        "psgSeatWindow": 2,
        "rlSeatWindow": 0,
        "rrSeatWindow": 1,
        "drvSeatLoc": "L",
    }


def test_eu_ccs2_without_odometer_unit_defaults_to_lhd() -> None:
    call = _send_windows(REGION_EUROPE, 1, _FRONT)
    assert call["body"]["drvSeatLoc"] == "L"
    assert call["body"]["drvSeatWindow"] == 1
    assert call["body"]["psgSeatWindow"] == 2


def test_eu_ccs2_miles_swap_front_sides_only() -> None:
    options = WindowRequestOptions(
        front_left=WINDOW_STATE.OPEN,
        front_right=WINDOW_STATE.VENTILATION,
        back_left=WINDOW_STATE.CLOSED,
        back_right=WINDOW_STATE.OPEN,
        rear_left_curtain=WINDOW_STATE.CLOSED,
        rear_right_curtain=WINDOW_STATE.OPEN,
    )
    call = _send_windows(REGION_EUROPE, 1, options, LENGTH_MILES)
    assert call["url"].endswith(_PATH + "ccs2/control/windowcurtain")
    # Miles (UK, Ireland): the driver seat is the front-right window.
    # Rear windows and curtains stay on their physical sides.
    assert call["body"] == {
        "psgSeatWindow": 1,
        "drvSeatWindow": 2,
        "rlSeatWindow": 0,
        "rrSeatWindow": 1,
        "rlSeatWindowCurtain": 0,
        "rrSeatWindowCurtain": 1,
        "drvSeatLoc": "R",
    }


def test_eu_ccs2_vehicle_driver_seat_location_wins_over_odometer() -> None:
    options = WindowRequestOptions(front_left=WINDOW_STATE.OPEN)
    call = _send_windows(
        REGION_EUROPE,
        1,
        options,
        LENGTH_KILOMETERS,
        driver_seat_location=SEAT_LOCATION.RIGHT,
    )
    assert call["body"] == {"psgSeatWindow": 1, "drvSeatLoc": "R"}


def test_in_ccs2_is_rhd_even_with_kilometres() -> None:
    call = _send_windows(REGION_INDIA, 1, _FRONT, LENGTH_KILOMETERS)
    assert call["url"].endswith(_PATH + "ccs2/control/windowcurtain")
    assert call["body"]["drvSeatWindow"] == 2
    assert call["body"]["psgSeatWindow"] == 1
    assert call["body"]["rlSeatWindow"] == 0
    assert call["body"]["rrSeatWindow"] == 1
    assert call["body"]["drvSeatLoc"] == "R"


def test_cn_ccs2_kilometres_stay_lhd() -> None:
    call = _send_windows(REGION_CHINA, 1, _FRONT, LENGTH_KILOMETERS)
    assert call["url"].endswith(_PATH + "ccs2/control/windowcurtain")
    assert call["body"]["drvSeatWindow"] == 1
    assert call["body"]["psgSeatWindow"] == 2
    assert call["body"]["drvSeatLoc"] == "L"


def test_eu_non_ccs2_windows_keep_legacy_endpoint() -> None:
    call = _send_windows(
        REGION_EUROPE,
        0,
        WindowRequestOptions(
            front_left=WINDOW_STATE.CLOSED,
            front_right=WINDOW_STATE.CLOSED,
            back_left=WINDOW_STATE.CLOSED,
            back_right=WINDOW_STATE.CLOSED,
        ),
        LENGTH_MILES,
    )
    assert call["url"].endswith(_PATH + "control/windowcurtain")
    assert call["body"] == {
        "backLeft": 0,
        "backRight": 0,
        "frontLeft": 0,
        "frontRight": 0,
    }
