import copy
import datetime as dt

import pytest

from hyundai_kia_connect_api.const import ENGINE_TYPES
from hyundai_kia_connect_api.HyundaiCciApiEU import HyundaiCciApiEU
from hyundai_kia_connect_api.KiaCciApiEU import KiaCciApiEU
from hyundai_kia_connect_api.Vehicle import Vehicle

# Minimal CCS2 state (see test_ccs2_precondition_status.py).
BASE = {
    "Drivetrain": {
        "Odometer": 12345,
        "FuelSystem": {"DTE": {"Total": 300, "Unit": 1}},
    },
}


def parse(api_class, values):
    brand = 1 if api_class is KiaCciApiEU else 2
    api = api_class(region=1, brand=brand, language="en")
    vehicle = Vehicle(id="test-id")
    vehicle.engine_type = ENGINE_TYPES.EV
    state = copy.deepcopy(BASE)
    state.update(values)
    api._update_vehicle_properties_ccs2(vehicle, state)
    return vehicle


@pytest.mark.parametrize("api_class", [KiaCciApiEU, HyundaiCciApiEU])
@pytest.mark.parametrize(
    "offset,minutes",
    [("2", 120), ("1", 60), ("0", 0), ("-3", -180), ("5.5", 330), (None, 0)],
)
def test_ccs2_date_is_utc(api_class, offset, minutes):
    values = {"Date": "20270101160122.000"}
    if offset is not None:
        values["Offset"] = offset
    vehicle = parse(api_class, values)

    assert vehicle.last_updated_at == dt.datetime(2027, 1, 1, 16, 1, 22, tzinfo=dt.UTC)
    assert vehicle.timezone.utcoffset(None) == dt.timedelta(minutes=minutes)


@pytest.mark.parametrize("api_class", [KiaCciApiEU, HyundaiCciApiEU])
def test_ccs2_http_date_is_utc(api_class):
    vehicle = parse(api_class, {"Date": "Tue, 24 Jun 2025 16:18:10 GMT", "Offset": "2"})
    assert vehicle.last_updated_at == dt.datetime(
        2025, 6, 24, 16, 18, 10, tzinfo=dt.UTC
    )


@pytest.mark.parametrize("api_class", [KiaCciApiEU, HyundaiCciApiEU])
def test_ccs2_missing_date_uses_current_time(api_class):
    before = dt.datetime.now(dt.UTC)
    vehicle = parse(api_class, {"Offset": "2"})
    after = dt.datetime.now(dt.UTC)
    assert before <= vehicle.last_updated_at <= after
