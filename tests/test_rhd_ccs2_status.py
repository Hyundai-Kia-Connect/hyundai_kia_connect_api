"""Map CCS2 Row1 Driver/Passenger status onto physical left/right sides.

The Kia Connect AU app (and the live EV9) reports front windows as
Cabin.Window.Row1.Driver / Passenger. Vehicle.front_left_* / front_right_*
are physical sides. On a right-hand-drive car the passenger sits on the
left, so a passenger-window vent must show as front_left (issue #1655,
confirmed on an AU EV9 on 7 Dec 2026). The same mapping applies to front
doors and front seat climate. Rear Row2 is already Left/Right.

Command payloads keep physical-side semantics: flwindow is still the
physical front-left window (psgSeatWindow on RHD).
"""

from __future__ import annotations

import copy

from hyundai_kia_connect_api.ApiImplType1 import ApiImplType1
from hyundai_kia_connect_api.const import SEAT_LOCATION, SEAT_STATUS
from hyundai_kia_connect_api.KiaUvoApiAU import KiaUvoApiAU
from hyundai_kia_connect_api.Vehicle import Vehicle
from tests.fixture_helpers import load_fixture
from tests.test_ccs2_vehicle_properties import CCS2_FIXTURE_FILES


def _api_type1() -> ApiImplType1:
    api = ApiImplType1.__new__(ApiImplType1)
    api.data_timezone = None
    api.temperature_range = [x * 0.5 for x in range(28, 60)]
    return api


def _api_au() -> KiaUvoApiAU:
    return KiaUvoApiAU(region=5, brand=2, language="en")


def _state(
    *,
    driver_window=(0, 0),
    passenger_window=(0, 0),
    driver_door_open=False,
    passenger_door_open=False,
    driver_door_lock=False,
    passenger_door_lock=False,
    driver_seat=0,
    passenger_seat=0,
    drv_seat_loc: str | None = None,
) -> dict:
    data = copy.deepcopy(load_fixture(CCS2_FIXTURE_FILES[0]))
    data["Cabin"]["Window"]["Row1"] = {
        "Driver": {"Open": driver_window[0], "OpenLevel": driver_window[1]},
        "Passenger": {"Open": passenger_window[0], "OpenLevel": passenger_window[1]},
    }
    data["Cabin"]["Door"]["Row1"] = {
        "Driver": {"Open": driver_door_open, "Lock": driver_door_lock},
        "Passenger": {"Open": passenger_door_open, "Lock": passenger_door_lock},
    }
    data["Cabin"]["Seat"]["Row1"] = {
        "Driver": {"Climate": {"State": driver_seat}},
        "Passenger": {"Climate": {"State": passenger_seat}},
    }
    if drv_seat_loc is not None:
        data["drvSeatLoc"] = drv_seat_loc
    return data


def test_au_passenger_vent_is_physical_front_left() -> None:
    """Live AU EV9 case: Passenger OpenLevel=1 must be front_left, not front_right."""
    vehicle = Vehicle(id="test-id")
    _api_au()._update_vehicle_properties_ccs2(
        vehicle, _state(passenger_window=(0, 1))
    )
    assert vehicle.front_left_window_is_open is True
    assert vehicle.front_right_window_is_open is False


def test_au_driver_open_is_physical_front_right() -> None:
    vehicle = Vehicle(id="test-id")
    _api_au()._update_vehicle_properties_ccs2(
        vehicle, _state(driver_window=(1, 0))
    )
    assert vehicle.front_left_window_is_open is False
    assert vehicle.front_right_window_is_open is True


def test_lhd_type1_keeps_driver_as_front_left() -> None:
    """EU Type1 CCS2 hardcodes km, so _get_drv_seat_loc is L (unchanged)."""
    vehicle = Vehicle(id="test-id")
    _api_type1()._update_vehicle_properties_ccs2(
        vehicle, _state(passenger_window=(0, 1), driver_window=(0, 0))
    )
    assert vehicle.front_left_window_is_open is False
    assert vehicle.front_right_window_is_open is True


def test_drvseatloc_in_state_overrides_odometer_for_type1() -> None:
    """If the car reports drvSeatLoc=R, swap even on the Type1/km path."""
    vehicle = Vehicle(id="test-id")
    _api_type1()._update_vehicle_properties_ccs2(
        vehicle, _state(passenger_window=(0, 1), drv_seat_loc="R")
    )
    assert vehicle.front_left_window_is_open is True
    assert vehicle.front_right_window_is_open is False


def test_au_front_doors_and_seats_follow_physical_sides() -> None:
    vehicle = Vehicle(id="test-id")
    _api_au()._update_vehicle_properties_ccs2(
        vehicle,
        _state(
            driver_door_open=True,
            passenger_door_open=False,
            driver_door_lock=True,
            passenger_door_lock=False,
            driver_seat=6,  # Low Heat
            passenger_seat=3,  # Low Cool
        ),
    )
    # Driver is physical right on RHD.
    assert vehicle.front_left_door_is_open is False
    assert vehicle.front_right_door_is_open is True
    # Lock polarity is unchanged: not bool(Lock). Driver.Lock=True -> right unlocked.
    assert vehicle.front_left_door_is_locked is True
    assert vehicle.front_right_door_is_locked is False
    assert vehicle.front_left_seat_status == SEAT_STATUS[3]
    assert vehicle.front_right_seat_status == SEAT_STATUS[6]


def test_row1_physical_seat_names_au() -> None:
    api = _api_au()
    vehicle = Vehicle(id="test-id")
    assert api._row1_physical_seat_names(vehicle) == ("Passenger", "Driver")
    assert api._row1_physical_seat_names(vehicle, {"drvSeatLoc": "L"}) == (
        "Driver",
        "Passenger",
    )


def test_row1_physical_seat_names_type1_lhd() -> None:
    api = _api_type1()
    vehicle = Vehicle(id="test-id")
    assert api._row1_physical_seat_names(vehicle) == ("Driver", "Passenger")
    assert api._resolve_drv_seat_loc(vehicle, {"Cabin": {"drvSeatLoc": "R"}}) == (
        SEAT_LOCATION.RIGHT
    )
