"""offPeakPowerFlag 0 ("not applied") survives a legacy schedule write.

The capture is a real EU legacy Niro EV status that reports flag 0. The flag
must be written back unchanged unless the caller sets the off-peak mode.
"""

import datetime as dt
from typing import Any

import pytest

from hyundai_kia_connect_api.ApiImpl import ScheduleChargingClimateRequestOptions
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


def _schedule(
    flag: int | None,
    options: ScheduleChargingClimateRequestOptions,
    cached_charge_only: bool | None = None,
) -> dict[str, Any]:
    api = KiaUvoApiEU.__new__(KiaUvoApiEU)
    api.data_timezone = KiaUvoApiEU.data_timezone
    api.temperature_range = KiaUvoApiEU.temperature_range
    api.SPA_API_URL_V2 = "https://example/api/v2/spa/"
    api._get_control_headers = lambda token, vehicle: {}  # type: ignore[method-assign]
    session = _Session()
    api.session = session  # type: ignore[assignment]

    data = load_fixture(CAPTURE)
    if flag is not None:
        info = data["vehicleStatus"]["evStatus"]["reservChargeInfos"][
            "offpeakPowerInfo"
        ]
        info["offPeakPowerFlag"] = flag
    vehicle = Vehicle(id="test-id")
    api._update_vehicle_properties(vehicle, data)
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
