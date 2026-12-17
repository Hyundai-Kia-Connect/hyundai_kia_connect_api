"""offPeakPowerFlag 0 ("not applied") survives a legacy schedule write.

The capture is a real EU legacy Niro EV status that reports flag 0. The flag
must be written back unchanged unless the caller sets the off-peak mode.
A missing or out-of-range flag clears ``ev_off_peak_power_mode`` to None.
"""

import datetime as dt
from typing import Any

import pytest

from hyundai_kia_connect_api.ApiImpl import ScheduleChargingClimateRequestOptions
from hyundai_kia_connect_api.const import OFF_PEAK_POWER_MODE
from hyundai_kia_connect_api.KiaUvoApiEU import KiaUvoApiEU
from hyundai_kia_connect_api.Vehicle import Vehicle
from tests.fixture_helpers import load_fixture

CAPTURE = "updates/responses/eu_kia_niro_ev_2020_legacy_forced_idle.json"


class _Response:
    def json(self) -> dict[str, Any]:
        return {"resCode": 0, "msgId": "test-msg", "resMsg": None}


class _Session:
    def __init__(self) -> None:
        self.payload: dict[str, Any] = {}

    def post(self, url: str, json: dict[str, Any], **kwargs: Any) -> _Response:
        self.payload = json
        return _Response()


_MISSING = object()


def _api() -> KiaUvoApiEU:
    api = KiaUvoApiEU.__new__(KiaUvoApiEU)
    api.data_timezone = KiaUvoApiEU.data_timezone
    api.temperature_range = KiaUvoApiEU.temperature_range
    api.SPA_API_URL_V2 = "https://example/api/v2/spa/"
    api._get_control_headers = lambda token, vehicle: {}  # type: ignore[method-assign]
    return api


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
) -> dict[str, Any]:
    api = _api()
    session = _Session()
    api.session = session  # type: ignore[assignment]

    vehicle = Vehicle(id="test-id")
    api._update_vehicle_properties(vehicle, _status(flag))
    if later_flag is not None:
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
    vehicle = Vehicle(id="test-id")
    _api()._update_vehicle_properties(vehicle, _status(_MISSING))
    assert vehicle.ev_off_peak_power_mode is None


def test_mode_none_when_value_leaves_known_range() -> None:
    vehicle = Vehicle(id="test-id")
    api = _api()
    api._update_vehicle_properties(vehicle, _status())
    assert vehicle.ev_off_peak_power_mode is OFF_PEAK_POWER_MODE.NOT_APPLIED
    api._update_vehicle_properties(vehicle, _status(3))
    assert vehicle.ev_off_peak_power_mode is None


def test_out_of_range_after_not_applied_is_not_kept() -> None:
    """0 then 3: the stale 0 must not be written back; the usual 1 is sent."""
    payload = _schedule(None, _departure_only(), later_flag=3)
    assert payload["offPeakPowerInfo"]["offPeakPowerFlag"] == 1


def test_payload_flag_is_plain_int() -> None:
    payload = _schedule(None, _departure_only())
    assert type(payload["offPeakPowerInfo"]["offPeakPowerFlag"]) is int
