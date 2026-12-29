"""Unmapped distance-unit codes must not crash the US status parsers."""

from typing import Any

import pytest

from hyundai_kia_connect_api.const import LENGTH_MILES
from hyundai_kia_connect_api.HyundaiBlueLinkApiUSA import HyundaiBlueLinkApiUSA
from hyundai_kia_connect_api.KiaUvoApiUSA import KiaUvoApiUSA
from hyundai_kia_connect_api.Vehicle import Vehicle


def _status(unit: int) -> dict[str, Any]:
    distance = {"value": 210, "unit": unit}
    by_fuel = {
        "evModeRange": distance,
        "gasModeRange": distance,
        "totalAvailableRange": distance,
    }
    return {
        "lowFuelLight": False,
        "dte": distance,
        "distanceToEmpty": distance,
        "evStatus": {"drvDistance": [{"rangeByFuel": by_fuel}]},
    }


def _update_hyundai(status: dict[str, Any]) -> Vehicle:
    api = HyundaiBlueLinkApiUSA.__new__(HyundaiBlueLinkApiUSA)
    api.data_timezone = HyundaiBlueLinkApiUSA.data_timezone
    vehicle = Vehicle(id="test-id")
    api._update_vehicle_properties(vehicle, {"vehicleStatus": status})
    return vehicle


def _update_kia(status: dict[str, Any]) -> Vehicle:
    api = KiaUvoApiUSA.__new__(KiaUvoApiUSA)
    api.data_timezone = KiaUvoApiUSA.data_timezone
    vehicle = Vehicle(id="test-id")
    report = {"vehicleStatusRpt": {"vehicleStatus": status}}
    api._update_vehicle_properties(vehicle, {"lastVehicleInfo": report})
    return vehicle


@pytest.mark.parametrize("update", [_update_hyundai, _update_kia])
def test_known_unit_keeps_ranges(update: Any) -> None:
    vehicle = update(_status(3))

    assert vehicle.total_driving_range == 210
    assert vehicle.total_driving_range_unit == LENGTH_MILES
    assert vehicle.ev_driving_range == 210
    assert vehicle.fuel_driving_range == 210


@pytest.mark.parametrize("update", [_update_hyundai, _update_kia])
def test_unknown_unit_leaves_ranges_unknown(
    update: Any, caplog: pytest.LogCaptureFixture
) -> None:
    vehicle = update(_status(70))

    assert vehicle.total_driving_range is None
    assert vehicle.ev_driving_range is None
    assert vehicle.fuel_driving_range is None
    assert vehicle.fuel_level_is_low is False
    assert "Unknown distance unit 70" in caplog.text


def test_kia_unknown_distance_to_empty_unit() -> None:
    status = _status(3)
    del status["evStatus"]
    status["distanceToEmpty"] = {"value": 210, "unit": 70}

    assert _update_kia(status).fuel_driving_range is None
