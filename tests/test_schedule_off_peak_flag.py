"""offPeakPowerFlag 0 ("not applied") survives a legacy schedule write.

The capture is a real EU legacy Niro EV status that reports flag 0. The flag
must be written back unchanged unless the caller sets the off-peak mode.
A missing or out-of-range flag clears ``ev_off_peak_power_mode`` to None.
Both legacy parsers (EU ``vehicleStatus.*`` and the shared ``status.*`` one)
derive the mode and the bool from the same flag, so the newest legacy update
always wins over an older bool.
"""

import datetime as dt
from typing import Any

import pytest

from hyundai_kia_connect_api.ApiImpl import ScheduleChargingClimateRequestOptions
from hyundai_kia_connect_api.const import OFF_PEAK_POWER_MODE
from hyundai_kia_connect_api.exceptions import DeviceIDError
from hyundai_kia_connect_api.KiaUvoApiAU import KiaUvoApiAU
from hyundai_kia_connect_api.KiaUvoApiEU import KiaUvoApiEU
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle
from tests.fixture_helpers import load_fixture

CAPTURE = "updates/responses/eu_kia_niro_ev_2020_legacy_forced_idle.json"


class _Response:
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


_OK = {"resCode": 0, "msgId": "test-msg", "resMsg": None}
_DEVICE_ID_ERROR = {"retCode": "F", "resCode": "4002", "resMsg": "invalid deviceId"}


class _Session:
    """Records every payload; answers with ``replies`` in order, then success."""

    def __init__(self, replies: list[dict[str, Any]] | None = None) -> None:
        self.payloads: list[dict[str, Any]] = []
        self._replies = list(replies or [])

    @property
    def payload(self) -> dict[str, Any]:
        return self.payloads[-1]

    def post(self, url: str, json: dict[str, Any], **kwargs: Any) -> _Response:
        self.payloads.append(json)
        return _Response(self._replies.pop(0) if self._replies else _OK)


_MISSING = object()


def _api() -> KiaUvoApiEU:
    api = KiaUvoApiEU.__new__(KiaUvoApiEU)
    api.data_timezone = KiaUvoApiEU.data_timezone
    api.temperature_range = KiaUvoApiEU.temperature_range
    api.SPA_API_URL_V2 = "https://example/api/v2/spa/"
    api._get_control_headers = lambda token, vehicle: {}  # type: ignore[method-assign]
    return api


def _au_api() -> KiaUvoApiAU:
    """Shared ``ApiImplType1`` legacy parser (``status.*`` keys)."""
    api = KiaUvoApiAU.__new__(KiaUvoApiAU)
    api.data_timezone = KiaUvoApiAU.data_timezone
    api.temperature_range = KiaUvoApiAU.temperature_range
    return api


def _type1_status(flag: object = None) -> dict[str, Any]:
    """The same capture under the ``status`` root the shared parser reads."""
    return {"status": _status(flag)["vehicleStatus"]}


def _status(flag: object = None) -> dict[str, Any]:
    """Capture with the flag overridden (None = as captured, _MISSING = absent)."""
    data = load_fixture(CAPTURE)
    info = data["vehicleStatus"]["evStatus"]["reservChargeInfos"]["offpeakPowerInfo"]
    if flag is _MISSING:
        del info["offPeakPowerFlag"]
    elif flag is not None:
        info["offPeakPowerFlag"] = flag
    return data


def _schedule(
    flag: int | None,
    options: ScheduleChargingClimateRequestOptions,
    cached_charge_only: bool | None = None,
    later_flag: object = None,
    via_zero: bool = False,
) -> dict[str, Any]:
    api = _api()
    session = _Session()
    api.session = session  # type: ignore[assignment]

    vehicle = Vehicle(id="test-id")
    api._update_vehicle_properties(vehicle, _status(flag))
    if via_zero:
        # A later status update on the same vehicle reports flag 0.
        api._update_vehicle_properties(vehicle, _status())
    elif later_flag is not None:
        # A later status update on the same vehicle reports a different flag.
        api._update_vehicle_properties(vehicle, _status(later_flag))
    if cached_charge_only is not None:
        # A later cached (CCS2 Mode) update sets the bool without the raw flag.
        vehicle.ev_off_peak_charge_only_enabled = cached_charge_only
    api.schedule_charging_and_climate(None, vehicle, options)  # type: ignore[arg-type]
    return session.payload


def _departure_only() -> ScheduleChargingClimateRequestOptions:
    """The issue scenario: only a departure time changes."""
    return ScheduleChargingClimateRequestOptions(
        first_departure=ScheduleChargingClimateRequestOptions.DepartureOptions(
            time=dt.time(7, 30)
        )
    )


@pytest.mark.parametrize(
    ("flag", "expected"),
    [(None, 0), (1, 1), (2, 2)],
    ids=["not_applied_capture", "prioritised", "only"],
)
def test_flag_kept_when_only_departure_changes(flag: int | None, expected: int) -> None:
    payload = _schedule(flag, _departure_only())
    assert payload["offPeakPowerInfo"]["offPeakPowerFlag"] == expected


@pytest.mark.parametrize(("only", "expected"), [(True, 2), (False, 1)])
def test_explicit_option_overrides_not_applied(only: bool, expected: int) -> None:
    options = _departure_only()
    options.off_peak_charge_only_enabled = only
    payload = _schedule(None, options)
    assert payload["offPeakPowerInfo"]["offPeakPowerFlag"] == expected


@pytest.mark.parametrize(("cached", "expected"), [(True, 2), (False, 1)])
def test_stale_flag_not_kept_after_cached_mode_update(
    cached: bool, expected: int
) -> None:
    payload = _schedule(None, _departure_only(), cached_charge_only=cached)
    assert payload["offPeakPowerInfo"]["offPeakPowerFlag"] == expected


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        (None, OFF_PEAK_POWER_MODE.NOT_APPLIED),
        (1, OFF_PEAK_POWER_MODE.PRIORITISED),
        (2, OFF_PEAK_POWER_MODE.ONLY),
    ],
)
def test_mode_parsed_as_enum(flag: int | None, expected: OFF_PEAK_POWER_MODE) -> None:
    vehicle = Vehicle(id="test-id")
    _api()._update_vehicle_properties(vehicle, _status(flag))
    assert vehicle.ev_off_peak_power_mode is expected


def test_mode_none_when_key_missing() -> None:
    """0 then the key disappears: the stored mode is cleared."""
    vehicle = Vehicle(id="test-id")
    api = _api()
    api._update_vehicle_properties(vehicle, _status())
    assert vehicle.ev_off_peak_power_mode is OFF_PEAK_POWER_MODE.NOT_APPLIED
    api._update_vehicle_properties(vehicle, _status(_MISSING))
    assert vehicle.ev_off_peak_power_mode is None


def test_mode_none_when_value_leaves_known_range() -> None:
    vehicle = Vehicle(id="test-id")
    api = _api()
    api._update_vehicle_properties(vehicle, _status())
    assert vehicle.ev_off_peak_power_mode is OFF_PEAK_POWER_MODE.NOT_APPLIED
    api._update_vehicle_properties(vehicle, _status(3))
    assert vehicle.ev_off_peak_power_mode is None


def test_unknown_value_clears_mode_and_bool() -> None:
    """2 then 3: neither the mode nor the old bool survives."""
    vehicle = Vehicle(id="test-id")
    api = _api()
    api._update_vehicle_properties(vehicle, _status(2))
    assert vehicle.ev_off_peak_charge_only_enabled is True
    api._update_vehicle_properties(vehicle, _status(3))
    assert vehicle.ev_off_peak_power_mode is None
    assert vehicle.ev_off_peak_charge_only_enabled is None


def test_missing_key_keeps_bool() -> None:
    """An absent key says nothing about a bool that may come from CCS2."""
    vehicle = Vehicle(id="test-id")
    vehicle.ev_off_peak_charge_only_enabled = True
    _api()._update_vehicle_properties(vehicle, _status(_MISSING))
    assert vehicle.ev_off_peak_power_mode is None
    assert vehicle.ev_off_peak_charge_only_enabled is True


def test_out_of_range_after_not_applied_is_not_kept() -> None:
    """0 then 3: the stale 0 must not be written back; the usual 1 is sent."""
    payload = _schedule(None, _departure_only(), later_flag=3)
    assert payload["offPeakPowerInfo"]["offPeakPowerFlag"] == 1


@pytest.mark.parametrize("flag", [None, 1, 2])
def test_payload_flag_is_plain_int(flag: int | None) -> None:
    payload = _schedule(flag, _departure_only())
    assert type(payload["offPeakPowerInfo"]["offPeakPowerFlag"]) is int


@pytest.mark.parametrize("earlier", [1, 2])
def test_fresh_zero_beats_older_bool(earlier: int) -> None:
    """Legacy 1/2 then legacy 0 on one vehicle: 0 is written back, not 1/2."""
    payload = _schedule(earlier, _departure_only(), later_flag=None, via_zero=True)
    assert payload["offPeakPowerInfo"]["offPeakPowerFlag"] == 0


@pytest.mark.parametrize("earlier", [1, 2])
def test_fresh_zero_beats_older_bool_shared_parser(earlier: int) -> None:
    """Same sequence through the shared ApiImplType1 (AU/CN) parser."""
    api = _au_api()
    vehicle = Vehicle(id="test-id")
    api._update_vehicle_properties(vehicle, _type1_status(earlier))
    api._update_vehicle_properties(vehicle, _type1_status())
    assert vehicle.ev_off_peak_power_mode is OFF_PEAK_POWER_MODE.NOT_APPLIED
    assert vehicle.ev_off_peak_charge_only_enabled is None
    session = _Session()
    api.session = session  # type: ignore[assignment]
    api.SPA_API_URL_V2 = "https://example/api/v2/spa/"
    api._get_control_headers = lambda token, vehicle: {}  # type: ignore[method-assign]
    options = _departure_only()
    options.temperature = 21.0  # the shared parser reports no temperature
    api.schedule_charging_and_climate(None, vehicle, options)  # type: ignore[arg-type]
    assert session.payload["offPeakPowerInfo"]["offPeakPowerFlag"] == 0


@pytest.mark.parametrize("earlier", [None, 1, 2])
def test_shared_parser_flag_mapping(earlier: int | None) -> None:
    api = _au_api()
    vehicle = Vehicle(id="test-id")
    api._update_vehicle_properties(vehicle, _type1_status(earlier))
    expected = {
        None: (OFF_PEAK_POWER_MODE.NOT_APPLIED, None),
        1: (OFF_PEAK_POWER_MODE.PRIORITISED, False),
        2: (OFF_PEAK_POWER_MODE.ONLY, True),
    }[earlier]
    assert (
        vehicle.ev_off_peak_power_mode,
        vehicle.ev_off_peak_charge_only_enabled,
    ) == expected
    api._update_vehicle_properties(vehicle, _type1_status(3))
    assert vehicle.ev_off_peak_power_mode is None
    assert vehicle.ev_off_peak_charge_only_enabled is None


def test_zero_to_missing_key_is_not_kept() -> None:
    """0 then the key disappears: the mode is None, the usual 1 is sent."""
    payload = _schedule(None, _departure_only(), later_flag=_MISSING)
    assert payload["offPeakPowerInfo"]["offPeakPowerFlag"] == 1


def test_device_id_retry_keeps_saved_zero() -> None:
    """4002 then success: both attempts send 0; the caller's off-peak option stays unset."""
    api = _api()
    session = _Session([_DEVICE_ID_ERROR])
    api.session = session  # type: ignore[assignment]
    api._get_stamp = lambda: "stamp"  # type: ignore[method-assign]
    api._get_device_id = lambda stamp: "new-device-id"  # type: ignore[method-assign]
    vehicle = Vehicle(id="test-id")
    api._update_vehicle_properties(vehicle, _status())
    token = Token(username="u", password="p", access_token="at", device_id="old")
    options = _departure_only()
    api.schedule_charging_and_climate(token, vehicle, options)
    assert token.device_id == "new-device-id"
    assert [p["offPeakPowerInfo"]["offPeakPowerFlag"] for p in session.payloads] == [
        0,
        0,
    ]
    assert options.off_peak_charge_only_enabled is None


def test_device_id_error_is_raised_for_4002() -> None:
    """Guards the helper: the 4002 reply really maps to DeviceIDError."""
    from hyundai_kia_connect_api.ApiImplType1 import _check_response_for_errors

    with pytest.raises(DeviceIDError):
        _check_response_for_errors(_DEVICE_ID_ERROR)
