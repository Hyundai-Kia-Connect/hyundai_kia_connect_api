"""Regression test: unmapped unit/seat codes must not crash the shared parsers.

The CCS1/CCS2 status parsers in ``ApiImplType1`` and the GSPA CCS2 parser in
``GspaApiEU`` indexed ``DISTANCE_UNITS`` / ``TEMPERATURE_UNITS`` /
``SEAT_STATUS`` directly, so one unmapped code in a stored-status response
raised ``KeyError`` and aborted the whole vehicle update (every entity
unavailable) instead of degrading the one field — the same class the legacy
EU parser already guards against (see #1606, #1622, #1633 and
``test_seat_status_unknown``). The lookups must degrade to ``None``; known
codes keep working.
"""

from hyundai_kia_connect_api.ApiImplType1 import ApiImplType1
from hyundai_kia_connect_api.GspaApiEU import GspaApiEU
from hyundai_kia_connect_api.Vehicle import Vehicle


def _type1_ccs2_api() -> ApiImplType1:
    api = ApiImplType1.__new__(ApiImplType1)
    api.data_timezone = None
    api.temperature_range = [x * 0.5 for x in range(28, 60)]
    return api


def _gspa_api() -> GspaApiEU:
    api = GspaApiEU.__new__(GspaApiEU)
    api.data_timezone = None
    return api


def _ccs2_state(**overrides: dict) -> dict:
    """Minimal CCS2 state; every branch's inputs stay well-formed."""
    state: dict = {
        "Cabin": {
            "HVAC": {
                "Row1": {
                    "Driver": {"Temperature": {"Value": 21.0, "Unit": 0}},
                },
                "OutsideTemperature": {"Value": 12.5, "Unit": 0},
            },
            "Seat": {
                "Row1": {
                    "Driver": {"Climate": {"State": 0}},
                    "Passenger": {"Climate": {"State": 1}},
                },
                "Row2": {
                    "Left": {"Climate": {"State": 6}},
                    "Right": {"Climate": {"State": 8}},
                },
            },
        },
        "Green": {
            "BatteryManagement": {
                "BatteryPackVoltage": 360,
                "Temperature": {
                    "Min": {"Raw": 20},
                    "Max": {"Raw": 30},
                    "CoolingWaterInlet": 25,
                },
            },
            "Electric": {"SmartGrid": {"RealTimePower": 7.5}},
        },
    }
    for key, value in overrides.items():
        node = state
        parts = key.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return state


def test_type1_ccs2_unknown_outside_temp_unit_degrades():
    vehicle = Vehicle(id="test-id")
    state = _ccs2_state()
    state["Cabin"]["HVAC"]["OutsideTemperature"]["Unit"] = 9

    _type1_ccs2_api()._update_vehicle_properties_ccs2(vehicle, state)

    assert vehicle.outside_temperature == 12.5
    assert vehicle._outside_temperature_unit is None
    # Known codes keep working.
    assert vehicle.air_temperature == 21.0


def test_type1_ccs2_known_outside_temp_unit_unchanged():
    vehicle = Vehicle(id="test-id")
    _type1_ccs2_api()._update_vehicle_properties_ccs2(vehicle, _ccs2_state())
    assert vehicle.outside_temperature == 12.5
    assert vehicle._outside_temperature_unit == "°C"
    assert vehicle.front_left_seat_status == "Off"


def test_gspa_unknown_seat_state_code_degrades():
    vehicle = Vehicle(id="test-id")
    state = _ccs2_state()
    state["Cabin"]["Seat"]["Row1"]["Driver"]["Climate"]["State"] = 42

    _gspa_api()._update_vehicle_properties_ccs2(vehicle, state)

    assert vehicle.front_left_seat_status is None
    # Known codes keep working.
    assert vehicle.front_right_seat_status == "On"
    assert vehicle.rear_left_seat_status == "Low Heat"


def test_gspa_unknown_outside_temp_unit_degrades():
    vehicle = Vehicle(id="test-id")
    state = _ccs2_state()
    state["Cabin"]["HVAC"]["OutsideTemperature"]["Unit"] = 9

    _gspa_api()._update_vehicle_properties_ccs2(vehicle, state)

    assert vehicle.outside_temperature == 12.5
    assert vehicle._outside_temperature_unit is None
    assert vehicle.air_temperature == 21.0


def test_gspa_non_numeric_battery_fields_degrade():
    vehicle = Vehicle(id="test-id", ev_battery_chiller_rpm=1200)
    state = _ccs2_state()
    state["Green"]["BatteryManagement"]["BatteryPackVoltage"] = "PWR"
    state["Green"]["BatteryManagement"]["ChillerRPM"] = "OFF"
    state["Green"]["BatteryManagement"]["Temperature"]["Min"]["Raw"] = "cold"
    state["Green"]["Electric"]["SmartGrid"]["RealTimePower"] = "PWR"

    _gspa_api()._update_vehicle_properties_ccs2(vehicle, state)

    assert vehicle.ev_battery_pack_voltage is None
    assert vehicle.ev_battery_chiller_rpm is None
    assert vehicle.ev_battery_temperature_min is None
    assert vehicle.ev_battery_temperature_max == 30
    assert vehicle.ev_charging_power is None


def test_gspa_known_numeric_battery_fields_unchanged():
    vehicle = Vehicle(id="test-id")
    _gspa_api()._update_vehicle_properties_ccs2(vehicle, _ccs2_state())

    assert vehicle.ev_battery_pack_voltage == 360
    assert vehicle.ev_battery_temperature_min == 20
    assert vehicle.ev_battery_water_temperature == 25
    assert vehicle.ev_charging_power == 7.5


def test_type1_ccs1_unknown_airtemp_unit_degrades():
    api = ApiImplType1.__new__(ApiImplType1)
    api.data_timezone = None
    api.temperature_range = [x * 0.5 for x in range(28, 60)]
    vehicle = Vehicle(id="test-id")
    state = {
        "status": {
            "airTemp": {"value": "0AH", "unit": 9},
            "odometer": {"value": 15234, "unit": 9},
        }
    }

    api._update_vehicle_properties(vehicle, state)

    assert vehicle.air_temperature is None
    assert vehicle.odometer == 15234
    assert vehicle.odometer_unit is None


def test_type1_ccs1_known_units_unchanged():
    api = ApiImplType1.__new__(ApiImplType1)
    api.data_timezone = None
    api.temperature_range = [x * 0.5 for x in range(28, 60)]
    vehicle = Vehicle(id="test-id")
    state = {
        "status": {
            "airTemp": {"value": "0AH", "unit": 0},
            "odometer": {"value": 15234, "unit": 1},
        }
    }

    api._update_vehicle_properties(vehicle, state)

    assert vehicle.air_temperature == 19.0
    assert vehicle.odometer_unit == "km"
