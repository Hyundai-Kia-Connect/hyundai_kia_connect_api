"""ConnectorFastening.State is exposed as an enum; State 1 drives the plug sensor.

Both CCS2 parsers (ApiImplType1 legacy path and GspaApiEU CCI path) read
the same wire block. State 1 proves the cable is in; on Kia 0 is ambiguous —
unplugged vs plugged while the car only locks the connector during a
session (Hyundai-Kia-Connect/kia_uvo#2069) — so the plug sensor reads
True only for state 1 and stays unknown otherwise, except where
Fastening 0 tracks the cable: Hyundai EU legacy statuses that omit
Green.ChargingConnector (Tucson PHEV, #1613), and EU statuses that omit
both that block and Charging.State (Hyundai-Kia-Connect/kia_uvo#2176).
Unknown or unexpected raw values must not raise.
"""

import pytest

from hyundai_kia_connect_api.ApiImplType1 import ApiImplType1
from hyundai_kia_connect_api.const import CONNECTOR_FASTENING_STATE
from hyundai_kia_connect_api.KiaCciApiEU import KiaCciApiEU
from hyundai_kia_connect_api.KiaUvoApiEU import KiaUvoApiEU
from hyundai_kia_connect_api.Vehicle import Vehicle
from tests.fixture_helpers import load_fixture

STATE_FIXTURE = "eu_kia_ev9_2024_ccs2.json"


def _type1_api() -> ApiImplType1:
    api = ApiImplType1.__new__(ApiImplType1)
    api.data_timezone = None
    api.temperature_range = [x * 0.5 for x in range(28, 60)]
    return api


def _cci_api() -> KiaCciApiEU:
    return KiaCciApiEU(9, 1, "en")


@pytest.fixture(params=[_type1_api, _cci_api], ids=["type1", "cci"])
def parser_api(request):
    return request.param()


@pytest.fixture
def state():
    return load_fixture(STATE_FIXTURE)


@pytest.fixture
def vehicle() -> Vehicle:
    return Vehicle(id="test-id")


def test_reported_state_populates_enum_plug_on_state_1(state, vehicle):
    # EV9 fixture: fastening 0 (ambiguous -> unknown); then 1 (cable in,
    # also true when the car locks only during a session). Type1 only: the
    # CCI arms are pinned by gspa stored-status snapshots (fastening 0/1,
    # both brands).
    _type1_api()._update_vehicle_properties_ccs2(vehicle, state)
    assert (
        vehicle.ev_connector_fastening_state is CONNECTOR_FASTENING_STATE.DISCONNECTED
    )
    assert vehicle.ev_battery_is_plugged_in is None

    state["Green"]["ChargingInformation"].update({"ConnectorFastening": {"State": 1}})
    _type1_api()._update_vehicle_properties_ccs2(vehicle, state)
    assert vehicle.ev_connector_fastening_state is CONNECTOR_FASTENING_STATE.CONNECTED
    assert vehicle.ev_battery_is_plugged_in is True


def test_unknown_value_does_not_crash(parser_api, state, vehicle):
    # Unexpected value -> None (no truthy junk), parser keeps going.
    state["Green"]["ChargingInformation"].update({"ConnectorFastening": {"State": 5}})
    parser_api._update_vehicle_properties_ccs2(vehicle, state)
    assert vehicle.ev_connector_fastening_state is None
    assert vehicle.ev_battery_is_plugged_in is None


def test_unreported_block_leaves_unknown(parser_api, state, vehicle):
    state["Green"]["ChargingInformation"].pop("ConnectorFastening")
    parser_api._update_vehicle_properties_ccs2(vehicle, state)
    assert vehicle.ev_connector_fastening_state is None
    assert vehicle.ev_battery_is_plugged_in is None


def _type1_api_of_brand(brand) -> ApiImplType1:
    api = ApiImplType1.__new__(ApiImplType1)
    api.data_timezone = None
    api.temperature_range = [x * 0.5 for x in range(28, 60)]
    api.brand = brand
    return api


class TestHyundaiLegacyNoLockBlock:  # trio gated to Hyundai, see module docstring
    @pytest.fixture
    def state(self):
        return load_fixture(STATE_FIXTURE)

    def test_kia_brand_stays_unknown(self, state):
        state["Green"]["ChargingInformation"].update(
            {"Charging": {"RemainTime": 0, "State": 0}}
        )
        vehicle = Vehicle(id="test-id")
        _type1_api_of_brand(1)._update_vehicle_properties_ccs2(vehicle, state)
        assert vehicle.ev_battery_is_plugged_in is None

    def test_no_brand_attribute_stays_unknown(self, state):
        # Impls that do not set self.brand must not hit the Hyundai branch.
        state["Green"]["ChargingInformation"].update(
            {"Charging": {"RemainTime": 0, "State": 0}}
        )
        vehicle = Vehicle(id="test-id")
        _type1_api()._update_vehicle_properties_ccs2(vehicle, state)
        assert vehicle.ev_battery_is_plugged_in is None

    def test_active_session_stays_unknown(self, state):
        # Charging.State 1: Fastening 0 is the Hyundai-Kia-Connect/kia_uvo#1495
        # shape even on Hyundai-branded impls; without a corroborating
        # capture, unknown.
        vehicle = Vehicle(id="test-id")
        state["Green"]["ChargingInformation"].update(
            {"Charging": {"RemainTime": 0, "State": 1}}
        )
        _type1_api_of_brand(2)._update_vehicle_properties_ccs2(vehicle, state)
        assert vehicle.ev_battery_is_plugged_in is None

    def test_absent_charging_state_reads_unplugged(self, state):
        # IONIQ 5 Green profile omits Charging.State
        # (Hyundai-Kia-Connect/kia_uvo#2143); Fastening 0 still tracks the
        # cable on Hyundai legacy CCS2.
        state["Green"]["ChargingInformation"]["Charging"].pop("State", None)
        vehicle = Vehicle(id="test-id")
        _type1_api_of_brand(2)._update_vehicle_properties_ccs2(vehicle, state)
        assert vehicle.ev_battery_is_plugged_in is False


@pytest.mark.parametrize(
    "api",
    [KiaUvoApiEU(1, 1, "en"), KiaCciApiEU(9, 1, "en")],
    ids=["legacy", "cci"],
)
class TestEuKiaWithoutChargingState:
    """Kia EU: Fastening 0 reads unplugged only without Charging.State."""

    def test_absent_charging_state_reads_unplugged(self, api, state, vehicle):
        api._update_vehicle_properties_ccs2(vehicle, state)
        assert vehicle.ev_battery_is_plugged_in is False

    def test_reported_charging_state_stays_unknown(self, api, state, vehicle):
        # EV6 plugged in with no session started (#1495).
        state["Green"]["ChargingInformation"]["Charging"]["State"] = 0
        api._update_vehicle_properties_ccs2(vehicle, state)
        assert vehicle.ev_battery_is_plugged_in is None

    def test_non_idle_lock_stays_unknown(self, api, state, vehicle):
        state["Green"]["ChargingConnector"] = {"LockState": 1}
        api._update_vehicle_properties_ccs2(vehicle, state)
        assert vehicle.ev_battery_is_plugged_in is None
