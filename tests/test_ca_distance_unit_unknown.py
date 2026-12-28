"""Unmapped distance-unit codes must not crash the CA status and service parsers.

Same class as the EU legacy parser fix: an unmapped code leaves that distance
unknown instead of raising KeyError and aborting the whole update.
"""

from typing import Any

from hyundai_kia_connect_api.const import LENGTH_KILOMETERS
from hyundai_kia_connect_api.KiaUvoApiCA import KiaUvoApiCA
from hyundai_kia_connect_api.Vehicle import Vehicle
from tests.fixture_helpers import load_fixture

RANGES = ("totalAvailableRange", "evModeRange", "gasModeRange")


def _ca_api() -> KiaUvoApiCA:
    api = KiaUvoApiCA.__new__(KiaUvoApiCA)
    api.data_timezone = KiaUvoApiCA.data_timezone
    return api


def _status_with_unit(code: int) -> dict[str, Any]:
    state = load_fixture("updates/responses/ca_kia_lstvhclsts_881.json")["result"]
    by_fuel = state["status"]["evStatus"]["drvDistance"][0]["rangeByFuel"]
    for name in RANGES:
        by_fuel[name]["unit"] = code
    return state


def test_known_unit_keeps_ranges() -> None:
    vehicle = Vehicle(id="test-id")

    _ca_api()._update_vehicle_properties_base(vehicle, _status_with_unit(1))

    assert vehicle.total_driving_range == 441
    assert vehicle.total_driving_range_unit == LENGTH_KILOMETERS
    assert vehicle.ev_driving_range == 20
    assert vehicle.fuel_driving_range == 421


def test_unknown_unit_leaves_ranges_unknown(caplog: Any) -> None:
    vehicle = Vehicle(id="test-id")

    _ca_api()._update_vehicle_properties_base(vehicle, _status_with_unit(70))

    assert vehicle.total_driving_range is None
    assert vehicle.ev_driving_range is None
    assert vehicle.fuel_driving_range is None
    assert vehicle.car_battery_percentage is not None
    assert "Unknown distance unit 70" in caplog.text


def test_unknown_gas_range_unit_falls_back_to_dte() -> None:
    state = _status_with_unit(70)
    state["status"]["dte"] = {"value": 300, "unit": 1}
    vehicle = Vehicle(id="test-id")

    _ca_api()._update_vehicle_properties_base(vehicle, state)

    assert vehicle.fuel_driving_range == 300


def test_unknown_service_units_leave_distances_unknown() -> None:
    state = {
        "currentOdometer": 15234,
        "currentOdometerUnit": 70,
        "imatServiceOdometer": 6000,
        "imatServiceOdometerUnit": 70,
        "msopServiceOdometer": 12000,
        "msopServiceOdometerUnit": 1,
    }
    vehicle = Vehicle(id="test-id")

    _ca_api()._update_vehicle_properties_service(vehicle, state)

    assert vehicle.odometer is None
    assert vehicle.next_service_distance is None
    assert vehicle.last_service_distance == 12000
