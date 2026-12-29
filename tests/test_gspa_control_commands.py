"""HyundaiCciApiEU GSPA control commands — path/body/auth per endpoint."""

import datetime as dt
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from hyundai_kia_connect_api.ApiImpl import (
    ClimateRequestOptions,
    ScheduleChargingClimateRequestOptions,
    WindowRequestOptions,
)
from hyundai_kia_connect_api.const import (
    CHARGE_PORT_ACTION,
    ORDER_STATUS,
    SEAT_LOCATION,
    VALET_MODE_ACTION,
    VEHICLE_LOCK_ACTION,
    WINDOW_STATE,
)
from hyundai_kia_connect_api.exceptions import (
    APIError,
    AuthenticationError,
    UnsupportedControlError,
)
from hyundai_kia_connect_api.GspaApiEU import GspaApiEU
from hyundai_kia_connect_api.HyundaiCciApiEU import HyundaiCciApiEU
from hyundai_kia_connect_api.KiaCciApiEU import KiaCciApiEU
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle

ENVELOPE = {"rc": "0000", "rs": {"SID": "sid-1"}, "msg": "success"}


def _make_api() -> HyundaiCciApiEU:
    return HyundaiCciApiEU(9, 2, "en")


def _make_token() -> Token:
    return Token(
        username="user@test.com",
        password="MyPassword123!",
        pin="1234",
        access_token="Bearer ccs-token",
        refresh_token="REFRESHTOKEN1234567890123456789012345678901234567890",
        device_id="12345678-1234-1234-1234-123456789abc",
        valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
        user_id="test-uid-123",
    )


def _make_vehicle(ccs2: int = 1) -> Vehicle:
    vehicle = Vehicle(id="test-id")
    vehicle.id = "test123"
    vehicle.ccu_ccs2_protocol_support = ccs2
    vehicle.supports.window_control = True
    return vehicle


def _run_command_on(api, meth, *args, **kwargs):
    """Same as _run_command but for a caller-provided api instance."""
    token, vehicle = _make_token(), _make_vehicle()
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(KiaCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(status_code=200, json=lambda: ENVELOPE)
        action_id = meth(token, vehicle, *args, **kwargs)
    return action_id, post.call_args


def _run_command(meth, *args, **kwargs):
    """Run a public control method with mocked transport+PIN; return the POST call."""
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(status_code=200, json=lambda: ENVELOPE)
        action_id = meth(api, token, vehicle, *args, **kwargs)
    return action_id, post.call_args


def test_lock_action_unlock():
    action_id, call = _run_command(
        HyundaiCciApiEU.lock_action, VEHICLE_LOCK_ACTION.UNLOCK
    )
    assert action_id == "gspa:sid-1"
    assert call.args[0].endswith("/gspa/v1/remote/vehicles/test123/door-unlock")
    assert call.kwargs["json"] == {"command": "set"}
    assert call.kwargs["headers"]["AuthorizationCCSP"] == "Bearer ctrl-token-abc"


def test_lock_action_lock():
    _, call = _run_command(HyundaiCciApiEU.lock_action, VEHICLE_LOCK_ACTION.LOCK)
    assert call.args[0].endswith("/gspa/v1/remote/vehicles/test123/door-lock")
    assert call.kwargs["json"] == {"command": "set"}


def test_door_power_off():
    _, call = _run_command(HyundaiCciApiEU.door_power_off)
    assert call.args[0].endswith("/gspa/v1/remote/vehicles/test123/door-power-off")
    # Body is "set" (app protocol, confirmed on both OneApp builds); the
    # action is in the endpoint. "CLOSE" was rejected as case-sensitive
    # on a live PV5.
    assert call.kwargs["json"] == {"command": "set"}


def test_start_stop_charge():
    _, start = _run_command(HyundaiCciApiEU.start_charge)
    _, stop = _run_command(HyundaiCciApiEU.stop_charge)
    assert start.args[0].endswith("/gspa/v1/remote/vehicles/test123/charge")
    assert start.kwargs["json"] == {"command": "start"}
    assert stop.kwargs["json"] == {"command": "stop"}


def test_charge_port_action():
    _, call = _run_command(HyundaiCciApiEU.charge_port_action, CHARGE_PORT_ACTION.OPEN)
    assert call.args[0].endswith("/gspa/v1/remote/vehicles/test123/portdoor")
    assert call.kwargs["json"] == {"command": "open"}


def test_open_frunk():
    _, call = _run_command(HyundaiCciApiEU.open_frunk)
    assert call.args[0].endswith("/gspa/v1/remote/vehicles/test123/frunk")
    assert call.kwargs["json"] == {"command": "open"}


def test_hazard_and_hornlight_and_lamp():
    _, light = _run_command(HyundaiCciApiEU.start_hazard_lights)
    _, horn = _run_command(HyundaiCciApiEU.start_hazard_lights_and_horn)
    _, lamp = _run_command(HyundaiCciApiEU.turn_off_lamp)
    assert light.args[0].endswith("/light") and light.kwargs["json"] == {
        "command": "on"
    }
    assert horn.args[0].endswith("/horn-light") and horn.kwargs["json"] == {
        "command": "on"
    }
    assert lamp.args[0].endswith("/lamp") and lamp.kwargs["json"] == {
        "command": "all-off"
    }


def test_battery_conditioning():
    _, start = _run_command(HyundaiCciApiEU.start_battery_conditioning)
    _, stop = _run_command(HyundaiCciApiEU.stop_battery_conditioning)
    assert start.args[0].endswith("/battery-conditioning")
    assert start.kwargs["json"] == {"command": "start"}
    assert stop.kwargs["json"] == {"command": "stop"}


def test_stop_rear_seat_alarm_uses_safety_prefix():
    _, call = _run_command(HyundaiCciApiEU.stop_rear_seat_alarm)
    assert "/gspa/v1/safety/vehicles/test123/rearseat-alarm" in call.args[0]
    assert call.kwargs["json"] == {"command": "stop"}


def test_valet_mode_action_uses_valet_prefix():
    _, activate = _run_command(
        HyundaiCciApiEU.valet_mode_action, VALET_MODE_ACTION.ACTIVATE
    )
    assert "/gspa/v1/valet/vehicles/test123/control" in activate.args[0]
    assert activate.kwargs["json"] == {"command": "activate"}
    _, deactivate = _run_command(
        HyundaiCciApiEU.valet_mode_action, VALET_MODE_ACTION.DEACTIVATE
    )
    assert deactivate.kwargs["json"] == {"command": "deactivate"}


def test_check_action_status_dispatch():
    api = _make_api()
    with patch("hyundai_kia_connect_api.GspaApiEU.requests.get") as get:
        get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "metaInfo": {"retCode": "S"},
                "data": {"pollingState": "SUCCESS"},
            },
        )
        status = api.check_action_status(_make_token(), _make_vehicle(), "gspa:sid-1")
    assert status is ORDER_STATUS.SUCCESS


def test_check_action_status_rejects_foreign_prefixes():
    api = _make_api()
    for bad in ("ccapi:xyz", "ccsp:xyz", "unprefixed-id"):
        with pytest.raises(UnsupportedControlError):
            api.check_action_status(_make_token(), _make_vehicle(), bad)


def test_control_command_pre_ccs2_raises_unsupported():
    api = _make_api()
    with pytest.raises(UnsupportedControlError):
        api._gspa_control_command(
            _make_token(), _make_vehicle(ccs2=0), "door", {"command": "close"}
        )


def test_kia_remote_control_gated_not_implemented():
    """Kia EU CCI ships remote control through the verified-endpoint
    gate: the 2026-10 vehicle run (EV6, EV3, eNiro 2021, Inster 2026)
    accepted the hazard, horn, charge and both granular door shapes,
    so they join the earlier proven set. Everything else raises
    NotImplementedError before any request."""
    from hyundai_kia_connect_api.KiaCciApiEU import KiaCciApiEU

    api = KiaCciApiEU(9, 2, "en")
    post = patch("hyundai_kia_connect_api.GspaApiEU.requests.post")
    with post as p:
        with pytest.raises(NotImplementedError):
            api.check_action_status(_make_token(), _make_vehicle(), "gspa:noop")
        p.assert_not_called()
    assert HyundaiCciApiEU.GSPA_REMOTE_CONTROL_VERIFIED is True
    assert KiaCciApiEU.GSPA_REMOTE_CONTROL_VERIFIED is False
    # Evidence-mapped: the endpoints accepted during the 2026-10 vehicle
    # run, including the Kia-window acceptance (EV6).
    assert KiaCciApiEU.GSPA_VERIFIED_ENDPOINTS == frozenset(
        {
            "door",
            "door-lock",
            "door-unlock",
            "temperature",
            "lamp",
            "light",
            "hornlight",
            "charge",
            "windowcurtain",
            "charge-target",
            "charging-current",
            "discharge-limit",
            "charge-alarm",
            "reservation-charge",
            "reservation-hvac",
        }
    )


def test_kia_discharge_limit_sends_the_live_proven_body():
    """Kia GSPA discharge-limit: {"dischargingLimit": n, "command": "set"}
    — live-proven on a PV5 (2026-10-22): 202 with the stored
    VehicleToLoad.DischargeLimitation.SoC following (20 -> 30)."""
    api = KiaCciApiEU(9, 1, "en")
    _action_id, call = _run_command_on(api, api.set_vehicle_to_load_discharge_limit, 30)
    assert call.args[0].endswith("/discharge-limit")
    assert call.kwargs["json"] == {"dischargingLimit": 30, "command": "set"}


def test_kia_charge_alarm_sends_both_all_flag_bodies():
    """Kia GSPA charge-alarm: all-on / all-off flag bodies — live-proven
    on a PV5 (2026-10-22): 202 (the one 202 that answers with a SID),
    stored Setting.CompleteAlarm flags following both directions.
    Per-combination bodies are exposed by set_charge_alarm."""
    api = KiaCciApiEU(9, 1, "en")
    _action_id, call = _run_command_on(api, api.set_charge_alarm, True, True, True)
    assert call.args[0].endswith("/charge-alarm")
    assert call.kwargs["json"] == {
        "alarmOff": 0,
        "alarmBefore10": 1,
        "alarmBefore20": 1,
        "alarmBefore30": 1,
        "command": "set",
    }
    _action_id, call = _run_command_on(api, api.set_charge_alarm, False, False, False)
    assert call.kwargs["json"] == {
        "alarmOff": 1,
        "alarmBefore10": 0,
        "alarmBefore20": 0,
        "alarmBefore30": 0,
        "command": "set",
    }


def test_kia_charge_alarm_defaults_turn_the_alarm_off():
    """Call with no flags -> the same wire body as the live-proven
    all-off run (2026-10-22): alarmOff 1 + 0/0/0."""
    api = KiaCciApiEU(9, 1, "en")
    _action_id, call = _run_command_on(api, api.set_charge_alarm)
    assert call.kwargs["json"] == {
        "alarmOff": 1,
        "alarmBefore10": 0,
        "alarmBefore20": 0,
        "alarmBefore30": 0,
        "command": "set",
    }


def test_kia_charge_alarm_sends_the_single_flag_body():
    """Kia GSPA charge-alarm single combination — live-proven on a PV5
    (2026-10-21): {"alarmOff": 0, "alarmBefore10": 1, ...} answered 202
    and stored 1/0/0/0; the app exposes combinations, not a preset."""
    api = KiaCciApiEU(9, 1, "en")
    _action_id, call = _run_command_on(api, api.set_charge_alarm, True, False, False)
    assert call.kwargs["json"] == {
        "alarmOff": 0,
        "alarmBefore10": 1,
        "alarmBefore20": 0,
        "alarmBefore30": 0,
        "command": "set",
    }


def test_kia_reservation_charge_uses_the_flat_offpeak_body():
    """Kia GSPA reservation-charge: reservFlag + offpeakPowerFlag plus
    the reservStartTime / reservEndTime {time, timeSection} objects — live-proven on a
    PV5 (2026-10-22): 202 with Reservation.OffPeakTime following. The
    12-hour clock encoding matches the capture verbatim: 12:00-13:00 =
    "1200"/1 and "0100"/1 (timeSection 1 marks the afternoon half)."""
    options = ScheduleChargingClimateRequestOptions()
    options.charging_enabled = False
    options.off_peak_charge_only_enabled = True
    options.off_peak_start_time = dt.time(12, 0)
    options.off_peak_end_time = dt.time(13, 0)
    api = KiaCciApiEU(9, 1, "en")
    _action_id, call = _run_command_on(api, api.schedule_reservation_charge, options)
    assert call.args[0].endswith("/reservation-charge")
    body = call.kwargs["json"]
    assert body == {
        "reservFlag": 0,
        "offpeakPowerFlag": 1,
        "reservStartTime": {"time": "1200", "timeSection": 1},
        "reservEndTime": {"time": "0100", "timeSection": 1},
        "command": "set",
    }


def test_kia_reservation_hvac_uses_the_library_body():
    """Kia GSPA reservation-hvac — live-proven on a PV5 (2026-10-31):
    202-000, 22/22 Reservation.Departure fields following."""
    options = ScheduleChargingClimateRequestOptions()
    options.temperature = 22.5
    options.temperature_unit = 0
    options.first_departure = ScheduleChargingClimateRequestOptions.DepartureOptions()
    options.first_departure.enabled = True
    options.first_departure.days = [1, 3, 5]
    options.first_departure.time = dt.time(7, 40)
    options.second_departure = ScheduleChargingClimateRequestOptions.DepartureOptions()
    options.second_departure.enabled = True
    options.second_departure.days = [6]
    options.second_departure.time = dt.time(17, 30)
    api = KiaCciApiEU(9, 1, "en")
    _action_id, call = _run_command_on(api, api.schedule_reservation_hvac, options)
    assert call.args[0].endswith("/reservation-hvac")
    body = call.kwargs["json"]
    assert body == {
        "reservedHVACInfo1": {
            "reservHVACflag": 1,
            "reservInfo": {
                "day": [1, 3, 5],
                "time": {"time": "0740", "timeSection": 0},
            },
            "reservHVACSet": {
                "airCtrl": 0,
                "defrost": False,
                "airTemp": {"value": "22.5", "hvacTempType": 1, "unit": 0},
                "heating1": 0,
                "airPurifierControl": 0,
            },
        },
        "reservedHVACInfo2": {
            "reservHVACflag": 1,
            "reservInfo": {
                "day": [6],
                "time": {"time": "0530", "timeSection": 1},
            },
            "reservHVACSet": {
                "airCtrl": 0,
                "defrost": False,
                "airTemp": {"value": "22.5", "hvacTempType": 1, "unit": 0},
                "heating1": 0,
                "airPurifierControl": 0,
            },
        },
        "command": "set",
    }


def test_kia_verified_commands_reach_the_wire():
    """Enabled Kia commands route through the shared implementations
    (hazard light, horn, charge, granular doors) instead of raising."""
    from hyundai_kia_connect_api.KiaCciApiEU import KiaCciApiEU

    api = KiaCciApiEU(9, 2, "en")
    token, vehicle = _make_token(), _make_vehicle()
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(KiaCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(status_code=200, json=lambda: ENVELOPE)
        api.start_hazard_lights(token, vehicle)
        api.start_hazard_lights_and_horn(token, vehicle)
        api.start_charge(token, vehicle)
        api.stop_charge(token, vehicle)
        api.lock_action(token, vehicle, VEHICLE_LOCK_ACTION.LOCK)
        api.lock_action(token, vehicle, VEHICLE_LOCK_ACTION.UNLOCK)
    urls = [c.args[0] for c in post.call_args_list]
    bodies = [c.kwargs["json"] for c in post.call_args_list]
    assert urls[0].endswith("/light") and bodies[0] == {"command": "on"}
    assert urls[1].endswith("/horn-light") and bodies[1] == {"command": "on"}
    assert urls[2].endswith("/charge") and bodies[2] == {"command": "start"}
    assert urls[3].endswith("/charge") and bodies[3] == {"command": "stop"}
    assert urls[4].endswith("/door-lock") and bodies[4] == {"command": "set"}
    assert urls[5].endswith("/door-unlock") and bodies[5] == {"command": "set"}


def test_start_climate_full_options():
    options = ClimateRequestOptions(
        set_temp=21.5,
        defrost=True,
        heating=1,
        temp_unit=0,
        hvac_temp_type=1,
        driver_seat_location=SEAT_LOCATION.LEFT,
        duration=10,
        steering_wheel=True,
        side_rear_mirror_heating=True,
        front_left_seat=1,
        front_right_seat=0,
        rear_left_seat=2,
    )
    _, call = _run_command(HyundaiCciApiEU.start_climate, options)
    assert call.args[0].endswith("/gspa/v1/remote/vehicles/test123/temperature")
    body = call.kwargs["json"]
    assert body["command"] == "start"
    assert body["hvacTemp"] == "21.5"
    assert body["windshieldFrontDefogState"] is True
    assert "heating1" not in body
    assert body["tempUnit"] == "C"
    assert body["hvacTempType"] == 1
    assert body["drvSeatLoc"] == "L"
    assert body["ignitionDuration"] == 10
    assert body["strgWhlHeating"] is True
    # The explicit side_rear_mirror_heating option wins over the heating
    # mapping (see test_start_climate_heating_maps_to_side_rear_mirror).
    assert body["sideRearMirrorHeating"] is True
    assert body["seatClimateInfo"] == {
        "drvSeatClimateState": 1,
        "psgSeatClimateState": 0,
        "rlSeatClimateState": 2,
    }
    assert call.kwargs["headers"]["AuthorizationCCSP"] == "Bearer ctrl-token-abc"


@pytest.mark.parametrize("command", ["start_climate", "start_engine"])
@pytest.mark.parametrize(
    ("vehicle_side", "option_side", "driver", "passenger"),
    [
        (None, None, 1, 2),
        (SEAT_LOCATION.LEFT, None, 1, 2),
        (SEAT_LOCATION.RIGHT, None, 2, 1),
        (SEAT_LOCATION.LEFT, SEAT_LOCATION.RIGHT, 2, 1),
        (SEAT_LOCATION.RIGHT, SEAT_LOCATION.LEFT, 1, 2),
    ],
)
def test_front_seats_follow_driver_side(
    command: str,
    vehicle_side: SEAT_LOCATION | None,
    option_side: SEAT_LOCATION | None,
    driver: int,
    passenger: int,
) -> None:
    """front_left_seat is a physical side; on RHD it is the passenger seat."""
    api = _make_api()
    vehicle = _make_vehicle()
    vehicle.driver_seat_location = vehicle_side
    options = ClimateRequestOptions(
        front_left_seat=1,
        front_right_seat=2,
        rear_left_seat=3,
        rear_right_seat=4,
        driver_seat_location=option_side,
    )
    with patch.object(api, "_gspa_control_command") as send:
        getattr(api, command)(_make_token(), vehicle, options)
    assert send.call_args.args[3]["seatClimateInfo"] == {
        "drvSeatClimateState": driver,
        "psgSeatClimateState": passenger,
        "rlSeatClimateState": 3,
        "rrSeatClimateState": 4,
    }


def test_start_climate_minimal():
    _, call = _run_command(HyundaiCciApiEU.start_climate, ClimateRequestOptions())
    body = call.kwargs["json"]
    assert body == {"command": "start"}


def test_start_climate_temp_defaults_without_unit():
    """Without tempUnit/hvacTempType the backend ignores hvacTemp and
    applies the car's stored set point (live-proven on a PV5, 2026-09-19):
    the library defaults to Celsius / hvacTempType 1 when a set point is
    given."""
    _, call = _run_command(
        HyundaiCciApiEU.start_climate, ClimateRequestOptions(set_temp=21.0)
    )
    body = call.kwargs["json"]
    assert body["hvacTemp"] == "21.0"
    assert body["tempUnit"] == "C"
    assert body["hvacTempType"] == 1


def test_stop_climate():
    _, call = _run_command(HyundaiCciApiEU.stop_climate)
    assert call.args[0].endswith("/temperature")
    assert call.kwargs["json"] == {"command": "stop"}


def test_start_climate_heating_maps_to_side_rear_mirror():
    """The user-facing heating option maps to sideRearMirrorHeating — the
    single GSPA flag that covers the rear window and the mirrors (live
    flip verified on a PV5: flag 1 flips Body.Windshield.Rear.Defog.State
    0→1 at the car). heating1 is acked by the backend but ignored there."""
    for heating, flag in ((1, 1), (2, 1), (4, 1), (0, 0), (3, 0)):
        options = ClimateRequestOptions(heating=heating)
        _, call = _run_command(HyundaiCciApiEU.start_climate, options)
        body = call.kwargs["json"]
        assert "heating1" not in body
        assert body["sideRearMirrorHeating"] == flag


def test_start_engine_heating_maps_to_side_rear_mirror():
    options = ClimateRequestOptions(heating=2)
    _, call = _run_command(HyundaiCciApiEU.start_engine, options)
    assert call.args[0].endswith("/engine")
    body = call.kwargs["json"]
    assert "heating1" not in body
    assert body["sideRearMirrorHeating"] == 1


def test_start_engine_maps_climate_field():
    options = ClimateRequestOptions(set_temp=22.0, climate=True)
    _, call = _run_command(HyundaiCciApiEU.start_engine, options)
    body = call.kwargs["json"]
    assert call.args[0].endswith("/engine")
    assert body["command"] == "start"
    assert body["hvacTemp"] == "22.0"
    assert body["hvacCtrl"] == 1
    # Defaults applied when a set point is given without a unit — same
    # backend behavior as the temperature endpoint (live-proven on a PV5).
    assert body["tempUnit"] == "C"
    assert body["hvacTempType"] == 1


def test_stop_engine():
    _, call = _run_command(HyundaiCciApiEU.stop_engine)
    assert call.kwargs["json"] == {"command": "stop"}


def test_pet_care_start_stop():
    _, start = _run_command(HyundaiCciApiEU.start_pet_care)
    assert start.kwargs["json"] == {"hvacTemp": "21", "tempUnit": "F"}
    _, stop = _run_command(HyundaiCciApiEU.stop_pet_care)
    assert stop.kwargs["json"] == {"hvacTemp": "21", "tempUnit": "C"}


def test_pet_care_start_with_temp():
    _, call = _run_command(
        HyundaiCciApiEU.start_pet_care, ClimateRequestOptions(set_temp=23.0)
    )
    assert call.kwargs["json"] == {"hvacTemp": "23.0", "tempUnit": "F"}


def test_windows_all_close_scope_command():
    options = WindowRequestOptions(
        front_left=WINDOW_STATE.CLOSED,
        front_right=WINDOW_STATE.CLOSED,
        back_left=WINDOW_STATE.CLOSED,
        back_right=WINDOW_STATE.CLOSED,
    )
    _, call = _run_command(HyundaiCciApiEU.set_windows_state, options)
    assert call.args[0].endswith("/gspa/v1/remote/vehicles/test123/window-curtain")
    body: dict[str, Any] = call.kwargs["json"]
    assert body["command"] == "window-close"
    assert body["rlSeatWindow"] == WINDOW_STATE.CLOSED.value
    assert body["drvSeatLoc"] == "L"  # derived from odometer unit in fixture


def test_windows_front_open_scope():
    options = WindowRequestOptions(
        front_left=WINDOW_STATE.OPEN,
        front_right=WINDOW_STATE.OPEN,
    )
    _, call = _run_command(HyundaiCciApiEU.set_windows_state, options)
    body: dict[str, Any] = call.kwargs["json"]
    assert body["command"] == "front-open"
    # Front-scope commands send the rear pairs as explicit nulls — 0 is
    # WINDOW_STATE.CLOSED on this endpoint and would close the rear windows.
    assert body["drvSeatWindow"] == WINDOW_STATE.OPEN.value
    assert body["psgSeatWindow"] == WINDOW_STATE.OPEN.value
    assert body["rlSeatWindow"] is None
    assert body["rrSeatWindow"] is None


def test_windows_raise_when_vehicle_lacks_window_control():
    options = WindowRequestOptions(front_left=WINDOW_STATE.OPEN)
    vehicle = _make_vehicle()
    vehicle.supports.window_control = False
    with pytest.raises(APIError, match="Window control not supported"):
        _make_api().set_windows_state(_make_token(), vehicle, options)


def test_windows_mixed_state_raises():
    options = WindowRequestOptions(
        front_left=WINDOW_STATE.OPEN,
        front_right=WINDOW_STATE.CLOSED,
    )
    api = _make_api()
    with pytest.raises(UnsupportedControlError):
        api.set_windows_state(_make_token(), _make_vehicle(), options)


def test_window_curtain_per_seat():
    options = WindowRequestOptions(
        rear_left_curtain=WINDOW_STATE.OPEN,
        rear_right_curtain=WINDOW_STATE.CLOSED,
        driver_seat_location=SEAT_LOCATION.LEFT,
    )
    _, call = _run_command(HyundaiCciApiEU.set_window_curtain, options)
    body: dict[str, Any] = call.kwargs["json"]
    assert call.args[0].endswith("/window-curtain")
    assert body["command"] == "open"
    assert body["rlSeatWindowCurtain"] == WINDOW_STATE.OPEN.value
    assert body["rrSeatWindowCurtain"] == WINDOW_STATE.CLOSED.value
    assert body["drvSeatLoc"] == "L"


def test_window_curtain_universal_fields_rhd():
    """The universal position-based vocabulary maps onto the seat-based
    body keys via drvSeatLoc: on RHD front_left is the passenger seat."""
    options = WindowRequestOptions(
        front_left=WINDOW_STATE.CLOSED,
        front_right=WINDOW_STATE.OPEN,
        back_right=WINDOW_STATE.OPEN,
        driver_seat_location=SEAT_LOCATION.RIGHT,
    )
    _, call = _run_command(HyundaiCciApiEU.set_window_curtain, options)
    body = call.kwargs["json"]
    assert body["psgSeatWindow"] == WINDOW_STATE.CLOSED.value  # front-left window
    assert body["drvSeatWindow"] == WINDOW_STATE.OPEN.value  # front-right window
    assert body["rrSeatWindow"] == WINDOW_STATE.OPEN.value
    assert body["drvSeatLoc"] == "R"


def test_set_charge_limits_bearer_auth():
    _, call = _run_command(HyundaiCciApiEU.set_charge_limits, 80, 60)
    body = call.kwargs["json"]
    assert call.args[0].endswith("/charge-target")
    assert body["targetSOClist"] == [
        {"plugType": 0, "targetSOClevel": 60},
        {"plugType": 1, "targetSOClevel": 80},
    ]
    assert body["command"] == "set"
    # bearer endpoint: no AuthorizationCCSP, standard ccs token auth
    assert "AuthorizationCCSP" not in call.kwargs["headers"]
    assert call.kwargs["headers"]["Authorization"] == "Bearer ccs-token"


def test_set_charging_current():
    _, call = _run_command(HyundaiCciApiEU.set_charging_current, 2)
    assert call.args[0].endswith("/charging-current")
    assert call.kwargs["json"] == {"chargingCurrent": 2, "command": "set"}
    assert "AuthorizationCCSP" not in call.kwargs["headers"]
    assert call.kwargs["headers"]["Authorization"] == "Bearer ccs-token"


def test_set_v2l_discharge_limit():
    _, call = _run_command(HyundaiCciApiEU.set_vehicle_to_load_discharge_limit, 50)
    assert call.args[0].endswith("/discharge-limit")
    assert call.kwargs["json"] == {"dischargingLimit": 50, "command": "set"}
    assert "AuthorizationCCSP" not in call.kwargs["headers"]
    assert call.kwargs["headers"]["Authorization"] == "Bearer ccs-token"


def test_set_charge_alarm_enabled_and_disabled():
    _, on = _run_command(HyundaiCciApiEU.set_charge_alarm, True, True, True)
    assert on.kwargs["json"] == {
        "alarmOff": 0,
        "alarmBefore10": 1,
        "alarmBefore20": 1,
        "alarmBefore30": 1,
        "command": "set",
    }
    assert "AuthorizationCCSP" not in on.kwargs["headers"]
    assert on.kwargs["headers"]["Authorization"] == "Bearer ccs-token"
    _, off = _run_command(HyundaiCciApiEU.set_charge_alarm, False, False, False)
    assert off.kwargs["json"]["alarmOff"] == 1
    assert off.kwargs["json"]["alarmBefore10"] == 0
    assert "AuthorizationCCSP" not in off.kwargs["headers"]
    assert off.kwargs["headers"]["Authorization"] == "Bearer ccs-token"


def test_schedule_reservation_charge_body():
    options = ScheduleChargingClimateRequestOptions()
    options.charging_enabled = True
    options.off_peak_charge_only_enabled = False
    options.off_peak_start_time = dt.time(1, 30)
    options.off_peak_end_time = dt.time(6, 0)
    _, call = _run_command(HyundaiCciApiEU.schedule_reservation_charge, options)
    assert call.args[0].endswith("/reservation-charge")
    body = call.kwargs["json"]
    assert body["reservFlag"] == 1
    assert body["offpeakPowerFlag"] == 2
    assert body["reservStartTime"] == {"time": "0130", "timeSection": 0}
    assert body["reservEndTime"] == {"time": "0600", "timeSection": 0}
    assert body["command"] == "set"
    assert "AuthorizationCCSP" not in call.kwargs["headers"]
    assert call.kwargs["headers"]["Authorization"] == "Bearer ccs-token"


def test_schedule_reservation_charge_off_peak_only_flag():
    options = ScheduleChargingClimateRequestOptions()
    options.charging_enabled = True
    options.off_peak_charge_only_enabled = True
    _, call = _run_command(HyundaiCciApiEU.schedule_reservation_charge, options)
    assert call.kwargs["json"]["offpeakPowerFlag"] == 1


def test_schedule_reservation_hvac_body_shape():
    """reservInfo = the app DTO (day list + time object only), per the
    PV5 live round (2026-10-22): the previous nested reservInfo failed
    with 500-000 twice; the app form returned 202 and applied across
    four runs. The 12-hour clock and afternoon timeSection match the
    reservation-charge capture (19:05 -> "0705" / timeSection 1)."""
    options = ScheduleChargingClimateRequestOptions()
    options.first_departure = ScheduleChargingClimateRequestOptions.DepartureOptions()
    options.first_departure.enabled = True
    options.first_departure.days = [1]
    options.first_departure.time = dt.time(7, 5)
    options.second_departure = ScheduleChargingClimateRequestOptions.DepartureOptions()
    options.second_departure.enabled = True
    options.second_departure.days = [4]
    options.second_departure.time = dt.time(19, 5)
    _, call = _run_command(HyundaiCciApiEU.schedule_reservation_hvac, options)
    assert call.args[0].endswith("/reservation-hvac")
    body = call.kwargs["json"]
    assert body["command"] == "set"
    assert body["reservedHVACInfo1"]["reservHVACflag"] == 1
    assert body["reservedHVACInfo1"]["reservInfo"] == {
        "day": [1],
        "time": {"time": "0705", "timeSection": 0},
    }
    assert body["reservedHVACInfo2"]["reservHVACflag"] == 1
    assert body["reservedHVACInfo2"]["reservInfo"] == {
        "day": [4],
        "time": {"time": "0705", "timeSection": 1},
    }
    # the climate options travel in reservHVACSet, not reservInfo
    for info in (
        body["reservedHVACInfo1"]["reservInfo"],
        body["reservedHVACInfo2"]["reservInfo"],
    ):
        assert "scheduleEnable" not in info
        assert "hvacTemp" not in info
        assert "drvSeatLoc" not in info
    assert "AuthorizationCCSP" not in call.kwargs["headers"]
    assert call.kwargs["headers"]["Authorization"] == "Bearer ccs-token"


def test_schedule_reservation_hvac_days_default_to_sunday():
    """day defaults to [0] = Sunday (PV5 live round: day 0 maps to
    Schedule1.Sun)."""
    options = ScheduleChargingClimateRequestOptions()
    options.first_departure = ScheduleChargingClimateRequestOptions.DepartureOptions()
    options.first_departure.enabled = True
    options.second_departure = ScheduleChargingClimateRequestOptions.DepartureOptions()
    _, call = _run_command(HyundaiCciApiEU.schedule_reservation_hvac, options)
    info1 = call.kwargs["json"]["reservedHVACInfo1"]["reservInfo"]
    info2 = call.kwargs["json"]["reservedHVACInfo2"]["reservInfo"]
    assert info1["day"] == [0] and info2["day"] == [0]
    # departure times default to dt.time() = 00:00 -> morning section
    assert info1["time"] == {"time": "1200", "timeSection": 0}


def test_schedule_reservation_engine_body_shape_unchanged():
    """reservation-engine keeps the nested reservInfo for now: no live
    capture of that endpoint exists (no ICE car in the #1909/#1145
    loop), so the app-form change stays scoped to reservation-hvac."""
    options = ScheduleChargingClimateRequestOptions()
    options.first_departure = ScheduleChargingClimateRequestOptions.DepartureOptions()
    options.first_departure.enabled = True
    options.first_departure.days = [1]
    options.first_departure.time = dt.time(7, 5)
    _, call = _run_command(HyundaiCciApiEU.schedule_reservation_engine, options)
    assert call.args[0].endswith("/reservation-engine")
    body = call.kwargs["json"]
    assert body["reservInfo"]["scheduleEnable"] is True
    assert body["reservInfo"]["day"] == [1]
    assert body["reservInfo2"]["scheduleEnable"] is False
    assert "AuthorizationCCSP" not in call.kwargs["headers"]
    assert call.kwargs["headers"]["Authorization"] == "Bearer ccs-token"


def test_schedule_charging_and_climate_body_shape():
    options = ScheduleChargingClimateRequestOptions()
    options.charging_enabled = True
    options.climate_enabled = False
    options.temperature = 21.5
    options.temperature_unit = 0
    options.defrost = False
    options.first_departure = ScheduleChargingClimateRequestOptions.DepartureOptions()
    options.first_departure.enabled = True
    options.first_departure.days = [1]
    options.first_departure.time = dt.time(7, 5)
    options.second_departure = ScheduleChargingClimateRequestOptions.DepartureOptions()
    options.off_peak_start_time = dt.time(1, 0)
    options.off_peak_end_time = dt.time(5, 0)
    options.off_peak_charge_only_enabled = False
    _, call = _run_command(HyundaiCciApiEU.schedule_charging_and_climate, options)
    assert call.args[0].endswith("/reservation-charge-hvac")
    body = call.kwargs["json"]
    assert body["reservFlag"] == 1
    assert body["command"] == "set"
    info1 = body["reservChargeInfo"]["reservChargeInfo1"]
    assert info1["reservChargeSet"] is True
    assert info1["reservInfo"]["day"] == [1]
    assert info1["reservInfo"]["time"] == {"time": "0705", "timeSection": 0}
    assert info1["reservFatcSet"]["airTemp"]["value"] == "21.5"
    assert "offPeakPowerInfo" in body
    assert "AuthorizationCCSP" not in call.kwargs["headers"]
    assert call.kwargs["headers"]["Authorization"] == "Bearer ccs-token"


def test_schedule_charging_and_climate_fills_unchanged_from_vehicle():
    """None option fields resolve from vehicle state, not blank defaults."""
    options = ScheduleChargingClimateRequestOptions()
    options.off_peak_charge_only_enabled = True
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    vehicle.ev_schedule_charge_enabled = True
    vehicle.ev_off_peak_start_time = dt.time(22, 30)
    vehicle.ev_off_peak_end_time = dt.time(6, 0)
    vehicle.ev_first_departure_enabled = True
    vehicle.ev_first_departure_time = dt.time(7, 5)
    vehicle.ev_first_departure_days = [1]
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(status_code=200, json=lambda: ENVELOPE)
        HyundaiCciApiEU.schedule_charging_and_climate(api, token, vehicle, options)
    body = post.call_args.kwargs["json"]
    assert body["reservFlag"] == 1
    assert body["offPeakPowerInfo"]["offPeakPowerFlag"] == 2
    start = body["offPeakPowerInfo"]["offPeakPowerTime1"]["starttime"]
    assert start == {"time": "1030", "timeSection": 1}
    assert "offPeakPowerTime2" not in body["offPeakPowerInfo"]
    info1 = body["reservChargeInfo"]["reservChargeInfo1"]
    assert info1["reservChargeSet"] is True
    assert info1["reservInfo"]["day"] == [1]
    assert info1["reservInfo"]["time"] == {"time": "0705", "timeSection": 0}


def test_control_command_rc_not_0000_raises_api_error():
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(
            status_code=200,
            json=lambda: {"rc": "500-001", "msg": "internal error"},
        )
        with pytest.raises(APIError) as exc_info:
            HyundaiCciApiEU.lock_action(api, token, vehicle, VEHICLE_LOCK_ACTION.LOCK)
    assert "500-001" in str(exc_info.value)
    assert "internal error" in str(exc_info.value)
    # only one POST — rc != "0000" on a 200 must not retry
    assert post.call_count == 1


def test_control_command_retry_exhausted_raises_auth_error():
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    err = MagicMock(status_code=401, json=dict)
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.side_effect = [err, err]
        with pytest.raises(AuthenticationError):
            HyundaiCciApiEU.lock_action(api, token, vehicle, VEHICLE_LOCK_ACTION.LOCK)
    assert post.call_count == 2


def test_control_command_spring_404_raises_unsupported():
    """Spring "No static resource" body classifies as UnsupportedControlError."""
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(
            status_code=404,
            json=lambda: {
                "timestamp": "2026-09-01T00:00:00.000+00:00",
                "status": 404,
                "error": "Not Found",
                "message": ("No static resource gspa/v1/remote/vehicles/test123/door."),
                "path": "/gspa/v1/remote/vehicles/test123/door",
            },
        )
        with pytest.raises(UnsupportedControlError) as exc_info:
            HyundaiCciApiEU.lock_action(api, token, vehicle, VEHICLE_LOCK_ACTION.LOCK)
    assert "No static resource" in str(exc_info.value)


def test_control_command_success_standardized_envelope():
    """Live-probed 2026-09-05: a successful command returns the
    standardized {"data", "metaInfo"} envelope (HTTP 202); the polling SID
    sits in "data" (CarRemoteControlApiResponse) and metaInfo.retCode
    gates success."""
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    body = {
        "data": {"SID": "sid-std", "svcSID": "svc-std", "svcTime": "0"},
        "metaInfo": {"retCode": "S", "resCode": "202-000", "msgId": "x"},
    }
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(status_code=202, json=lambda: body)
        action_id = api.stop_rear_seat_alarm(token, vehicle)
    assert action_id == "gspa:sid-std"


def test_control_command_svc_sid_only_standardized_envelope():
    """Some commands return only svcSID in the standardized envelope."""
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    body = {
        "data": {"svcSID": "svc-only", "svcTime": "0"},
        "metaInfo": {"retCode": "S", "resCode": "202-000"},
    }
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(status_code=202, json=lambda: body)
        action_id = api.stop_rear_seat_alarm(token, vehicle)
    assert action_id == "gspa:svc-only"


def test_control_command_accepted_without_sid():
    """Live-probed 2026-09-05 (rearseat-alarm): an accepted command can
    return HTTP 202 with an EMPTY "data" object — no SID, no svcSID. The
    command was accepted, so the bare "gspa:" prefix is returned instead
    of raising."""
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    body = {
        "data": {},
        "metaInfo": {"retCode": "S", "resCode": "202-000", "msgId": "x"},
    }
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(status_code=202, json=lambda: body)
        action_id = api.stop_rear_seat_alarm(token, vehicle)
    assert action_id == "gspa:"


def test_control_command_2xx_business_error_raises():
    """A 2xx response with metaInfo.retCode "F" is a business error and
    raises a typed exception instead of parsing as a success (live-observed
    shape: retCode "F" + resCode "403-006")."""
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    body = {
        "data": {},
        "metaInfo": {"retCode": "F", "resCode": "403-006", "msgId": "x"},
    }
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(status_code=200, json=lambda: body)
        with pytest.raises(AuthenticationError):
            api.stop_rear_seat_alarm(token, vehicle)


def test_schedule_reservation_charge_na_utc_day_shift():
    """A local time west of UTC midnight shifts the wire day index back
    (Sunday 00:30 at UTC+2 -> Saturday 22:30 UTC), mirroring the app's
    device-local -> UTC conversion."""
    api = _make_api()
    api.data_timezone = dt.timezone(dt.timedelta(hours=2))
    token = _make_token()
    vehicle = _make_vehicle()
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        get_ct.return_value = ("Bearer ctrl-token-abc", 4_000_000_000)
        post.return_value = MagicMock(status_code=200, json=lambda: ENVELOPE)
        api.schedule_reservation_charge_na(
            token, vehicle, [0], dt.time(0, 30), dt.time(6, 0)
        )
    body = post.call_args.kwargs["json"]["reservChargeInfo"]
    assert body["reservInfo"] == {"day": [6], "time": "22:30:00Z"}


def test_start_ota_update_start():
    """start_ota_update(start=True) POSTs {updateStart: 1} to the mru
    ota-updates path (1 = start). The response has no polling SID, so
    the parsed body is returned."""
    result, call = _run_command(HyundaiCciApiEU.start_ota_update, True)
    assert isinstance(result, dict)
    assert call.args[0].endswith("/gspa/v1/mru/vehicles/test123/ota-updates")
    assert call.kwargs["json"] == {"updateStart": 1}


def test_start_ota_update_cancel():
    """start_ota_update(start=False) POSTs {updateStart: 2} (cancel)."""
    result, call = _run_command(HyundaiCciApiEU.start_ota_update, False)
    assert isinstance(result, dict)
    assert call.args[0].endswith("/gspa/v1/mru/vehicles/test123/ota-updates")
    assert call.kwargs["json"] == {"updateStart": 2}


def test_set_ota_reservation_passthrough():
    """set_ota_reservation POSTs the settings body unchanged to the D4
    path (missing vehicles/{carId} was the pre-rework bug)."""
    settings = {
        "operation": "create",
        "targetReservationTime": "20260905-0300",
        "originReservationTime": None,
    }
    result, call = _run_command(HyundaiCciApiEU.set_ota_reservation, settings)
    assert isinstance(result, dict)
    assert call.args[0].endswith(
        "/gspa/v1/mru/vehicles/test123/ota-updates-reservation"
    )
    assert call.kwargs["json"] == settings


def test_start_ota_update_uses_bearer_headers():
    """OTA commands authenticate with the standard GSPA headers — the
    PIN-derived control token path is not used."""
    api = _make_api()
    token = _make_token()
    vehicle = _make_vehicle()
    with (
        patch("hyundai_kia_connect_api.GspaApiEU.requests.post") as post,
        patch.object(HyundaiCciApiEU, "_get_control_token") as get_ct,
    ):
        post.return_value = MagicMock(status_code=200, json=lambda: ENVELOPE)
        HyundaiCciApiEU.start_ota_update(api, token, vehicle, True)
    get_ct.assert_not_called()
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer ccs-token"


def test_kia_charge_limits_use_the_live_proven_plugtype_mapping():
    """Kia GSPA charge-target: plugType 0 = DC, 1 = AC with the
    targetSOClist / targetSOClevel fields — live-proven on a PV5
    (2026-10-20): the library body applied (TargetSoC.Quick 100 -> 80,
    TargetSoC.Standard 70 -> 90), while the 1=AC / 2=DC variant from
    the issue tables was rejected with 400-002."""
    api = KiaCciApiEU(9, 1, "en")
    _action_id, call = _run_command_on(api, api.set_charge_limits, 90, 80)
    body = call.kwargs["json"]
    assert body["command"] == "set"
    assert body["targetSOClist"] == [
        {"plugType": 0, "targetSOClevel": 80},
        {"plugType": 1, "targetSOClevel": 90},
    ]


def test_kia_charging_current_sends_the_level_field():
    """Kia GSPA charging-current: {"chargingCurrent": level, "command":
    "set"} — live-proven on a PV5 (2026-10-20), 202 S 202-000 with the
    stored ElectricCurrentLevel.State following the value (1 = 100 %)."""
    api = KiaCciApiEU(9, 1, "en")
    _action_id, call = _run_command_on(api, api.set_charging_current, 1)
    body = call.kwargs["json"]
    assert body == {"chargingCurrent": 1, "command": "set"}


def test_capabilities_engine_panel_gate():
    """The remote-start request stays when either engine flag allows it,
    mirroring the app panel gate (engineClimateStart || engineStart)."""
    api = _make_api()
    vehicle = _make_vehicle()
    with (
        patch.object(api, "_gspa_post_for_data"),
        pytest.raises(UnsupportedControlError),
    ):
        vehicle.supports.engine_start = False
        vehicle.supports.engine_climate_start = False
        api.start_engine(_make_token(), vehicle, ClimateRequestOptions(climate=True))
    with patch.object(api, "_gspa_post_for_data") as post:
        vehicle.supports.engine_climate_start = True
        api.start_engine(_make_token(), vehicle, ClimateRequestOptions(climate=True))
        assert post.call_count == 1


def test_engine_gate_drops_the_dead_fe_branch():
    """A FE app-mode keeps the engine panel off even for a Turkish car (FE
    sits inside the engine-off set); a Turkish car with an engine-allowed
    mode derives True."""
    assert "FE" in GspaApiEU._APP_MODE_ENGINE_OFF
    fe_profile = {
        "appMode": "FE",
        "basic": {"country": "tr", "modelType": "HV"},
        "option": {},
        "serviceOption": {},
    }
    caps = GspaApiEU._derive_control_capabilities(fe_profile)
    assert caps["engine_start"] is False
    gen_profile = {
        "appMode": "GEN3",
        "basic": {"country": "tr", "modelType": "HV"},
        "option": {"airControlType": "0", "remoteControl": "1"},
        "serviceOption": {},
    }
    caps = GspaApiEU._derive_control_capabilities(gen_profile)
    assert caps["engine_start"] is True


def test_lamp_off_does_not_gate_the_valet_action():
    """The lamp capability gates turn_off_lamp at the manager level; the
    impl-side valet action carries no capability gate (it is stamped by
    serviceOption.remoteValetActOption)."""
    api = _make_api()
    vehicle = _make_vehicle()
    vehicle.supports.lamp_off = False
    with patch.object(api, "_gspa_control_command") as post:
        api.valet_mode_action(_make_token(), vehicle, "set")
        assert post.call_count == 1
