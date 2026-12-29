"""Unmapped unit codes and missing ranges must not crash the IN status parser."""

from typing import Any

import pytest

from hyundai_kia_connect_api.const import LENGTH_KILOMETERS
from hyundai_kia_connect_api.KiaUvoApiIN import KiaUvoApiIN
from hyundai_kia_connect_api.Vehicle import Vehicle


def _update(state: dict[str, Any]) -> Vehicle:
    vehicle = Vehicle(id="test-id")
    KiaUvoApiIN(6, 2, "en")._update_vehicle_properties(vehicle, state)
    return vehicle


def _state(unit: int, value: float | None = 300.04) -> dict[str, Any]:
    distance = {"value": value, "unit": unit}
    by_fuel = {"evModeRange": distance, "totalAvailableRange": distance}
    return {
        "engine": True,
        "dte": distance,
        "evStatus": {"drvDistance": [{"rangeByFuel": by_fuel}]},
    }


def test_known_unit_keeps_ranges() -> None:
    vehicle = _update(_state(1))

    assert vehicle.fuel_driving_range == 300.04
    assert vehicle.ev_driving_range == 300.0
    assert vehicle.total_driving_range == 300.0
    assert vehicle.total_driving_range_unit == LENGTH_KILOMETERS


def test_unknown_unit_leaves_ranges_unknown(caplog: pytest.LogCaptureFixture) -> None:
    vehicle = _update(_state(70))

    assert vehicle.fuel_driving_range is None
    assert vehicle.ev_driving_range is None
    assert vehicle.total_driving_range is None
    assert vehicle.engine_is_running is True
    assert "Unknown distance unit 70" in caplog.text


def test_missing_range_is_unknown() -> None:
    vehicle = _update(_state(1, None))

    assert vehicle.ev_driving_range is None
    assert vehicle.total_driving_range is None


@pytest.mark.parametrize(
    "air_temp", [{"value": "02H", "unit": 9}, {"value": "FFH", "unit": 0}]
)
def test_unparsable_air_temperature_is_skipped(air_temp: dict[str, Any]) -> None:
    vehicle = _update({"engine": True, "airTemp": air_temp})

    assert vehicle.air_temperature is None
    assert vehicle.engine_is_running is True
