# pylint:disable=missing-function-docstring,missing-class-docstring
"""driving_insight_eu.py — Driving Insight (DI) client for the EU CCI brands.

The EU CCI backend exposes a Driving Insight API family next to GSPA:
token-exchange ?serviceType=DI, a per-brand gateway
apigw-eu.hmg-corp.io/di-{brand}-eu/v0100, and reads headered with the DI
bearer token plus Cci-Access-Token. Reads are feature-gated per vehicle:
/vehicle/{vin} carries supportedFeatures, and a read whose feature is
absent answers 400 "Not supported Feature -> <code>". Only calls a
vehicle's supportedFeatures list names are attempted.

Verified live 2026-11-23 on a Hyundai Santa Fe HEV (token-exchange DI and
/vehicle/{vin}); Kia shapes per the issue #1319/#1320 reports
(live-verified on a PV5 by the reporter).
"""

from __future__ import annotations

import datetime as dt
import logging
import math
from typing import TYPE_CHECKING, Any

import requests

from .const import (
    DISTANCE_UNITS,
    DOMAIN,
    DRIVING_INSIGHT_FEATURE,
    PressureUnit,
)
from .utils import float_or_none, parse_datetime
from .Vehicle import (
    DailyDrivingStats,
    DayTripCounts,
    DayTripInfo,
    MonthTripInfo,
    TripInfo,
)

if TYPE_CHECKING:
    from .Token import Token
    from .Vehicle import Vehicle

_LOGGER = logging.getLogger(DOMAIN)


# DI tire/bound values are already display-unit values (firstFl/firstFr/
# firstRl/firstRr with firstUnit), NOT the CCS2 raw scale
# (PRESSURE_SCALES). Live sample: firstUnit 2 (bar) with 2.3 = 2.3 bar.
_TIRE_BOUND_KEYS = (
    ("firstFl", "tire_pressure_front_left"),
    ("firstFr", "tire_pressure_front_right"),
    ("firstRl", "tire_pressure_rear_left"),
    ("firstRr", "tire_pressure_rear_right"),
)


def _hhmmss(value: Any) -> str | None:
    """Time-of-day from an ignOnTime/ignOffTime: the live ISO-8601 form
    ("2026-11-20T15:04:07+01:00") or the legacy compact 14-digit one."""
    if isinstance(value, str) and len(value) >= 19 and value[10] in ("T", " "):
        return value[11:13] + value[14:16] + value[17:19]
    if isinstance(value, str) and len(value) == 14:
        return value[8:14]
    return None


def _di_trip(entry: dict[str, Any]) -> TripInfo:
    """One DI trip content entry -> TripInfo (times in minutes, distance km)."""
    ign_on = entry.get("ignOnTime")
    ign_off = entry.get("ignOffTime")
    return TripInfo(
        hhmmss=_hhmmss(ign_on),
        drive_time=entry.get("drvTime"),
        idle_time=entry.get("idleTime"),
        distance=entry.get("drvDist"),
        avg_speed=entry.get("avgSpeed"),
        max_speed=entry.get("maxSpeed"),
        end_hhmmss=_hhmmss(ign_off),
    )


def _di_nonnegative_number(value: Any) -> float | None:
    number = float_or_none(value)
    return (
        number if number is not None and math.isfinite(number) and number >= 0 else None
    )


def _di_energy_wh(value: Any) -> float | None:
    kwh = _di_nonnegative_number(value)
    return _di_nonnegative_number(kwh * 1000) if kwh is not None else None


def _merge_di_daily_stats(
    di_rows: list[DailyDrivingStats],
    gspa_rows: list[DailyDrivingStats],
    cached_rows: list[DailyDrivingStats],
) -> list[DailyDrivingStats]:
    """Prefer the complete GSPA row; use DI for dates with no GSPA row."""
    fresh = {row.date.date(): row for row in gspa_rows if row.date is not None}
    cached_gspa = {
        row.date.date(): row
        for row in cached_rows
        if row.date is not None
        and any(
            value is not None
            for value in (
                row.engine_consumption,
                row.climate_consumption,
                row.onboard_electronics_consumption,
                row.battery_care_consumption,
            )
        )
    }
    if not di_rows:
        return list((cached_gspa | fresh).values())
    merged = dict(fresh)
    for row in di_rows:
        if row.date is not None:
            day = row.date.date()
            # Until the two sources are compared live, never mix the fields.
            if day not in fresh:
                merged[day] = cached_gspa.get(day, row)
    return list(merged.values())


class DrivingInsightMixin:
    """Driving Insight reads for the EU CCI brand classes.

    Host-class contract: CCI_API_URL and LANGUAGE for the exchange
    header builders (CciAuthMixin), plus DI_BASE_URL and
    DRIVING_INSIGHT_VERIFIED — set both on a brand class only after live
    verification on that brand.
    """

    DI_BASE_URL: str | None = None
    DRIVING_INSIGHT_VERIFIED: bool = False

    if TYPE_CHECKING:
        # Host-provided state (CciAuthMixin contracts + GspaApiEU.__init__)
        # that this mixin relies on. data_timezone stays Any so the
        # declaration composes with the value-typed class attr on
        # GspaApiEU (dt.UTC) without an MRO mismatch.
        LANGUAGE: str
        data_timezone: Any

        def _exchange_ccs_token(
            self,
            device_id: str,
            cci_access_token: str,
            non_ccs_token: str,
            exchangeable_token: str,
            service_type: str = "CCS",
        ) -> tuple[str, dt.datetime]: ...

    def _ensure_di_token(self, token: Token) -> bool:
        """Exchange for a DI token when missing or expired; True when ready."""
        valid_until = token.di_token_valid_until
        if isinstance(valid_until, dt.datetime) and valid_until.tzinfo is None:
            valid_until = valid_until.replace(tzinfo=dt.UTC)
        if (
            token.di_access_token
            and valid_until is not None
            and valid_until - dt.timedelta(seconds=60) > dt.datetime.now(dt.UTC)
        ):
            return True
        try:
            di_token, di_valid_until = self._exchange_ccs_token(
                token.device_id or "",
                token.cci_access_token or "",
                token.non_ccs_token or "",
                token.exchangeable_token or "",
                service_type="DI",
            )
        except Exception:
            _LOGGER.debug(f"{DOMAIN} - DI token exchange failed")
            return False
        token.di_access_token = di_token
        token.di_token_valid_until = di_valid_until
        return bool(di_token)

    def _di_request(
        self, token: Token, vehicle: Vehicle, path: str
    ) -> dict[str, Any] | None:
        """GET a DI path; returns data on the success envelope, None otherwise.

        Feature-gate misses and non-2xx answer status "fail" envelopes;
        both are expected states (the vehicle does not support that read),
        logged at debug and returned as None.
        """
        if not (self.DI_BASE_URL and self.DRIVING_INSIGHT_VERIFIED):
            return None
        if not self._ensure_di_token(token):
            return None
        headers = {
            "Authorization": f"Bearer {token.di_access_token}",
            "Cci-Access-Token": token.access_token or "",
            "Client-Timezone": str(self.data_timezone),
            "Accept-Language": self.LANGUAGE or "en",
        }
        url = f"{self.DI_BASE_URL}{path}"
        endpoint = path.partition("?")[0]
        if vehicle.VIN:
            endpoint = endpoint.replace(vehicle.VIN, "{vin}")
        try:
            resp = requests.get(url, headers=headers, timeout=(5, 30))
        except requests.RequestException:
            _LOGGER.debug(f"{DOMAIN} - DI request failed: {endpoint}")
            return None
        try:
            body = resp.json()
        except ValueError:
            _LOGGER.debug(f"{DOMAIN} - DI non-JSON response: {endpoint}")
            return None
        if resp.status_code != 200 or body.get("status") != "success":
            _LOGGER.debug(
                f"{DOMAIN} - DI read unavailable: {endpoint} HTTP {resp.status_code}"
            )
            return None
        data = body.get("data")
        return data if isinstance(data, dict) else None

    def _update_di_data(
        self,
        token: Token,
        vehicle: Vehicle,
        gspa_daily_stats: list[DailyDrivingStats] | None = None,
    ) -> None:
        """DI reads that follow a cached update; gated by the brand flags.

        The feature list is read once per cycle and cached on the
        vehicle (None = never read); the feature reads append below.
        """
        if not (self.DI_BASE_URL and self.DRIVING_INSIGHT_VERIFIED):
            return
        try:
            if vehicle.driving_insight_supported_features is None:
                self.get_di_vehicle_info(token, vehicle)
        except Exception:
            _LOGGER.debug(f"{DOMAIN} - DI vehicle-info read failed")
        try:
            self._apply_di_tire_bound(token, vehicle)
        except Exception:
            _LOGGER.debug(f"{DOMAIN} - DI tire/bound read failed")
        try:
            self._update_di_trips(token, vehicle)
        except Exception:
            _LOGGER.debug(f"{DOMAIN} - DI trips update failed")
        try:
            self._update_di_ev_stats(token, vehicle, gspa_daily_stats=gspa_daily_stats)
        except Exception as error:
            _LOGGER.warning(
                "%s - DI ev-stats update failed (%s)", DOMAIN, type(error).__name__
            )

    def get_di_vehicle_info(self, token: Token, vehicle: Vehicle) -> None:
        """GET /vehicle/{vin}; caches supportedFeatures on the vehicle."""
        data = self._di_request(token, vehicle, f"/vehicle/{vehicle.VIN}")
        if data is None:
            return
        features = data.get("supportedFeatures")
        if not isinstance(features, list):
            vehicle.driving_insight_supported_features = []
            return
        # Unknown wire names are logged and dropped until they land as enum
        # members; the gate reads degrade to "feature absent" for them.
        parsed = []
        for feature in features:
            try:
                parsed.append(DRIVING_INSIGHT_FEATURE(feature))
            except ValueError:
                _LOGGER.debug(f"{DOMAIN} - unknown Driving Insight feature {feature!r}")
        vehicle.driving_insight_supported_features = parsed

    def _apply_di_tire_bound(self, token: Token, vehicle: Vehicle) -> None:
        """Fill tire_pressure_* from /tire/bound when stored-status has none.

        The DI values are display-unit values in the unit of firstUnit.
        They fill the fields only when the CCS2 display unit matches;
        with no display unit reported the values are filled anyway.
        """
        features = vehicle.driving_insight_supported_features or []
        if DRIVING_INSIGHT_FEATURE.TIRE_PRESSURE not in features:
            return
        # The read route needs vin as a query parameter; without it a Kia
        # PV5 answers HTTP 500 / 500000 (fellek, discussion #1909).
        data = self._di_request(token, vehicle, f"/tire/bound?vin={vehicle.VIN}")
        if not data:
            return
        unit_raw = data.get("firstUnit")
        if unit_raw is None:
            _LOGGER.debug(f"{DOMAIN} - DI tire/bound carries no firstUnit")
            return
        try:
            di_unit = PressureUnit(int(unit_raw))
        except (TypeError, ValueError):
            _LOGGER.debug(f"{DOMAIN} - Unknown DI tire unit {unit_raw!r}")
            return
        if (
            vehicle.tire_pressure_unit is not None
            and vehicle.tire_pressure_unit != di_unit
        ):
            _LOGGER.debug(
                f"{DOMAIN} - DI tire unit {di_unit.name} differs from the "
                f"stored-status display unit; tire/bound values skipped"
            )
            return
        for key, attr in _TIRE_BOUND_KEYS:
            value = float_or_none(data.get(key))
            if value is not None:
                setattr(vehicle, attr, round(value, 1))
        tire_time = data.get("tireTime")
        if isinstance(tire_time, str):
            vehicle.tire_pressure_last_updated_at = parse_datetime(
                tire_time, vehicle.timezone or self.data_timezone
            )

    def _update_di_trips(self, token: Token, vehicle: Vehicle) -> None:
        """Trip reads gated by the DI TRIPS feature.

        month_trip_info from trip/days/recent (per-day counts; the DI
        month shape carries no aggregate summary), day_trip_info from
        drive-history/trip?date= recentTripDate, and the DI odometer
        fills only when the stored-status carried none. On long trips
        the reported ignOnTime can be the upload time rather than the
        real start (#1319), same caveat as the legacy drvhistory fields.
        """
        features = vehicle.driving_insight_supported_features or []
        if DRIVING_INSIGHT_FEATURE.TRIPS not in features:
            return
        days = self._di_request(
            token, vehicle, f"/drive-history/trip/days/recent?vin={vehicle.VIN}"
        )
        if not days:
            return
        trip_days = days.get("tripDays")
        if isinstance(trip_days, dict) and isinstance(trip_days.get("month"), str):
            month = trip_days["month"]
            vehicle.month_trip_info = MonthTripInfo(
                yyyymm=month,
                day_list=[
                    DayTripCounts(
                        yyyymmdd=f"{month}{int(day_entry.get('day', 0)):02d}",
                        trip_count=day_entry.get("tripCnt"),
                    )
                    for day_entry in trip_days.get("trips") or []
                    if isinstance(day_entry, dict)
                ],
            )
        if vehicle.odometer is None:
            # The DI odometer fills only when the stored-status carried none.
            odometer_data = self._di_request(
                token, vehicle, f"/drive-history/odometer?vin={vehicle.VIN}"
            )
            odometer_value = float_or_none((odometer_data or {}).get("value"))
            if odometer_value is not None:
                vehicle.odometer = (odometer_value, DISTANCE_UNITS[1])
        recent_day = days.get("recentTripDate")
        if not isinstance(recent_day, str):
            return
        # The per-trip list grows as the car uploads its day's trips, so
        # the day read refreshes when the freshly reported count for that
        # day exceeds what the cached read holds; on an equal count the
        # per-trip list is settled for the day.
        today_count = None
        for day_entry in (trip_days or {}).get("trips") or []:
            if (
                isinstance(day_entry, dict)
                and f"{month}{int(day_entry.get('day', 0)):02d}" == recent_day
            ):
                today_count = day_entry.get("tripCnt")
        if (
            vehicle.day_trip_info is not None
            and vehicle.day_trip_info.yyyymmdd == recent_day
            and (
                today_count is None
                or today_count == len(vehicle.day_trip_info.trip_list or [])
            )
        ):
            return
        day_data = self._di_request(
            token,
            vehicle,
            # Kia PV5 answers HTTP 500 / 500000 without vin (fellek, #1909).
            f"/drive-history/trip?date={recent_day}&vin={vehicle.VIN}",
        )
        if not day_data:
            return
        summary = day_data.get("summary")
        trips = day_data.get("content")
        if not isinstance(summary, dict) or not isinstance(trips, list):
            return
        vehicle.day_trip_info = DayTripInfo(
            yyyymmdd=recent_day,
            summary=TripInfo(
                drive_time=summary.get("totalDrvTime"),
                distance=summary.get("totalDrvDist"),
            ),
            trip_list=[_di_trip(entry) for entry in trips if isinstance(entry, dict)],
        )

    def _update_di_ev_stats(
        self,
        token: Token,
        vehicle: Vehicle,
        *,
        gspa_daily_stats: list[DailyDrivingStats] | None = None,
    ) -> None:
        """Convert DI energy from kWh to Wh without changing lifetime counters."""
        vehicle.energy_consumed_30d = None
        vehicle.energy_regenerated_30d = None
        features = vehicle.driving_insight_supported_features or []
        if DRIVING_INSIGHT_FEATURE.EV_ENERGY_USAGE not in features:
            return
        data = self._di_request(
            token, vehicle, f"/drive-history/ev-stats?vin={vehicle.VIN}"
        )
        if not data:
            _LOGGER.warning("%s - DI ev-stats unavailable", DOMAIN)
            return
        totals = data.get("evStatistics")
        if isinstance(totals, dict):
            consumed_wh = _di_energy_wh(totals.get("totalPowerConsumption"))
            regen_wh = _di_energy_wh(totals.get("totalRegenPower"))
            vehicle.energy_consumed_30d = (
                round(consumed_wh, 1) if consumed_wh is not None else None
            )
            vehicle.energy_regenerated_30d = (
                round(regen_wh, 1) if regen_wh is not None else None
            )
        rows = data.get("evDrivingInfoList")
        if not isinstance(rows, list):
            return
        daily_stats: list[DailyDrivingStats] = []
        missing_date = invalid_date = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw_date = row.get("date")
            if not isinstance(raw_date, str) or not raw_date:
                missing_date += 1
                continue
            if len(raw_date) != 8 or not raw_date.isdecimal():
                invalid_date += 1
                continue
            try:
                parsed_date = dt.datetime.strptime(raw_date, "%Y%m%d").replace(
                    tzinfo=self.data_timezone
                )
            except ValueError:
                invalid_date += 1
                continue
            consumed_wh = _di_energy_wh(row.get("powerConsumption"))
            regenerated_wh = _di_energy_wh(row.get("regenPower"))
            mileage = _di_nonnegative_number(row.get("avrMileage"))
            distance = (
                _di_nonnegative_number(consumed_wh / 1000 * mileage)
                if consumed_wh is not None and mileage is not None
                else None
            )
            daily_stats.append(
                DailyDrivingStats(
                    date=parsed_date,
                    total_consumed=round(consumed_wh)
                    if consumed_wh is not None
                    else None,
                    regenerated_energy=round(regenerated_wh)
                    if regenerated_wh is not None
                    else None,
                    distance=round(distance, 1) if distance is not None else None,
                    distance_unit=DISTANCE_UNITS[1],
                )
            )
        if missing_date or invalid_date:
            _LOGGER.warning(
                "%s - DI ev-stats skipped rows: %d missing date, %d invalid date",
                DOMAIN,
                missing_date,
                invalid_date,
            )
        if daily_stats or not rows:
            vehicle.daily_stats = _merge_di_daily_stats(
                daily_stats, gspa_daily_stats or [], vehicle.daily_stats
            )
