import datetime as dt

from hyundai_kia_connect_api.KiaUvoApiEU import KiaUvoApiEU
from hyundai_kia_connect_api.Vehicle import Vehicle


def _api() -> KiaUvoApiEU:
    api = KiaUvoApiEU.__new__(KiaUvoApiEU)
    api.temperature_range = [x * 0.5 for x in range(28, 60)]
    api.data_timezone = dt.UTC
    return api


def _state(unit: int) -> dict:
    fatc = {"airTemp": {"value": "0AH", "unit": unit}}
    detail = {"reservChargeInfoDetail": {"reservFatcSet": fatc}}
    return {
        "vehicleStatus": {
            "airTemp": {"value": "0AH", "unit": unit},
            "evStatus": {
                "reservChargeInfos": {
                    "reservChargeInfo": detail,
                    "reserveChargeInfo2": detail,
                }
            },
        }
    }


def test_unknown_temperature_unit_degrades():
    vehicle = Vehicle(id="test-id")

    _api()._update_vehicle_properties(vehicle, _state(9))

    assert vehicle.air_temperature is None
    assert vehicle.ev_first_departure_climate_temperature is None
    assert vehicle.ev_second_departure_climate_temperature is None


def test_known_temperature_unit_unchanged():
    vehicle = Vehicle(id="test-id")

    _api()._update_vehicle_properties(vehicle, _state(0))

    assert vehicle.air_temperature == 19.0
    assert vehicle.ev_first_departure_climate_temperature == 19.0
    assert vehicle.ev_second_departure_climate_temperature == 19.0
