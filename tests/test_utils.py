import datetime
from zoneinfo import ZoneInfo

import pytest

from hyundai_kia_connect_api.const import SEAT_LOCATION
from hyundai_kia_connect_api.utils import (
    bool_or_none,
    ccs2_reservation_time_or_none,
    detect_timezone_for_date,
    enum_or_none,
    float_or_none,
    get_child_value,
    parse_datetime,
    pressure_or_none,
)


def test_detect_timezone_for_date():
    pacific = ZoneInfo("Canada/Pacific")
    eastern = ZoneInfo("Canada/Eastern")
    # apiStartDate 20221214192418 and lastStatusDate 20221214112426 are from
    # https://github.com/Hyundai-Kia-Connect/kia_uvo/issues/488#issuecomment-1352038594
    apiStartDate = datetime.datetime(2022, 12, 14, 19, 24, 18, tzinfo=datetime.UTC)
    lastStatusDate = datetime.datetime(2022, 12, 14, 11, 24, 26)
    assert detect_timezone_for_date(lastStatusDate, apiStartDate, [pacific]) == pacific
    assert detect_timezone_for_date(lastStatusDate, apiStartDate, [eastern]) is None


def test_detect_timezone_for_date_newfoundland():
    # Newfoundland NDT is UTC-0230 (NST is UTC-0330). Yes, half an hour.
    tz = ZoneInfo("Canada/Newfoundland")
    now_utc = datetime.datetime(2025, 9, 21, 23, 4, 30, tzinfo=datetime.UTC)
    early = datetime.datetime(2025, 9, 21, 20, 34, 0)
    after = datetime.datetime(2025, 9, 21, 20, 34, 59)
    assert detect_timezone_for_date(early, now_utc, [tz]) == tz
    assert detect_timezone_for_date(after, now_utc, [tz]) == tz


def test_float_or_none_none():
    assert float_or_none(None) is None


def test_float_or_none_off_string():
    assert float_or_none("OFF") is None


def test_float_or_none_numeric_string():
    assert float_or_none("72") == 72.0
    assert isinstance(float_or_none("72"), float)


def test_float_or_none_int():
    assert float_or_none(72) == 72.0
    assert isinstance(float_or_none(72), float)


def test_float_or_none_decimal_string():
    assert float_or_none("72.5") == 72.5


def test_float_or_none_non_numeric():
    assert float_or_none("abc") is None


def test_bool_or_none_none():
    assert bool_or_none(None) is None


def test_bool_or_none_truthy():
    assert bool_or_none(1) is True
    assert bool_or_none("1") is True


def test_bool_or_none_falsy():
    assert bool_or_none(0) is False
    assert bool_or_none("") is False


def test_pressure_or_none_none():
    assert pressure_or_none(None) is None


def test_pressure_or_none_sentinel_255():
    # 255 (0xFF) is the TPMS "no reading" sentinel (car off / before driving).
    assert pressure_or_none(255) is None


def test_pressure_or_none_real_value_passthrough():
    # Known-good raw values pass through unchanged for the caller to scale.
    assert pressure_or_none(27) == 27  # bar (raw 27 -> 2.7)
    assert pressure_or_none(38) == 38  # psi
    assert pressure_or_none(51) == 51  # kPa
    assert pressure_or_none(0) == 0  # 0 is NOT a sentinel (could be a flat)


def test_ccs2_reservation_time_sentinel_31_70_is_none_silent():
    # Kia EV3 AU/EU ships OffPeakTime 31:70 (Mode=0) as "unconfigured" (#1269,
    # kia_uvo #1108). hour>23 / minute>59 -> None, must NOT raise.
    assert ccs2_reservation_time_or_none(31, 70) is None
    assert ccs2_reservation_time_or_none(25, 0) is None
    assert ccs2_reservation_time_or_none(0, 60) is None
    assert ccs2_reservation_time_or_none(-1, 0) is None


def test_ccs2_reservation_time_stub_block_is_none():
    # EV9 Schedule = {"Enable": False} with no Hour/Min -> None.
    assert ccs2_reservation_time_or_none(None, None) is None
    assert ccs2_reservation_time_or_none(None, 30) is None
    assert ccs2_reservation_time_or_none(14, None) is None


def test_ccs2_reservation_time_valid():
    assert ccs2_reservation_time_or_none(14, 40) == datetime.time(14, 40)
    assert ccs2_reservation_time_or_none(0, 0) == datetime.time(0, 0)  # midnight valid
    assert ccs2_reservation_time_or_none(23, 59) == datetime.time(23, 59)


def test_ccs2_reservation_time_malformed_raises():
    # string/null where int() fails -> raise so the caller logs a genuine
    # malformed-block warning (not the known sentinel).
    with pytest.raises((TypeError, ValueError)):
        ccs2_reservation_time_or_none("xx", 0)
    with pytest.raises((TypeError, ValueError)):
        ccs2_reservation_time_or_none(14, "yy")


def test_float_or_none_empty_string():
    assert float_or_none("") is None


def test_parse_datetime_none_returns_none():
    # The fix: None input must return None, not a 2000-01-01 sentinel.
    # Previously this returned datetime(2000, 1, 1) which HA rendered as
    # "27 years ago" for location_last_updated_at (kia_uvo #1771 sidetask).
    assert parse_datetime(None, datetime.UTC) is None


def test_parse_datetime_none_no_timezone_returns_none():
    # timezone=None path must also return None for None input.
    assert parse_datetime(None, None) is None


def test_parse_datetime_new_format_gmt():
    tz = ZoneInfo("Europe/Warsaw")
    result = parse_datetime("Tue, 24 Jun 2025 16:18:10 GMT", tz)
    assert result == datetime.datetime(2025, 6, 24, 18, 18, 10, tzinfo=tz)


def test_parse_datetime_old_compact_format():
    result = parse_datetime("20250624161810", datetime.UTC)
    assert result == datetime.datetime(2025, 6, 24, 16, 18, 10, tzinfo=datetime.UTC)


def test_parse_datetime_old_iso_format_with_separators():
    result = parse_datetime("2025-06-24T16:18:10Z", datetime.UTC)
    assert result == datetime.datetime(2025, 6, 24, 16, 18, 10, tzinfo=datetime.UTC)


def test_parse_datetime_invalid_raises():
    with pytest.raises(ValueError):
        parse_datetime("garbage", datetime.UTC)


def test_parse_datetime_compact_labels_while_gmt_converts():
    """The compact form is only labelled; the GMT form is converted."""
    tz = ZoneInfo("Europe/Warsaw")
    assert parse_datetime("20250624161810", tz) == datetime.datetime(
        2025, 6, 24, 16, 18, 10, tzinfo=tz
    )
    assert parse_datetime("Tue, 24 Jun 2025 16:18:10 GMT", tz) == datetime.datetime(
        2025, 6, 24, 18, 18, 10, tzinfo=tz
    )


def test_get_child_value():
    data = {"a": {"b": [{"c": 1}]}}
    assert get_child_value(data, "a.b.0.c") == 1
    assert get_child_value(data, "a.x.0.c") is None
    assert get_child_value(None, "a.b") is None


def test_enum_or_none_none():
    assert enum_or_none(SEAT_LOCATION, None) is None


def test_enum_or_none_known_value():
    assert enum_or_none(SEAT_LOCATION, SEAT_LOCATION.RIGHT.value) is SEAT_LOCATION.RIGHT


def test_enum_or_none_unknown_value_warns(caplog):
    assert enum_or_none(SEAT_LOCATION, "unexpected") is None
    assert "Unknown SEAT_LOCATION value" in caplog.text
