"""Vehicle class"""

import datetime
import logging
import warnings
from dataclasses import dataclass, field
from typing import Any

from .const import (
    CHARGING_CONNECTOR_LOCK_STATE,
    CONNECTOR_FASTENING_STATE,
    DISTANCE_UNITS,
    DRIVING_INSIGHT_FEATURE,
    ENGINE_TYPES,
    FUEL_ECONOMY_UNITS,
    PRESSURE_UNITS,
    SEAT_LOCATION,
    PressureUnit,
)
from .utils import float_or_none, get_float, get_safe_local_datetime

_LOGGER = logging.getLogger(__name__)


@dataclass
class TripPoint:
    """One GPS point of a trip's trail"""

    hhmmss: str | None = None  # local time
    latitude: float | None = None
    longitude: float | None = None


@dataclass
class TripInfo:
    """Trip Info"""

    hhmmss: str | None = None  # will not be filled by summary
    drive_time: int | None = None  # minutes
    idle_time: int | None = None  # minutes
    distance: float | None = None
    avg_speed: float | None = None
    max_speed: int | None = None
    end_hhmmss: str | None = None  # trip end time; only where the API reports it
    # Driving-behaviour counters from trip detail (IN). The API names them
    # trip*Time; treated as event counts. None where not reported.
    hard_braking_count: int | None = None
    rapid_acceleration_count: int | None = None
    excessive_speed_count: int | None = None
    # Trip detail GPS trail (IN), a point about every 10 s. None where not reported.
    gps_trail: list[TripPoint] | None = None


@dataclass
class DayTripCounts:
    """Day trip counts"""

    yyyymmdd: str | None = None
    trip_count: int | None = None


@dataclass
class MonthTripInfo:
    """Month Trip Info"""

    yyyymm: str | None = None
    summary: TripInfo | None = None
    day_list: list[DayTripCounts] = field(default_factory=list)


@dataclass
class DayTripInfo:
    """Day Trip Info"""

    yyyymmdd: str | None = None
    summary: TripInfo | None = None
    trip_list: list[TripInfo] = field(default_factory=list)


@dataclass
class DailyDrivingStats:
    # energy stats are expressed in watthours (Wh)
    date: datetime.datetime | None = None
    total_consumed: int | None = None
    engine_consumption: int | None = None
    climate_consumption: int | None = None
    onboard_electronics_consumption: int | None = None
    battery_care_consumption: int | None = None
    regenerated_energy: int | None = None
    distance: float | None = None
    distance_unit: str | None = DISTANCE_UNITS[1]  # set to kms by default


@dataclass
class VehicleSupports:
    """Whether the vehicle supports each VehicleManager call; ``None`` is unknown."""

    # VehicleManager.set_windows_state
    window_control: bool | None = None
    # VehicleManager.start_valet_mode / stop_valet_mode
    valet_mode: bool | None = None
    # VehicleManager.get_svm_details / request_svm_capture
    svm: bool | None = None
    # Service Hub registration + the receive-only MQTT broker
    mqtt_push: bool | None = None
    # device.closeremote.precondition protocol (push metadata hu entry)
    hvac_close_remote: bool | None = None
    # device.closeremote.media.vehiclestatus protocol
    media_close_remote: bool | None = None
    # vehicle.ota.otaprogress protocol
    ota_progress: bool | None = None
    # vehicle.ota.scheduleupdate protocol
    schedule_update: bool | None = None
    # VehicleManager.update_sw_update_info (the owner-portal catalog
    # read). True where the region impl carries a portal brand code.
    sw_update_info: bool | None = None
    # Option 1 = the backend applies a caller-supplied remote-climate
    # duration; 0 = not offered; None = absent, unread or unparsable.
    climate_duration_setting: bool | None = None
    # Per-seat remote reachability from the vehicle profile's
    # seatHeaterVent block: 0 and 7 mean the seat cannot be reached
    # through remote climate. None = profile block absent or unread.
    remote_seat_heater_front_left: bool | None = None
    remote_seat_heater_front_right: bool | None = None
    remote_seat_heater_rear_left: bool | None = None
    remote_seat_heater_rear_right: bool | None = None
    # CCI carinfo controlOption block (EU, issues #1379/#1320) — per-command
    # booleans the app SDK gates its remote panels by. One item per
    # VehicleManager call home.
    door_lock: bool | None = None
    door_unlock: bool | None = None
    climate_start: bool | None = None
    climate_stop: bool | None = None
    # VehicleManager.start_engine / stop_engine
    engine_start: bool | None = None
    engine_stop: bool | None = None
    # The app's remote-start panel is gated by these two engine flags
    engine_climate_start: bool | None = None
    engine_climate_stop: bool | None = None
    # VehicleManager.start_charge / stop_charge
    charge_start: bool | None = None
    charge_stop: bool | None = None
    charge_port_open: bool | None = None
    charge_port_close: bool | None = None
    # VehicleManager.start_hazard_lights / start_hazard_lights_and_horn /
    # turn_off_lamp
    hazard: bool | None = None
    horn_light: bool | None = None
    lamp_off: bool | None = None
    # VehicleManager.open_frunk
    frunk_open: bool | None = None
    # VehicleManager.start_battery_conditioning
    battery_conditioning: bool | None = None


def _deprecated_supports_alias(alias: str, item: str) -> property:
    """Map a legacy flat ``vehicle.<alias>`` attribute onto ``vehicle.supports``."""
    message = f"Vehicle.{alias} is deprecated; use Vehicle.supports.{item} instead"

    def getter(self: "Vehicle") -> Any:
        warnings.warn(message, DeprecationWarning, stacklevel=2)
        return getattr(self.supports, item)

    def setter(self: "Vehicle", value: Any) -> None:
        warnings.warn(message, DeprecationWarning, stacklevel=2)
        setattr(self.supports, item, value)

    return property(getter, setter, doc=f"Deprecated alias for supports.{item}.")


@dataclass
class Vehicle:
    id: str
    name: str | None = None
    model: str | None = None
    registration_date: str | None = None
    year: int | None = None
    VIN: str | None = None
    key: str | None = None
    # EU or Type 1 version:
    ccu_ccs2_protocol_support: int | None = None
    generation: str | None = None
    # Not part of the API, enabled in our library for scanning.
    enabled: bool = True
    supports: VehicleSupports = field(default_factory=VehicleSupports)

    # Shared (EV/PHEV/HEV/IC)
    # General
    _total_driving_range: float | None = None
    _total_driving_range_value: float | None = None
    _total_driving_range_unit: str | None = None

    _odometer: float | None = None
    _odometer_value: float | None = None
    _odometer_unit: str | None = None

    _geocode_address: str | None = None
    _geocode_name: str | None = None
    # Coordinates of the last successful reverse geocode, to skip unchanged lookups.
    _geocode_latitude: float | None = None
    _geocode_longitude: float | None = None

    car_battery_percentage: int | None = None
    engine_is_running: bool | None = None

    _last_updated_at: datetime.datetime | None = None
    _last_scanned_at: datetime.datetime | None = None
    timezone: datetime.tzinfo = datetime.UTC  # default UTC

    dtc_count: int | None = None
    dtc_descriptions: dict[str, Any] | None = None

    maintenance_report_last_id: int | None = None
    maintenance_report_date: str | None = None
    maintenance_report_odometer: float | None = None
    maintenance_report_odometer_unit: str | None = None
    maintenance_report_systems: dict[str, Any] | None = None

    smart_key_battery_warning_is_on: bool | None = None
    washer_fluid_warning_is_on: bool | None = None
    brake_fluid_warning_is_on: bool | None = None

    _outside_temperature: float | None = None
    _outside_temperature_value: float | None = None
    _outside_temperature_unit: str | None = None

    # Climate
    _air_temperature: float | None = None
    _air_temperature_value: float | None = None
    _air_temperature_unit: str | None = None

    air_control_is_on: bool | None = None
    defrost_is_on: bool | None = None
    steering_wheel_heater_is_on: bool | None = None
    back_window_heater_is_on: bool | None = None
    side_mirror_heater_is_on: bool | None = None
    front_left_seat_status: str | None = None
    front_right_seat_status: str | None = None
    rear_left_seat_status: str | None = None
    rear_right_seat_status: str | None = None

    # Door Status
    is_locked: bool | None = None
    front_left_door_is_locked: bool | None = None
    front_right_door_is_locked: bool | None = None
    back_left_door_is_locked: bool | None = None
    back_right_door_is_locked: bool | None = None
    front_left_door_is_open: bool | None = None
    front_right_door_is_open: bool | None = None
    back_left_door_is_open: bool | None = None
    back_right_door_is_open: bool | None = None
    trunk_is_open: bool | None = None
    hood_is_open: bool | None = None

    # Window Status
    front_left_window_is_open: bool | None = None
    front_right_window_is_open: bool | None = None
    back_left_window_is_open: bool | None = None
    back_right_window_is_open: bool | None = None
    sunroof_is_open: bool | None = None

    driver_seat_location: SEAT_LOCATION | None = None

    # Valet Status
    valet_mode_active: bool | None = None

    # Software version (GSPA device-info read)
    software_version: str | None = None
    map_version: str | None = None
    ota_update_available: bool | None = None

    # Cached-failure flags for GSPA query endpoints (reset by force refresh).
    # _ota_checked: True after the first OTA check (no re-check until force
    # refresh); _valet_failed: True after a failed valet read, so later
    # polls skip it until force refresh resets it. The Driving Insight
    # feature list caches the /vehicle/{vin} read the same way
    # (None = never read; [] = read, no features enabled).
    _ota_checked: bool = False
    _valet_failed: bool = False
    driving_insight_supported_features: list[DRIVING_INSIGHT_FEATURE] | None = None

    # Push identity (per-vehicle level). mqtt_vehicle_id = topic infix,
    # distinct from Token.mqtt_client_id (the device-level registration id).
    mqtt_vehicle_id: str | None = None
    hu_client_id: str | None = None

    # Tire Pressure
    tire_pressure_all_warning_is_on: bool | None = None
    tire_pressure_rear_left_warning_is_on: bool | None = None
    tire_pressure_front_left_warning_is_on: bool | None = None
    tire_pressure_front_right_warning_is_on: bool | None = None
    tire_pressure_rear_right_warning_is_on: bool | None = None
    # Tire pressure values (CCS2 Chassis.Axle.*.Tire.Pressure). Model B: raw is
    # in the car's display unit; value = raw x PRESSURE_SCALES[PressureUnit].
    # See const.PRESSURE_UNITS / PRESSURE_SCALES. None when unreported.
    tire_pressure_front_left: float | None = None
    tire_pressure_front_right: float | None = None
    tire_pressure_rear_left: float | None = None
    tire_pressure_rear_right: float | None = None
    # When the DI tire/bound read filled the pressures (the car's own
    # TPMS upload time, car-local clock); only set alongside DI values.
    tire_pressure_last_updated_at: datetime.datetime | None = None
    # Tire-pressure display unit (PressureUnit IntEnum). Single source of truth;
    # the per-tire *_unit properties below derive the label from this (no
    # duplicate storage). HA entities read tire_pressure_<pos>_unit for
    # native_unit via the DYNAMIC_UNIT pattern.
    tire_pressure_unit: PressureUnit | None = None
    # Infotainment (ccNC) update availability from the EU update portal,
    # refreshed on demand (VehicleManager.get_sw_update_info). None = not
    # checked, or the catalog does not know the car's current version.
    sw_update_available: bool | None = None
    # The pendrive software target the portal publishes when an update is
    # available.
    sw_update_target: str | None = None
    # When the portal read last completed (every answered call, whatever
    # the fields resolved to): the caller's cadence control.
    sw_update_last_updated_at: datetime.datetime | None = None
    # Drive mode (CCS2 Chassis.DrivingMode.State): Eco/Sport/Comfort/Snow/Smart…
    drive_mode: str | None = None
    # Low oil level warning (HEV/ICE, CCS2 Drivetrain.InternalCombustionEngine.OilLevelWarning).
    # None when unreported so the entity is not created for vehicles without the sensor.
    oil_level_warning_is_on: bool | None = None
    # 12V auxiliary battery fault warning (CCS2 Electronics.Battery.Auxiliary.FailWarning).
    # None when unreported so the entity is not created for vehicles without the sensor.
    battery_auxiliary_fail_warning_is_on: bool | None = None

    # Service Data
    _next_service_distance: float | None = None
    _next_service_distance_value: float | None = None
    _next_service_distance_unit: str | None = None
    _last_service_distance: float | None = None
    _last_service_distance_value: float | None = None
    _last_service_distance_unit: str | None = None

    # Location
    _location_latitude: float | None = None
    _location_longitude: float | None = None
    _location_last_set_time: datetime.datetime | None = None
    # True after an attempt to fetch the (still unknown) location. In-memory
    # like the coordinates themselves: a restart/reload starts a fresh
    # attempt. Bounds the unknown-location fetch to one try per session so a
    # persistently failing Find-My-Car response cannot re-run on every poll.
    _location_fetch_attempted: bool = False

    # EV fields (EV/PHEV)

    ev_charge_port_door_is_open: bool | None = None
    ev_charging_power: float | None = None  # Charging power in kW

    ev_charge_limits_dc: int | None = None
    ev_charge_limits_ac: int | None = None
    ev_charging_current: int | None = (
        None  # Europe feature only, ac charging current limit
    )
    ev_v2l_discharge_limit: int | None = None
    ev_v2l_discharge_remain_time: int | None = None  # minutes (raw)
    ev_v2l_discharge_dte: int | None = None  # raw, unit not enum-mapped
    ev_v2l_mode: int | None = None  # raw SmartGrid.VehicleToLoad.Mode

    ev_v2l_status: bool | None = None
    ev_v2x_status: bool | None = None

    # energy consumed and regenerated since the vehicle was paired with the account
    # (so not necessarily for the vehicle's lifetime)
    # expressed in watt-hours (Wh)
    total_power_consumed: float | None = None  # Europe feature only
    total_power_regenerated: float | None = None  # Europe feature only
    # energy consumed in the last ~30 days
    # expressed in watt-hours (Wh)
    power_consumption_30d: float | None = None  # Europe feature only

    # feature only available for some regions (getter/setter for sorting)
    _daily_stats: list[DailyDrivingStats] = field(default_factory=list)

    # Other statuses from KiaCA logs
    accessory_on: bool | None = None
    ign3: bool | None = None
    remote_ignition: bool | None = None
    transmission_condition: int | None = None
    gear_position: int | None = None  # raw Transmission.GearPosition
    sleep_mode_check: bool | None = None
    auto_cut_battery_prewarning_on: bool | None = None

    # Charge-complete alarm options (GSPA ChargingInformation.Setting.
    # CompleteAlarm.* — independent preset flags, raw booleans).
    ev_charge_complete_alarm_before_10min: bool | None = None
    ev_charge_complete_alarm_before_20min: bool | None = None
    ev_charge_complete_alarm_before_30min: bool | None = None
    ev_charge_complete_alarm_off: bool | None = None
    # Expected charge window (GSPA ChargingInformation.ExpectedTime) —
    # hour/min guarded by ccs2_reservation_time_or_none (Day semantics
    # unconfirmed, not exposed).
    ev_charge_expected_start_time: datetime.time | None = None
    ev_charge_expected_end_time: datetime.time | None = None

    # Average fuel economy (Drivetrain.FuelSystem.AverageFuelEconomy);
    # values raw, the *_unit properties translate Unit for the DYNAMIC_UNIT
    # pattern.
    average_fuel_economy_accumulated: float | None = None
    average_fuel_economy_drive: float | None = None
    average_fuel_economy_after_refuel: float | None = None
    average_fuel_economy_unit: int | None = None

    # Lamp status fields (KiaUvoApiEU and CA)
    headlamp_status: int | None = None
    headlamp_left_low: bool | None = None
    headlamp_right_low: bool | None = None
    headlamp_left_high: bool | None = None
    headlamp_right_high: bool | None = None
    headlamp_left_bifunc: bool | None = None
    headlamp_right_bifunc: bool | None = None
    stop_lamp_left: bool | None = None
    stop_lamp_right: bool | None = None
    turn_signal_left_front: bool | None = None
    turn_signal_right_front: bool | None = None
    turn_signal_left_rear: bool | None = None
    turn_signal_right_rear: bool | None = None
    hazard_lights_on: bool | None = None

    # GSPA cabin extras (flat CCS2 schema)
    windshield_front_heater_is_on: bool | None = None
    air_cleaning_is_on: bool | None = None
    steering_wheel_heat_step: int | None = None

    # Deprecated flat aliases; use vehicle.supports.<item>.
    supports_window_control = _deprecated_supports_alias(
        "supports_window_control", "window_control"
    )
    supports_valet_mode = _deprecated_supports_alias(
        "supports_valet_mode", "valet_mode"
    )
    supports_svm = _deprecated_supports_alias("supports_svm", "svm")

    @property
    def daily_stats(self) -> list[DailyDrivingStats]:
        return self._daily_stats

    @daily_stats.setter
    def daily_stats(self, value: Any) -> None:
        result = value
        if result is not None and len(result) > 0:  # sort on decreasing date
            _LOGGER.debug(f"before daily_stats: {result}")
            result.sort(reverse=True, key=lambda k: k.date)
            _LOGGER.debug(f"after  daily_stats: {result}")
        self._daily_stats = result

    # feature only available for some regions (getter/setter for sorting)
    _month_trip_info: MonthTripInfo | None = None

    @property
    def month_trip_info(self) -> MonthTripInfo | None:
        return self._month_trip_info

    @month_trip_info.setter
    def month_trip_info(self, value: Any) -> None:
        result = value
        if (
            result is not None
            and hasattr(result, "day_list")
            and len(result.day_list) > 0
        ):  # sort on increasing yyyymmdd
            _LOGGER.debug(f"before month_trip_info: {result}")
            result.day_list.sort(key=lambda k: k.yyyymmdd)
            _LOGGER.debug(f"after  month_trip_info: {result}")
        self._month_trip_info = result

    # feature only available for some regions (getter/setter for sorting)
    _day_trip_info: DayTripInfo | None = None

    @property
    def day_trip_info(self) -> DayTripInfo | None:
        return self._day_trip_info

    @day_trip_info.setter
    def day_trip_info(self, value: Any) -> None:
        result = value
        if (
            result is not None
            and hasattr(result, "trip_list")
            and len(result.trip_list) > 0
        ):  # sort on descending hhmmss
            _LOGGER.debug(f"before day_trip_info: {result}")
            result.trip_list.sort(reverse=True, key=lambda k: k.hhmmss)
            _LOGGER.debug(f"after day_trip_info: {result}")
        self._day_trip_info = result

    ev_battery_percentage: int | None = None
    ev_battery_pack_voltage: int | None = None
    ev_battery_chiller_rpm: int | None = None
    ev_battery_heating_state: bool | None = None
    _ev_battery_water_temperature: int | None = None
    _ev_battery_water_temperature_value: int | None = None
    _ev_battery_water_temperature_unit: str | None = None

    _ev_battery_temperature_min: int | None = None
    _ev_battery_temperature_min_value: int | None = None
    _ev_battery_temperature_min_unit: str | None = None

    _ev_battery_temperature_max: int | None = None
    _ev_battery_temperature_max_value: int | None = None
    _ev_battery_temperature_max_unit: str | None = None
    ev_battery_winter_mode: bool | None = None
    ev_battery_soh_percentage: int | None = None
    ev_battery_remain: int | None = None
    ev_battery_capacity: int | None = None
    ev_battery_is_charging: bool | None = None
    ev_battery_is_plugged_in: bool | None = None
    # Raw connector-fastening state from the stored status (0 = disconnected,
    # 1 = connected; unknown or unreported = None).
    ev_connector_fastening_state: CONNECTOR_FASTENING_STATE | None = None
    # Connector lock actuator state; 1 = unlocked says nothing about the
    # cable, 5 = released and the cable can be pulled (kia_uvo#2069).
    ev_connector_lock_state: CHARGING_CONNECTOR_LOCK_STATE | None = None

    _ev_driving_range: float | None = None
    _ev_driving_range_value: float | None = None
    _ev_driving_range_unit: str | None = None

    _ev_estimated_current_charge_duration: int | None = None
    _ev_estimated_current_charge_duration_value: int | None = None
    _ev_estimated_current_charge_duration_unit: str | None = None

    _ev_estimated_fast_charge_duration: int | None = None
    _ev_estimated_fast_charge_duration_value: int | None = None
    _ev_estimated_fast_charge_duration_unit: str | None = None

    _ev_estimated_portable_charge_duration: int | None = None
    _ev_estimated_portable_charge_duration_value: int | None = None
    _ev_estimated_portable_charge_duration_unit: str | None = None

    ev_battery_precondition_enabled: bool | None = None

    _ev_estimated_station_charge_duration: int | None = None
    _ev_estimated_station_charge_duration_value: int | None = None
    _ev_estimated_station_charge_duration_unit: str | None = None

    _ev_target_range_charge_AC: float | None = None
    _ev_target_range_charge_AC_value: float | None = None
    _ev_target_range_charge_AC_unit: str | None = None

    _ev_target_range_charge_DC: float | None = None
    _ev_target_range_charge_DC_value: float | None = None
    _ev_target_range_charge_DC_unit: str | None = None

    ev_power_consumption_battery_cooling: float | None = None
    ev_power_consumption_battery_heater: float | None = None
    ev_power_consumption_air_conditioning: float | None = None

    ev_first_departure_enabled: bool | None = None
    ev_second_departure_enabled: bool | None = None

    ev_first_departure_days: list[int] | None = None
    ev_second_departure_days: list[int] | None = None

    ev_first_departure_time: datetime.time | None = None
    ev_second_departure_time: datetime.time | None = None

    ev_first_departure_climate_enabled: bool | None = None
    ev_second_departure_climate_enabled: bool | None = None

    _ev_first_departure_climate_temperature: float | None = None
    _ev_first_departure_climate_temperature_value: float | None = None
    _ev_first_departure_climate_temperature_unit: str | None = None

    _ev_second_departure_climate_temperature: float | None = None
    _ev_second_departure_climate_temperature_value: float | None = None
    _ev_second_departure_climate_temperature_unit: str | None = None

    ev_first_departure_climate_defrost: bool | None = None
    ev_second_departure_climate_defrost: bool | None = None

    ev_off_peak_start_time: datetime.time | None = None
    ev_off_peak_end_time: datetime.time | None = None
    ev_off_peak_charge_only_enabled: bool | None = None

    ev_schedule_charge_enabled: bool | None = None

    # IC fields (PHEV/HEV/IC)
    _fuel_driving_range: float | None = None
    _fuel_driving_range_value: float | None = None
    _fuel_driving_range_unit: str | None = None
    fuel_level: float | None = None

    fuel_level_is_low: bool | None = None

    # Calculated fields
    engine_type: ENGINE_TYPES | None = None

    # Debug fields
    data: dict[str, Any] | None = None

    @property
    def geocode(self) -> tuple[str | None, str | None]:
        return self._geocode_name, self._geocode_address

    @geocode.setter
    def geocode(self, value: Any) -> None:
        if value:
            self._geocode_name = value[0]
            self._geocode_address = value[1]
        else:
            self._geocode_name = None
            self._geocode_address = None

    @property
    def total_driving_range(self) -> float | None:
        return self._total_driving_range

    @total_driving_range.setter
    def total_driving_range(self, value: Any) -> None:
        self._total_driving_range_value = value[0]
        self._total_driving_range = value[0]
        if value[1] is not None:
            self._total_driving_range_unit = value[1]

    @property
    def total_driving_range_unit(self) -> str | None:
        return self._total_driving_range_unit

    def _tire_pressure_unit_label(self) -> str | None:
        """Display-unit label for tire_pressure_unit (shared across all tires)."""
        if self.tire_pressure_unit is None:
            return None
        return PRESSURE_UNITS.get(self.tire_pressure_unit)

    @property
    def tire_pressure_front_left_unit(self) -> str | None:
        return self._tire_pressure_unit_label()

    @property
    def tire_pressure_front_right_unit(self) -> str | None:
        return self._tire_pressure_unit_label()

    @property
    def tire_pressure_rear_left_unit(self) -> str | None:
        return self._tire_pressure_unit_label()

    @property
    def tire_pressure_rear_right_unit(self) -> str | None:
        return self._tire_pressure_unit_label()

    @property
    def average_fuel_economy_accumulated_unit(self) -> str | None:
        return FUEL_ECONOMY_UNITS.get(self.average_fuel_economy_unit)

    @property
    def average_fuel_economy_drive_unit(self) -> str | None:
        return FUEL_ECONOMY_UNITS.get(self.average_fuel_economy_unit)

    @property
    def average_fuel_economy_after_refuel_unit(self) -> str | None:
        return FUEL_ECONOMY_UNITS.get(self.average_fuel_economy_unit)

    @property
    def next_service_distance(self) -> float | None:
        return self._next_service_distance

    @next_service_distance.setter
    def next_service_distance(self, value: Any) -> None:
        self._next_service_distance_value = value[0]
        self._next_service_distance = value[0]
        if value[1] is not None:
            self._next_service_distance_unit = value[1]

    @property
    def last_service_distance(self) -> float | None:
        return self._last_service_distance

    @last_service_distance.setter
    def last_service_distance(self, value: Any) -> None:
        self._last_service_distance_value = value[0]
        self._last_service_distance = value[0]
        if value[1] is not None:
            self._last_service_distance_unit = value[1]

    @property
    def last_updated_at(self) -> datetime.datetime | None:
        return self._last_updated_at

    @last_updated_at.setter
    def last_updated_at(self, value: Any) -> None:
        # workaround for: Timestamp of "last_updated_at" sensor is wrong #931
        # https://github.com/Hyundai-Kia-Connect/kia_uvo/issues/931#issuecomment-2381569934
        newest_updated_at = get_safe_local_datetime(value)
        previous_updated_at = self._last_updated_at
        if (
            newest_updated_at
            and previous_updated_at
            and newest_updated_at < previous_updated_at
        ):
            utcoffset = newest_updated_at.utcoffset()
            if utcoffset is not None:
                newest_updated_at_corrected = newest_updated_at + utcoffset
                if newest_updated_at_corrected >= previous_updated_at:
                    newest_updated_at = newest_updated_at_corrected
            newest_updated_at = max(
                newest_updated_at, previous_updated_at
            )  # keep old because newer
        self._last_updated_at = newest_updated_at

    @property
    def last_scanned_at(self) -> datetime.datetime | None:
        """When the integration last polled the server for this vehicle.

        Unlike last_updated_at (which comes from the car's syncDate),
        this is the local timestamp of when the API call was made.
        """
        return self._last_scanned_at

    @last_scanned_at.setter
    def last_scanned_at(self, value: Any) -> None:
        self._last_scanned_at = value

    @property
    def location_latitude(self) -> float | None:
        return self._location_latitude

    @property
    def location_longitude(self) -> float | None:
        return self._location_longitude

    @property
    def location(self) -> tuple[float | None, float | None]:
        return self._location_longitude, self._location_latitude

    @location.setter
    def location(self, value: Any) -> None:
        # Regions pass the raw API values through; normalise them to float.
        self._location_latitude = float_or_none(value[0])
        self._location_longitude = float_or_none(value[1])
        self._location_last_set_time = get_safe_local_datetime(value[2])

    @property
    def location_last_updated_at(self) -> datetime.datetime | None:
        """
        return last location datetime.
        last_updated_at and location_last_updated_at can be different.
        The newest of those 2 can be computed by the caller.
        """
        return self._location_last_set_time

    @property
    def odometer(self) -> float | None:
        return self._odometer

    @odometer.setter
    def odometer(self, value: Any) -> None:
        float_value = get_float(value[0])
        self._odometer_value = float_value
        self._odometer = float_value
        if value[1] is not None:
            self._odometer_unit = value[1]

    @property
    def odometer_unit(self) -> str | None:
        return self._odometer_unit

    @property
    def outside_temperature(self) -> float | None:
        return self._outside_temperature

    @outside_temperature.setter
    def outside_temperature(self, value: Any) -> None:
        self._outside_temperature_value = value[0]
        self._outside_temperature = float_or_none(value[0])
        if value[1] is not None:
            self._outside_temperature_unit = value[1]

    @property
    def air_temperature(self) -> float | None:
        return self._air_temperature

    @air_temperature.setter
    def air_temperature(self, value: Any) -> None:
        self._air_temperature_value = value[0]
        self._air_temperature = float_or_none(value[0])
        if value[1] is not None:
            self._air_temperature_unit = value[1]

    @property
    def ev_battery_water_temperature(self) -> int | None:
        return self._ev_battery_water_temperature

    @ev_battery_water_temperature.setter
    def ev_battery_water_temperature(self, value: Any) -> None:
        self._ev_battery_water_temperature_value = value[0]
        self._ev_battery_water_temperature = value[0]
        if value[1] is not None:
            self._ev_battery_water_temperature_unit = value[1]

    @property
    def ev_battery_water_temperature_unit(self) -> str | None:
        return self._ev_battery_water_temperature_unit

    @property
    def ev_battery_temperature_min(self) -> int | None:
        return self._ev_battery_temperature_min

    @ev_battery_temperature_min.setter
    def ev_battery_temperature_min(self, value: Any) -> None:
        self._ev_battery_temperature_min_value = value[0]
        self._ev_battery_temperature_min = value[0]
        if value[1] is not None:
            self._ev_battery_temperature_min_unit = value[1]

    @property
    def ev_battery_temperature_min_unit(self) -> str | None:
        return self._ev_battery_temperature_min_unit

    @property
    def ev_battery_temperature_max(self) -> int | None:
        return self._ev_battery_temperature_max

    @ev_battery_temperature_max.setter
    def ev_battery_temperature_max(self, value: Any) -> None:
        self._ev_battery_temperature_max_value = value[0]
        self._ev_battery_temperature_max = value[0]
        if value[1] is not None:
            self._ev_battery_temperature_max_unit = value[1]

    @property
    def ev_battery_temperature_max_unit(self) -> str | None:
        return self._ev_battery_temperature_max_unit

    @property
    def ev_driving_range(self) -> float | None:
        return self._ev_driving_range

    @ev_driving_range.setter
    def ev_driving_range(self, value: Any) -> None:
        self._ev_driving_range_value = value[0]
        self._ev_driving_range = value[0]
        if value[1] is not None:
            self._ev_driving_range_unit = value[1]

    @property
    def ev_driving_range_unit(self) -> str | None:
        return self._ev_driving_range_unit

    @property
    def ev_estimated_current_charge_duration(self) -> int | None:
        return self._ev_estimated_current_charge_duration

    @ev_estimated_current_charge_duration.setter
    def ev_estimated_current_charge_duration(self, value: Any) -> None:
        self._ev_estimated_current_charge_duration_value = value[0]
        self._ev_estimated_current_charge_duration = value[0]
        if value[1] is not None:
            self._ev_estimated_current_charge_duration_unit = value[1]

    @property
    def ev_estimated_fast_charge_duration(self) -> int | None:
        return self._ev_estimated_fast_charge_duration

    @ev_estimated_fast_charge_duration.setter
    def ev_estimated_fast_charge_duration(self, value: Any) -> None:
        self._ev_estimated_fast_charge_duration_value = value[0]
        self._ev_estimated_fast_charge_duration = value[0]
        if value[1] is not None:
            self._ev_estimated_fast_charge_duration_unit = value[1]

    @property
    def ev_estimated_portable_charge_duration(self) -> int | None:
        return self._ev_estimated_portable_charge_duration

    @ev_estimated_portable_charge_duration.setter
    def ev_estimated_portable_charge_duration(self, value: Any) -> None:
        self._ev_estimated_portable_charge_duration_value = value[0]
        self._ev_estimated_portable_charge_duration = value[0]
        if value[1] is not None:
            self._ev_estimated_portable_charge_duration_unit = value[1]

    @property
    def ev_estimated_station_charge_duration(self) -> int | None:
        return self._ev_estimated_station_charge_duration

    @ev_estimated_station_charge_duration.setter
    def ev_estimated_station_charge_duration(self, value: Any) -> None:
        self._ev_estimated_station_charge_duration_value = value[0]
        self._ev_estimated_station_charge_duration = value[0]
        if value[1] is not None:
            self._ev_estimated_station_charge_duration_unit = value[1]

    @property
    def ev_target_range_charge_AC(self) -> float | None:
        return self._ev_target_range_charge_AC

    @ev_target_range_charge_AC.setter
    def ev_target_range_charge_AC(self, value: Any) -> None:
        self._ev_target_range_charge_AC_value = value[0]
        self._ev_target_range_charge_AC = value[0]
        if value[1] is not None:
            self._ev_target_range_charge_AC_unit = value[1]

    @property
    def ev_target_range_charge_AC_unit(self) -> str | None:
        return self._ev_target_range_charge_AC_unit

    @property
    def ev_target_range_charge_DC(self) -> float | None:
        return self._ev_target_range_charge_DC

    @ev_target_range_charge_DC.setter
    def ev_target_range_charge_DC(self, value: Any) -> None:
        self._ev_target_range_charge_DC_value = value[0]
        self._ev_target_range_charge_DC = value[0]
        if value[1] is not None:
            self._ev_target_range_charge_DC_unit = value[1]

    @property
    def ev_target_range_charge_DC_unit(self) -> str | None:
        return self._ev_target_range_charge_DC_unit

    @property
    def ev_first_departure_climate_temperature(self) -> float | None:
        return self._ev_first_departure_climate_temperature

    @ev_first_departure_climate_temperature.setter
    def ev_first_departure_climate_temperature(self, value: Any) -> None:
        if isinstance(value, (tuple, list)):
            val = value[0]
            unit = value[1] if len(value) > 1 else None
        else:
            val = value
            unit = None
        self._ev_first_departure_climate_temperature_value = val
        try:
            self._ev_first_departure_climate_temperature = (
                float(val) if val is not None else None
            )
        except (ValueError, TypeError):
            self._ev_first_departure_climate_temperature = None
        if unit is not None:
            self._ev_first_departure_climate_temperature_unit = unit

    @property
    def ev_first_departure_climate_temperature_unit(self) -> str | None:
        return self._ev_first_departure_climate_temperature_unit

    @property
    def ev_second_departure_climate_temperature(self) -> float | None:
        return self._ev_second_departure_climate_temperature

    @ev_second_departure_climate_temperature.setter
    def ev_second_departure_climate_temperature(self, value: Any) -> None:
        if isinstance(value, (tuple, list)):
            val = value[0]
            unit = value[1] if len(value) > 1 else None
        else:
            val = value
            unit = None
        self._ev_second_departure_climate_temperature_value = val
        try:
            self._ev_second_departure_climate_temperature = (
                float(val) if val is not None else None
            )
        except (ValueError, TypeError):
            self._ev_second_departure_climate_temperature = None
        if unit is not None:
            self._ev_second_departure_climate_temperature_unit = unit

    @property
    def ev_second_departure_climate_temperature_unit(self) -> str | None:
        return self._ev_second_departure_climate_temperature_unit

    @property
    def fuel_driving_range(self) -> float | None:
        return self._fuel_driving_range

    @fuel_driving_range.setter
    def fuel_driving_range(self, value: Any) -> None:
        self._fuel_driving_range_value = value[0]
        self._fuel_driving_range = value[0]
        if value[1] is not None:
            self._fuel_driving_range_unit = value[1]
