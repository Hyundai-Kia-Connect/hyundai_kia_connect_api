import copy
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from hyundai_kia_connect_api.const import SEAT_LOCATION
from hyundai_kia_connect_api.exceptions import ServiceTemporaryUnavailable
from hyundai_kia_connect_api.GenesisCciApiEU import GenesisCciApiEU
from hyundai_kia_connect_api.HyundaiCciApiEU import HyundaiCciApiEU
from hyundai_kia_connect_api.KiaCciApiEU import KiaCciApiEU
from hyundai_kia_connect_api.KiaUvoApiAU import KiaUvoApiAU
from hyundai_kia_connect_api.KiaUvoApiEU import KiaUvoApiEU
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle
from hyundai_kia_connect_api.VehicleManager import VehicleManager
from tests.fixture_helpers import load_fixture
from tests.test_ccs2_vehicle_properties import CCS2_FIXTURE_FILES


def _token() -> Token:
    return Token(
        username="user",
        password="password",
        pin="1234",
        access_token="Bearer access",
        refresh_token="refresh",
        device_id="0123456789abcdef0123456789abcdef",
    )


def test_initialize_vehicles_reads_profile_per_vehicle() -> None:
    manager = VehicleManager(
        region=1, brand=1, username="user", password="password", pin=""
    )
    manager.token = _token()
    vehicles = [Vehicle(id="VEHICLE-1"), Vehicle(id="VEHICLE-2")]
    with (
        patch.object(manager.api, "get_vehicles", return_value=vehicles),
        patch.object(manager.api, "update_vehicle_profile") as update,
    ):
        manager.initialize_vehicles()
    assert [c.args[1] for c in update.call_args_list] == vehicles


def test_profile_read_failure_does_not_break_setup() -> None:
    manager = VehicleManager(
        region=1, brand=1, username="user", password="password", pin=""
    )
    manager.token = _token()
    vehicle = Vehicle(id="VEHICLE-1")
    with (
        patch.object(manager.api, "get_vehicles", return_value=[vehicle]),
        patch.object(
            manager.api, "update_vehicle_profile", side_effect=RuntimeError("boom")
        ),
    ):
        manager.initialize_vehicles()
    assert manager.vehicles == {vehicle.id: vehicle}


def _eu_read(body: dict[str, Any]) -> tuple[Vehicle, MagicMock]:
    impl = KiaUvoApiEU(1, 1, "en")
    vehicle = Vehicle(id="VEHICLE-1", ccu_ccs2_protocol_support=0)
    with patch.object(impl, "session") as session:
        session.get.return_value = MagicMock(status_code=200, json=lambda: body)
        impl.update_vehicle_profile(_token(), vehicle)
    return vehicle, session


def test_eu_profile_driver_seat_location() -> None:
    vehicle, session = _eu_read(
        load_fixture("updates/responses/eu_kia_eniro_2021_profile.json")
    )
    assert session.get.call_args.args[0].endswith(
        "/api/v1/spa/vehicles/VEHICLE-1/profile"
    )
    assert vehicle.driver_seat_location is SEAT_LOCATION.LEFT


def test_eu_profile_seat_heaters_all_unreachable() -> None:
    # The e-Niro capture carries seatHeaterVent 0 for every seat, so no
    # seat can be reached by remote climate.
    vehicle, _ = _eu_read(
        load_fixture("updates/responses/eu_kia_eniro_2021_profile.json")
    )
    assert vehicle.supports.remote_seat_heater_front_left is False
    assert vehicle.supports.remote_seat_heater_front_right is False
    assert vehicle.supports.remote_seat_heater_rear_left is False
    assert vehicle.supports.remote_seat_heater_rear_right is False


def test_eu_profile_seat_heaters_supported_levels() -> None:
    # Gate edges no capture contains: string values coerce, 7 stays
    # unreachable.
    impl = KiaUvoApiEU(1, 2, "en")
    vehicle = Vehicle(id="VEHICLE-1", ccu_ccs2_protocol_support=0)
    body = {
        "retCode": "S",
        "resCode": "0000",
        "resMsg": {
            "vinInfo": [
                {
                    "option": {
                        "seatHeaterVent": {
                            "flSeatHeat": 6,
                            "frSeatHeat": "6",
                            "rlSeatHeat": 2,
                            "rrSeatHeat": 7,
                        }
                    }
                }
            ]
        },
    }
    with patch.object(impl, "session") as session:
        session.get.return_value = MagicMock(status_code=200, json=lambda: body)
        impl.update_vehicle_profile(_token(), vehicle)
    assert vehicle.supports.remote_seat_heater_front_left is True
    assert vehicle.supports.remote_seat_heater_front_right is True
    assert vehicle.supports.remote_seat_heater_rear_left is True
    assert vehicle.supports.remote_seat_heater_rear_right is False


def test_eu_profile_unknown_driver_seat_location() -> None:
    body = {
        "retCode": "S",
        "resCode": "0000",
        "resMsg": {"vinInfo": [{"option": {"drvSeatLoc": "X"}}]},
    }
    vehicle, _ = _eu_read(body)
    assert vehicle.driver_seat_location is None


def test_eu_profile_http_error_raises_typed_exception() -> None:
    impl = KiaUvoApiEU(1, 1, "en")
    vehicle = Vehicle(id="VEHICLE-1", ccu_ccs2_protocol_support=0)
    response = MagicMock(status_code=502, text="<html>Bad Gateway</html>")
    with (
        patch.object(impl, "session") as session,
        pytest.raises(ServiceTemporaryUnavailable),
    ):
        session.get.return_value = response
        impl.update_vehicle_profile(_token(), vehicle)
    response.json.assert_not_called()
    assert vehicle.driver_seat_location is None


def test_au_profile_uses_vehicle_headers_without_ccs2_support() -> None:
    impl = KiaUvoApiAU(5, 2, "en")
    vehicle = Vehicle(id="VEHICLE-1", ccu_ccs2_protocol_support=1)
    body = load_fixture("updates/responses/eu_kia_eniro_2021_profile.json")
    with patch.object(impl, "session") as session:
        session.get.return_value = MagicMock(status_code=200, json=lambda: body)
        impl.update_vehicle_profile(_token(), vehicle)
    assert session.get.call_args.kwargs["headers"]["Ccuccs2protocolsupport"] == "0"


@pytest.mark.parametrize(
    ("option", "expected"),
    [
        ({"clmtCtrlOption": 1}, True),
        ({"clmtCtrlOption": "1"}, True),
        ({"clmtCtrlOption": 0}, False),
        ({"clmtCtrlOption": "X"}, None),
        ({}, None),
    ],
)
def test_eu_profile_climate_duration_gates(
    option: dict[str, Any], expected: bool | None
) -> None:
    vehicle, _ = _eu_read(
        {
            "retCode": "S",
            "resCode": "0000",
            "resMsg": {"vinInfo": [{"option": option}]},
        }
    )
    assert vehicle.supports.climate_duration_setting is expected


def test_eu_profile_missing_option_block_reads_unknown() -> None:
    vehicle, _ = _eu_read(
        {"retCode": "S", "resCode": "0000", "resMsg": {"vinInfo": []}}
    )
    assert vehicle.supports.climate_duration_setting is None


def test_gspa_profile_legacy_read_and_duration() -> None:
    impl = HyundaiCciApiEU(region=9, brand=2, language="en")
    vehicle = Vehicle(id="VEHICLE-1", ccu_ccs2_protocol_support=1)
    with patch.object(impl, "session") as session:
        session.post.return_value = MagicMock(
            status_code=200, json=lambda: {"resMsg": {"deviceId": "legacy-id"}}
        )
        session.get.return_value = MagicMock(
            status_code=200,
            json=lambda: load_fixture(
                "updates/responses/eu_hyundai_gspa_santa_fe_2026_hev_profile.json"
            ),
        )
        impl.update_vehicle_profile(_token(), vehicle)
    assert session.post.call_args.args[0].startswith(
        "https://prd.eu-ccapi.hyundai.com:8080/api/v1/spa/notifications/register"
    )
    assert session.get.call_args.args[0].startswith(
        "https://prd.eu-ccapi.hyundai.com:8080/api/v1/spa/vehicles/VEHICLE-1/profile"
    )
    assert session.get.call_args.kwargs["headers"]["ccsp-device-id"] == "legacy-id"
    # The Santa Fe capture has no clmtCtrlOption key: the flag stays None.
    assert vehicle.supports.climate_duration_setting is None


def _cci_vehicle_from_profile(
    impl: HyundaiCciApiEU | KiaCciApiEU, side: str | None
) -> Vehicle:
    """Read the Santa Fe profile capture with drvSeatLoc set to ``side``."""
    body = copy.deepcopy(
        load_fixture("updates/responses/eu_hyundai_gspa_santa_fe_2026_hev_profile.json")
    )
    option = body["resMsg"]["vinInfo"][0]["option"]
    if side is None:
        del option["drvSeatLoc"]
    else:
        option["drvSeatLoc"] = side
    vehicle = Vehicle(id="VEHICLE-1", ccu_ccs2_protocol_support=1)
    with patch.object(impl, "session") as session:
        session.post.return_value = MagicMock(
            status_code=200, json=lambda: {"resMsg": {"deviceId": "legacy-id"}}
        )
        session.get.return_value = MagicMock(status_code=200, json=lambda: body)
        impl.update_vehicle_profile(_token(), vehicle)
    return vehicle


@pytest.mark.parametrize(
    "impl",
    [HyundaiCciApiEU(9, 2, "en"), KiaCciApiEU(9, 1, "en")],
    ids=["hyundai", "kia"],
)
@pytest.mark.parametrize(
    ("side", "expected"),
    [
        ("L", SEAT_LOCATION.LEFT),
        ("R", SEAT_LOCATION.RIGHT),
        ("X", None),
        (None, None),
    ],
)
def test_gspa_profile_driver_seat_location(
    impl: HyundaiCciApiEU | KiaCciApiEU,
    side: str | None,
    expected: SEAT_LOCATION | None,
) -> None:
    assert _cci_vehicle_from_profile(impl, side).driver_seat_location is expected


@pytest.mark.parametrize(("side", "driver_is_left"), [("L", True), ("R", False)])
def test_gspa_profile_side_maps_status(side: str, driver_is_left: bool) -> None:
    impl = HyundaiCciApiEU(region=9, brand=2, language="en")
    vehicle = _cci_vehicle_from_profile(impl, side)
    state = copy.deepcopy(load_fixture(CCS2_FIXTURE_FILES[0]))
    state["Cabin"]["Window"]["Row1"] = {
        "Driver": {"Open": 1, "OpenLevel": 0},
        "Passenger": {"Open": 0, "OpenLevel": 0},
    }
    state["Cabin"]["Window"]["Row2"] = {
        "Left": {"Open": 1, "OpenLevel": 0},
        "Right": {"Open": 0, "OpenLevel": 0},
    }
    impl._update_vehicle_properties_ccs2(vehicle, state)
    assert vehicle.front_left_window_is_open is driver_is_left
    assert vehicle.front_right_window_is_open is not driver_is_left
    # Row2 is keyed by physical side, so it never follows the driver.
    assert vehicle.back_left_window_is_open is True
    assert vehicle.back_right_window_is_open is False


def test_gspa_profile_http_error_raises() -> None:
    impl = HyundaiCciApiEU(region=9, brand=2, language="en")
    vehicle = Vehicle(id="VEHICLE-1", ccu_ccs2_protocol_support=1)
    with patch.object(impl, "session") as session:
        session.get.return_value = MagicMock(status_code=503)
        with pytest.raises(ServiceTemporaryUnavailable):
            impl.update_vehicle_profile(_token(), vehicle)
    assert vehicle.supports.climate_duration_setting is None


def test_gspa_profile_genesis_skipped() -> None:
    impl = GenesisCciApiEU(region=9, brand=3, language="en")
    vehicle = Vehicle(id="VEHICLE-1")
    with patch.object(impl, "session") as session:
        impl.update_vehicle_profile(_token(), vehicle)
    session.get.assert_not_called()
    session.post.assert_not_called()
