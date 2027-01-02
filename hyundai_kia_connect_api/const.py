"""const.py"""

import base64
import datetime
from enum import Enum, IntEnum

DOMAIN: str = "hyundai_kia_connect_api"

BRAND_KIA = "Kia"
BRAND_HYUNDAI = "Hyundai"
BRAND_GENESIS = "Genesis"
BRANDS = {1: BRAND_KIA, 2: BRAND_HYUNDAI, 3: BRAND_GENESIS}

USER_AGENT_OK_HTTP: str = "okhttp/3.12.0"

EU_LEGACY_SPA_APPS: dict[str, tuple[str, str, bytes, str, str, int]] = {
    BRAND_KIA: (
        "fdc85c00-0a2f-4c64-bcb4-2cfb1500730a",
        "a2b8469b-30a3-4361-8e13-6fceea8fbe74",
        base64.b64decode(
            "wLTVxwidmH8CfJYBWSnHD6E0huk0ozdiuygB4hLkM5XCgzAL1Dk5sE36d/bx5PFMbZs="
        ),
        "APNS",
        "prd.eu-ccapi.kia.com",
        8080,
    ),
    BRAND_HYUNDAI: (
        "6d477c38-3ca4-4cf3-9557-2a1929a94654",
        "014d2225-8495-4735-812d-2616334fd15d",
        base64.b64decode(
            "RFtoRq/vDXJmRndoZaZQyfOot7OrIqGVFj96iY2WL3yyH5Z/pUvlUhqmCxD2t+D65SQ="
        ),
        "GCM",
        "prd.eu-ccapi.hyundai.com",
        8080,
    ),
    BRAND_GENESIS: (
        "3020afa2-30ff-412a-aa51-d28fbe901e10",
        "f11f2b86-e0e7-4851-90df-5600b01d8b70",
        base64.b64decode(
            "RFtoRq/vDXJmRndoZaZQyYo3/qFLtVReW8P7utRPcc0ZxOzOELm9mexvviBk/qqIp4A="
        ),
        "GCM",
        "prd-eu-ccapi.genesis.com",
        443,
    ),
}

GOOGLE = "google"
OPENSTREETMAP = "openstreetmap"
GEO_LOCATION_PROVIDERS = {1: OPENSTREETMAP, 2: GOOGLE}

REGION_EUROPE = "Europe"
REGION_CANADA = "Canada"
REGION_USA = "USA"
REGION_CHINA = "China"
REGION_AUSTRALIA = "Australia"
REGION_NZ = "New Zealand"
REGION_INDIA = "India"
REGION_BRAZIL = "Brazil"
REGION_EUROPE_CCI = "Europe (CCI/GSPA)"

REGIONS = {
    1: REGION_EUROPE,
    2: REGION_CANADA,
    3: REGION_USA,
    4: REGION_CHINA,
    5: REGION_AUSTRALIA,
    6: REGION_INDIA,
    7: REGION_NZ,
    8: REGION_BRAZIL,
    9: REGION_EUROPE_CCI,
}

LOGIN_TOKEN_LIFETIME = datetime.timedelta(hours=23)

# The CCI server starts rejecting the access token on the auth endpoints
# (measured on /auth/v1/pin, HTTP 401 code 9030) up to ~6 min before its
# exp (issue #1446), while the token-test endpoint still passes, so the
# CCS valid_until is pulled in by this margin to let
# check_and_refresh_token beat the rejection window.
CCI_TOKEN_REFRESH_MARGIN_SECONDS = 360
# Floor for the same rotation: a pathological TTL below the margin must
# not yield a past valid_until and spin the refresh loop.
CCI_TOKEN_ROTATION_FLOOR_SECONDS = 300
# Automatic password logins keep at least this distance from the last login.
# The server publishes no limit; a healthy session lasts 4 h (#1338).
CCI_MIN_LOGIN_INTERVAL_SECONDS = 3600

LENGTH_KILOMETERS = "km"
LENGTH_MILES = "mi"
DISTANCE_UNITS = {
    None: None,
    0: None,
    1: LENGTH_KILOMETERS,
    2: LENGTH_MILES,
    3: LENGTH_MILES,
}

# AverageFuelEconomy.Unit display label (CCS SDK FuelEconomyUnit enum; the
# app maps one enum for every powertrain, 1/5/8 are per-100km units).
FUEL_ECONOMY_UNITS = {
    None: None,
    0: "km/L",
    1: "L/100km",
    2: "MPG",
    3: "MPG (UK)",
    4: "km/kWh",
    5: "kWh/100km",
    6: "mi/kWh",
    7: "km/kg",
    8: "kg/100km",
    9: "MPGe",
}

TEMPERATURE_C = "°C"
TEMPERATURE_F = "°F"
TEMPERATURE_UNITS = {None: None, 0: TEMPERATURE_C, 1: TEMPERATURE_F}

PRESSURE_KPA = "kPa"
PRESSURE_BAR = "bar"
PRESSURE_PSI = "psi"


class PressureUnit(IntEnum):
    """Tire-pressure display unit (Chassis.Axle.Tire.PressureUnit, CCS2).

    The car's tire-pressure display unit is user-selectable (psi | kPa | bar);
    the enum maps to consecutive ints matching the car's selector order.
    """

    PSI = 0
    KPA = 1
    BAR = 2


# Model B (live-confirmed EU Santa Fe 2026): raw Pressure is in the car's
# display unit, and the scale depends on the unit:
#   bar (PressureUnit.BAR): raw 27 -> 2.7  (x0.1, 0.1-bar steps)
#   psi (PressureUnit.PSI): raw 38 -> 38   (x1, integer psi)
#   kPa (PressureUnit.KPA): raw 51 -> 255   (x5, 5-kPa steps) — live-confirmed.
PRESSURE_UNITS = {
    PressureUnit.PSI: PRESSURE_PSI,
    PressureUnit.KPA: PRESSURE_KPA,
    PressureUnit.BAR: PRESSURE_BAR,
}
# Raw Pressure -> display-value scale per PressureUnit (model B).
PRESSURE_SCALES = {
    PressureUnit.PSI: 1.0,
    PressureUnit.KPA: 5.0,
    PressureUnit.BAR: 0.1,
}

SEAT_STATUS = {
    None: None,
    0: "Off",
    1: "On",
    2: "Off",
    3: "Low Cool",
    4: "Medium Cool",
    5: "High Cool",
    6: "Low Heat",
    7: "Medium Heat",
    8: "High Heat",
}

HEAT_STATUS = {
    None: None,
    0: "Off",
    1: "Steering Wheel and Rear Window",
    2: "Rear Window",
    3: "Steering Wheel",
    # Seems to be the same as 1 but different region (EU):
    4: "Steering Wheel and Rear Window",
}


class ENGINE_TYPES(Enum):
    ICE = "ICE"
    EV = "EV"
    PHEV = "PHEV"
    HEV = "HEV"


# Vehicle-list "type" codes; codes not listed leave engine_type as None.
ENGINE_TYPES_BY_VEHICLE_TYPE = {
    "GN": ENGINE_TYPES.ICE,
    "EV": ENGINE_TYPES.EV,
    "PHEV": ENGINE_TYPES.PHEV,
    "PE": ENGINE_TYPES.PHEV,
    "HV": ENGINE_TYPES.HEV,
}


class VEHICLE_LOCK_ACTION(Enum):
    LOCK = "close"
    UNLOCK = "open"


class CHARGE_PORT_ACTION(Enum):
    CLOSE = "close"
    OPEN = "open"


class LAMP_MODE(Enum):
    ALL_OFF = "all-off"


class ORDER_STATUS(Enum):
    # pending (waiting for response from vehicle)
    PENDING = "PENDING"
    # order executed by vehicle and response returned
    SUCCESS = "SUCCESS"
    # order refused by vehicle and response returned
    FAILED = "FAILED"
    # no response received from vehicle.
    # no way to know if the order was executed, but most likely not
    TIMEOUT = "TIMEOUT"
    # Used when we don't know the status of the order
    UNKNOWN = "UNKNOWN"


class WINDOW_STATE(IntEnum):
    CLOSED = 0
    OPEN = 1
    VENTILATION = 2


class CONNECTOR_FASTENING_STATE(IntEnum):
    DISCONNECTED = 0
    CONNECTED = 1
    # The app SDK maps 0/1/2 (2 = Connected); state 2 has never shown up in
    # a capture, so it stays outside the enum until named from one. An
    # unreported or out-of-range value holds as None.


class CHARGING_CONNECTOR_LOCK_STATE(IntEnum):
    IDLE = 0
    UNLOCKED = 1
    LOCKED = 2
    RELEASING = 3
    LOCKING = 4
    RELEASED = 5
    # PV5 GSPA live semantics (kia_uvo#2069): 0 = idle, no cable;
    # 1 = unlocked (cable state unknown); 3/4 transitional; 5 = released.


class SEAT_LOCATION(str, Enum):
    """Driver seat location (GSPA drvSeatLoc wire values)."""

    LEFT = "L"
    RIGHT = "R"


SEAT_LOCATIONS = {loc.value: loc for loc in SEAT_LOCATION}


class VALET_MODE_ACTION(Enum):
    ACTIVATE = "activate"
    DEACTIVATE = "deactivate"


class OTP_NOTIFY_TYPE(Enum):
    EMAIL = "EMAIL"
    SMS = "SMS"


# Push reconnect backoff timing (capped exponential; overridable in tests).
MQTT_PUSH_RECONNECT_INITIAL_DELAY: float = 5.0
MQTT_PUSH_RECONNECT_MAX_DELAY: float = 300.0
# How long a reconnect attempt waits for the broker's CONNACK.
MQTT_PUSH_CONNECT_TIMEOUT: float = 15.0


class MQTT_PUSH_CONNECTION_STATE(str, Enum):
    """Push broker connection state (push contract wire values)."""

    ONLINE = "ONLINE"
    OFFLINE = "OFFLINE"
    UNKNOWN = "UNKNOWN"


class DRIVING_INSIGHT_FEATURE(str, Enum):
    """Driving Insight /vehicle/{vin} supportedFeatures wire values."""

    TIRE_PRESSURE = "TIRE_PRESSURE"
    TRIPS = "TRIPS"
