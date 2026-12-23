"""AU charge port door: CCS2 vehicles use /ccs2/control/portdoor, as the app does."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any
from unittest.mock import patch

import pytest
import requests

from hyundai_kia_connect_api.const import (
    BRAND_HYUNDAI,
    BRAND_KIA,
    BRANDS,
    CHARGE_PORT_ACTION,
    ENGINE_TYPES,
    REGION_AUSTRALIA,
    REGIONS,
)
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle
from hyundai_kia_connect_api.VehicleManager import VehicleManager

_BODY = {"retCode": "S", "resCode": "0000", "msgId": "MSG-1"}
_PIN_BODY = {"controlToken": "control", "expiresTime": 600}
_PATH = "/api/v2/spa/vehicles/VEHICLE-ID/"
_DEVICE_ID = "0123456789abcdef0123456789abcdef"


def _key(mapping: dict[int, str], value: str) -> int:
    return next(k for k, v in mapping.items() if v == value)


def _send(brand: str, ccs2: int, action: CHARGE_PORT_ACTION) -> list[dict[str, Any]]:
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
        device_id=_DEVICE_ID,
        valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
    )
    vehicle = Vehicle(
        id="VEHICLE-ID",
        VIN="VIN0000000000000",
        year=2024,
        engine_type=ENGINE_TYPES.EV,
        ccu_ccs2_protocol_support=ccs2,
    )
    with patch.object(requests.Session, "request", fake_request):
        assert api.charge_port_action(token, vehicle, action) == "MSG-1"
    return [r for r in sent if r["url"].endswith("portdoor")]


@pytest.mark.parametrize("brand", [BRAND_KIA, BRAND_HYUNDAI])
@pytest.mark.parametrize(
    ("action", "command"),
    [(CHARGE_PORT_ACTION.OPEN, "open"), (CHARGE_PORT_ACTION.CLOSE, "close")],
)
def test_au_ccs2_charge_port_matches_the_app(
    brand: str, action: CHARGE_PORT_ACTION, command: str
) -> None:
    (call,) = _send(brand, 1, action)
    assert call["method"] == "POST"
    assert call["url"].endswith(_PATH + "ccs2/control/portdoor")
    # Body the Kia Connect AU app sends for CCS2 cars (no deviceId).
    assert call["body"] == {"command": command}


@pytest.mark.parametrize(
    ("action", "value"),
    [(CHARGE_PORT_ACTION.OPEN, "open"), (CHARGE_PORT_ACTION.CLOSE, "close")],
)
def test_au_non_ccs2_charge_port_keeps_legacy_request(
    action: CHARGE_PORT_ACTION, value: str
) -> None:
    (call,) = _send(BRAND_KIA, 0, action)
    assert call["url"].endswith(_PATH + "control/portdoor")
    assert "/ccs2/" not in call["url"]
    assert call["body"] == {"action": value, "deviceId": _DEVICE_ID}
