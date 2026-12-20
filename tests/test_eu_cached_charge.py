"""Exercise the cached charge guard by varying the EU IONIQ 5 capture."""

from unittest.mock import patch

import pytest

from hyundai_kia_connect_api.const import BRANDS, ENGINE_TYPES
from hyundai_kia_connect_api.KiaUvoApiEU import KiaUvoApiEU
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle
from tests.fixture_helpers import load_fixture


@pytest.fixture(params=BRANDS, ids=BRANDS.values())
def cached_charge(request):
    scenario = load_fixture("updates/eu_hyundai_ioniq5_1681.json")
    key = "GET /vehicles/VEHICLE-1/ccs2/carstatus/latest"
    body = scenario["responses"][key]["body"]
    state = body["resMsg"]["state"]["Vehicle"]
    api = KiaUvoApiEU(region=1, brand=request.param, language="en")
    vehicle = Vehicle(
        id="VEHICLE-1", engine_type=ENGINE_TYPES.EV, ccu_ccs2_protocol_support=0
    )

    def read() -> int | None:
        api.update_vehicle_with_cached_state(Token("user", "password"), vehicle)
        return vehicle.ev_battery_percentage

    with (
        patch.object(api.session, "get") as get,
        patch.object(api, "_set_cached_location_park"),
        patch.object(api, "_get_driving_info", return_value=None),
    ):
        get.return_value.json.return_value = body
        yield state, read


@pytest.mark.parametrize(
    ("total", "ev", "unit", "expected"),
    [
        (0, 0, 1, 0),
        (1, 1, 1, 0),
        (99, 99, 1, 0),
        (100, 100, 1, None),
        (318, 317, 1, 0),
        (318, None, 1, 0),
        (318, 318, 2, 0),
        (318, 318, 70, 0),
        (1023, 1023, 1, 0),
    ],
)
def test_only_mask_zero_for_matching_long_ranges_in_km(
    cached_charge, total, ev, unit, expected
):
    state, read = cached_charge
    state["Drivetrain"]["FuelSystem"]["DTE"].update(Total=total, EV=ev, Unit=unit)
    assert read() == expected


def test_conflict_clears_previous_charge_and_recovers(cached_charge):
    state, read = cached_charge

    # The owner reported just these fields for the two surrounding polls.
    def poll(charge: int, km: int, ign3: int) -> int | None:
        state["Green"]["BatteryManagement"]["BatteryRemain"]["Ratio"] = charge
        state["Drivetrain"]["FuelSystem"]["DTE"].update(Total=km, EV=km)
        state["Electronics"]["PowerSupply"]["Ignition3"] = ign3
        return read()

    assert poll(80, 318, 0) == 80
    assert poll(0, 318, 1) is None
    assert poll(80, 317, 0) == 80


def test_conflict_without_operating_flags(cached_charge):
    state, read = cached_charge
    del state["DrivingReady"]
    del state["Electronics"]["PowerSupply"]["Ignition3"]
    del state["Green"]["ChargingInformation"]["Charging"]["State"]
    assert read() is None
