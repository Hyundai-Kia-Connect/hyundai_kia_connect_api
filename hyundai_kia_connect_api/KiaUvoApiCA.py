"""KiaUvoApiCA.py"""

import base64
import datetime as dt
import json
import logging
import platform
import ssl
import time
import uuid
from typing import Any, cast
from zoneinfo import ZoneInfo

import certifi
import requests
from requests.adapters import DEFAULT_POOLBLOCK, DEFAULT_POOLSIZE, HTTPAdapter
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.poolmanager import PoolManager, ProxyManager
from urllib3.util.ssl_ import create_urllib3_context

# Try to fix hyundai/cloudflare
from .ApiImpl import (
    ApiImpl,
    ApiImplSession,
    ClimateRequestOptions,
    OTPRequest,
    ScheduleChargingClimateRequestOptions,
    _fill_schedule_options_from_vehicle,
    _guard_schedule_temperature,
    _schedule_charging_scopes,
    _vehicle_temperature_unit,
)
from .const import (
    BRAND_GENESIS,
    BRAND_HYUNDAI,
    BRAND_KIA,
    BRANDS,
    DISTANCE_UNITS,
    DOMAIN,
    ENGINE_TYPES,
    ORDER_STATUS,
    OTP_NOTIFY_TYPE,
    SEAT_STATUS,
    TEMPERATURE_UNITS,
    VEHICLE_LOCK_ACTION,
)
from .exceptions import (
    APIError,
    AuthenticationBlockedError,
    AuthenticationError,
    AuthenticationInvalidCredentialsError,
    AuthenticationTokenExpiredError,
    InvalidAPIResponseError,
    RequestTimeoutError,
    SafetyAcknowledgmentError,
    UnsupportedControlError,
)
from .svm import (
    SVMDetails,
    _parse_bool,
    _parse_door_open,
    _parse_float_list,
    _parse_image_sizes,
    parse_svm_timestamp,
    redact_svm_metadata,
    svm_is_fresh,
)
from .Token import Token
from .utils import (
    detect_timezone_for_date,
    float_or_none,
    get_child_value,
    get_hex_temp_into_index,
    get_index_into_hex_temp,
    int_or_none,
    normalize_battery_soc,
    offset_from_tz,
    parse_datetime,
    raise_for_http_status,
)
from .Vehicle import DailyDrivingStats, Vehicle

_LOGGER = logging.getLogger(__name__)


CA_TIMEZONES = [
    ZoneInfo(f"Canada/{zone}")
    for zone in [
        "Newfoundland",
        "Atlantic",
        "Eastern",
        "Central",
        "Mountain",
        "Pacific",
    ]
]


def _reservation_time(value: Any) -> dt.time | None:
    """{"time": "%I%M", "timeSection": 0 am / 1 pm}; "0000" is the never-set value."""
    raw = str(get_child_value(value, "time") or "")
    if len(raw) != 4 or not raw.isdigit() or raw == "0000":
        return None
    hour, minute = int(raw[:2]), int(raw[2:])
    if not 1 <= hour <= 12 or minute > 59:
        return None
    pm = get_child_value(value, "timeSection") == 1
    return dt.time(hour % 12 + (12 if pm else 0), minute)


def _reservation_time_body(value: dt.time) -> dict[str, Any]:
    return {
        "time": value.strftime("%I%M"),
        "timeSection": 1 if value >= dt.time(12, 0) else 0,
    }


def _parse_svm_location(location: dict[str, Any]) -> SVMDetails | None:
    """Parse one ``result.svmLocations`` entry; None when it carries no image.

    rfc/lastmcrsvm returns the captures the server stores for the vehicle:
    ``svmImage`` (base64 JPEG panorama), ``utcTime`` and the ``imageSize``
    array (panorama followed by each camera segment's width). The other
    metadata blocks (coord, doorOpen, ...) are parsed when present and left
    None when the CA backend does not send them.
    """
    image_b64 = location.get("svmImage")
    if not isinstance(image_b64, str) or not image_b64:
        return None
    try:
        image_bytes = base64.b64decode(image_b64)
    except (ValueError, TypeError):
        return None
    if not image_bytes:
        return None

    captured_at_raw = location.get("utcTime")
    image_size, image_sizes = _parse_image_sizes(location.get("imageSize"))

    return SVMDetails(
        image_bytes=image_bytes,
        captured_at=parse_svm_timestamp(captured_at_raw),
        captured_at_raw=None if captured_at_raw is None else str(captured_at_raw),
        latitude=float_or_none(get_child_value(location, "coord.lat")),
        longitude=float_or_none(get_child_value(location, "coord.lon")),
        heading=int_or_none(get_child_value(location, "head")),
        speed=(
            float_or_none(get_child_value(location, "speed.value")),
            get_child_value(location, "speed.unit"),
        ),
        door_open=_parse_door_open(location.get("doorOpen")),
        trunk_open=_parse_bool(location.get("trunkOpen")),
        image_size=image_size,
        image_sizes=image_sizes,
        valid_angle_of_view=_parse_float_list(location.get("validAngleofView")),
        # Keep the full entry for advanced consumers, with the base64 image
        # redacted so the bytes are not held twice; coordinates are preserved
        # (the typed fields above already carry them).
        raw_metadata=redact_svm_metadata(location, gps=False),
    )


def _profile_has_feature(profile: dict[str, Any], feature_name: str) -> bool:
    """True when the profile's feature list (featuresModel) names the feature."""
    categories = get_child_value(profile, "featuresModel.features") or []
    for category in categories:
        if not isinstance(category, dict):
            continue
        for feature in category.get("features") or []:
            if isinstance(feature, dict) and feature.get("featureName") == feature_name:
                return True
    return False


def parse_svm_response(response: dict[str, Any]) -> SVMDetails:
    """Parse a rfc/lastmcrsvm response into SVMDetails for the newest capture.

    The server lists captures newest first; the newest entry that parses a
    timestamp wins, and when no entry carries one the server order decides.
    Entries without a decodable image are skipped.

    Raises:
        APIError: when the response holds no capture with an image.
    """
    locations = get_child_value(response, "result.svmLocations") or []
    parsed = [
        details
        for location in locations
        if isinstance(location, dict)
        and (details := _parse_svm_location(location)) is not None
    ]
    if not parsed:
        raise APIError("No SVM captures available for this vehicle")

    newest = parsed[0]
    for details in parsed[1:]:
        if details.captured_at is not None and (
            newest.captured_at is None or details.captured_at > newest.captured_at
        ):
            newest = details
    return newest


def create_session_ticket_context() -> ssl.SSLContext:
    """An SSL context with TLS session tickets enabled.

    Cloudflare in front of the CA endpoints fingerprints the TLS ClientHello.
    urllib3 sets OP_NO_TICKET on the contexts it builds by default; with
    Python 3.14 / OpenSSL 3.5 (Home Assistant 2026.10) that ClientHello is
    classified as a bot and v2/login answers 403 with an HTML block page.
    This context keeps tickets enabled and is let through.

    OpenSSL 3.5+ also offers a hybrid post-quantum X25519MLKEM768 key share
    in that ClientHello by default, which Cloudflare scores as a bot even
    with tickets enabled (Hyundai-Kia-Connect/kia_uvo#2119); on
    those builds the key exchange groups are pinned to X25519. Python 3.15
    exposes that as set_groups; 3.14 does the same through set_ecdh_curve,
    which OpenSSL applies to the TLS 1.3 group list as well.
    """
    context = create_urllib3_context()
    context.options &= ~ssl.OP_NO_TICKET
    if ssl.OPENSSL_VERSION_INFO >= (3, 5):
        if hasattr(context, "set_groups"):
            context.set_groups("X25519")
        else:
            context.set_ecdh_curve("X25519")
    return context


class _SessionTicketConnection(HTTPSConnection):
    """An HTTPSConnection that builds its SSL context fresh per connection.

    urllib3 mutates context.verify_mode before every handshake. Environments
    that inject pyOpenSSL >= 26.2 into urllib3 reject mutating a context that
    already created a connection (urllib3 #5107), so a pool-shared context
    fails on the second connection onwards. A fresh context per connection
    sidesteps that in both injected and plain setups.
    """

    def connect(self) -> None:
        self.ssl_context = create_session_ticket_context()
        super().connect()


class _SessionTicketConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _SessionTicketConnection


class _SessionTicketPoolManager(PoolManager):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pool_classes_by_scheme = {
            "http": HTTPConnectionPool,
            "https": _SessionTicketConnectionPool,
        }


class _SessionTicketProxyManager(ProxyManager):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pool_classes_by_scheme = {
            "http": HTTPConnectionPool,
            "https": _SessionTicketConnectionPool,
        }


class SessionTicketAdapter(HTTPAdapter):
    """An HTTPAdapter mounting pools whose connections enable TLS session
    tickets (see _SessionTicketConnection for why)."""

    def init_poolmanager(
        self,
        connections: int = DEFAULT_POOLSIZE,
        maxsize: int = DEFAULT_POOLSIZE,
        block: bool = DEFAULT_POOLBLOCK,
        **kwargs: Any,
    ) -> None:
        kwargs["ca_certs"] = certifi.where()
        self.poolmanager = _SessionTicketPoolManager(
            num_pools=connections,
            maxsize=maxsize,
            block=block,
            **kwargs,
        )

    def proxy_manager_for(self, proxy: str, **kwargs: Any) -> Any:
        if proxy in self.proxy_manager:
            return self.proxy_manager[proxy]
        if proxy.lower().startswith("socks"):
            return super().proxy_manager_for(proxy, **kwargs)
        manager = self.proxy_manager[proxy] = _SessionTicketProxyManager(
            proxy,
            proxy_headers=self.proxy_headers(proxy),
            num_pools=DEFAULT_POOLSIZE,
            maxsize=DEFAULT_POOLSIZE,
            block=DEFAULT_POOLBLOCK,
            **kwargs,
        )
        return manager


class RetrySession(ApiImplSession):
    """Retries connection errors, plus read timeouts for replay-safe calls.

    A read timeout means the server may already have the request, so other
    POSTs re-raise instead of repeating a possibly-applied command (#1699).
    """

    def __init__(self, max_retries: int = 3, delay: int = 2, backoff: int = 2) -> None:
        super().__init__()
        self.mount("https://", SessionTicketAdapter())
        self.max_retries = max_retries
        self.delay = delay
        self.backoff = backoff

    def get(self, url: str | bytes, **kwargs: Any) -> requests.Response:
        return self._request_with_retry("GET", url, replay_safe=True, **kwargs)

    def post(
        self, url: str | bytes, data: Any = None, json: Any = None, **kwargs: Any
    ) -> requests.Response:
        replay_safe: bool = kwargs.pop("replay_safe", False)
        return self._request_with_retry(
            "POST", url, replay_safe=replay_safe, data=data, json=json, **kwargs
        )

    def _request_with_retry(
        self, method: str, url: str | bytes, replay_safe: bool, **kwargs: Any
    ) -> requests.Response:
        attempt = 0
        current_delay = self.delay
        last_exception: Exception

        while attempt < self.max_retries:
            try:
                _LOGGER.debug(f"{DOMAIN} - Try to request {attempt + 1}")
                response = super().request(method, url, **kwargs)

                return response
            except requests.exceptions.ConnectionError as e:
                _LOGGER.debug(
                    f"{DOMAIN} - Attempt {attempt + 1}: Connection error ({e}), retrying..."
                )
                last_exception = e
                time.sleep(current_delay)
                current_delay *= self.backoff
                attempt += 1
            except RequestTimeoutError as e:
                if not replay_safe:
                    raise
                _LOGGER.debug(
                    f"{DOMAIN} - Attempt {attempt + 1}: Timeout ({e}), retrying..."
                )
                last_exception = e
                time.sleep(current_delay)
                current_delay *= self.backoff
                attempt += 1
            except requests.exceptions.RequestException as e:
                _LOGGER.debug(
                    f"{DOMAIN} - {method} Other exception not connection reset {attempt + 1}: Connection error ({e})"
                )
                raise

        raise last_exception


# EVs whose climate body is remoteControl: they reject hvacInfo with 15109
# (Hyundai-Kia-Connect/kia_uvo#2110). Matched on the model without spaces.
_CA_REMOTE_CONTROL_CLIMATE_MODELS = frozenset({"EV5", "EV9", "IONIQ9"})


_CA_APP_HEADERS: dict[str, str | None] = {
    # App-shaped profile, myHyundai CA 2.0.47 HACCRequestHeader (Hyundai-Kia-Connect/kia_uvo#2054)
    "User-Agent": "okhttp/4.12.0",
    "Accept-Encoding": "gzip, deflate",
    "Content-Type": "application/json;charset=UTF-8",
    "from": "SPA",
    "brand": "H",
    "offset": "-5",
    "language": "0",
    "client_id": "HATAHSPACA0232141ED9722C67715A0B",
    "client_secret": "CLISCR01AHSPA",
}

_CA_PORTAL_HEADERS: dict[str, str | None] = {
    # Web-portal profile, kiaconnect.ca — proven since 3.21; kiaconnect rejects SPA-shaped v2/login (7404)
    "User-Agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-CA,en-US;q=0.8,en;q=0.5,fr;q=0.3",
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "Content-Type": "application/json;charset=UTF-8",
    "from": "CWP",
    "offset": "-5",
    "language": "0",
    "Connection": "keep-alive",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "Priority": "u=0",
    "Pragma": "no-cache",
    "Cache-Control": "no-cache",
    "client_id": "HATAHSPACA0232141ED9722C67715A0B",
    "client_secret": "CLISCR01AHSPA",
}

_CA_APP_HEADERS_G: dict[str, str | None] = {
    # Genesis CA app (stationdm.hca hca/network/repo/net/c.java): SPA, brand G, own client keys
    "brand": "G",
    "client_id": "HATAGSPACA0232141ED9722C67715A0B",
    "client_secret": "CLISCR01AGSPA",
}


class KiaUvoApiCA(ApiImpl):
    """KiaUvoApiCA"""

    temperature_range_c_old = tuple(x * 0.5 for x in range(32, 64))
    temperature_range_c_new = tuple(x * 0.5 for x in range(28, 64))
    temperature_range_model_year = 2020
    _SVM_POLL_INTERVAL_SECONDS = 15
    _SVM_POLL_TIMEOUT_SECONDS = 120
    _SVM_INITIAL_WAIT_SECONDS = 15

    def __init__(self, region: int, brand: int, language: str) -> None:
        self.LANGUAGE: str = language
        self.brand = brand
        if BRANDS[brand] == BRAND_KIA:
            self.BASE_URL: str = "kiaconnect.ca"
        elif BRANDS[brand] == BRAND_HYUNDAI:
            self.BASE_URL = "mybluelink.ca"
        elif BRANDS[brand] == BRAND_GENESIS:
            self.BASE_URL = "genesisconnect.ca"

        self.API_URL: str = "https://" + self.BASE_URL + "/tods/api/"
        self._sessions: RetrySession | None = None
        # Cached device_id. Seeded from the persisted Token by refresh_access_token
        # (so re-login reuses it), or computed once from MAC+hostname on first login.
        self._device_id: str | None = None
        # G3 EVs that rejected the remoteControl climate body and accepted hvacInfo.
        self._hvac_info_climate_ids: set[str] = set()

    @property
    def API_HEADERS(self) -> dict[str, str | None]:
        """App profile per brand with a fresh offset (Hyundai-Kia-Connect/kia_uvo#2054); Kia keeps the proven web-portal shape."""
        if BRANDS[self.brand] == BRAND_GENESIS:
            headers = dict(_CA_APP_HEADERS)
            headers.update(_CA_APP_HEADERS_G)
            headers["offset"] = offset_from_tz()
            return headers
        if BRANDS[self.brand] != BRAND_HYUNDAI:
            headers = dict(_CA_PORTAL_HEADERS)
            headers["Origin"] = f"https://{self.BASE_URL}"
            headers["Referer"] = f"https://{self.BASE_URL}/login"
            return headers
        headers = dict(_CA_APP_HEADERS)
        headers["offset"] = offset_from_tz()
        return headers

    def _get_device_id(self) -> str:
        """Return a stable device ID, persisted across re-logins.

        Reuse the cached device_id if set (seeded from the persisted Token by
        refresh_access_token, or computed on first login). Otherwise derive it
        deterministically from MAC+hostname (uuid5) and cache it. Caching means
        a Docker restart with a changed MAC/hostname no longer produces a new
        device_id the server does not recognize (Hyundai-Kia-Connect/kia_uvo#1715).
        """
        if self._device_id is None:
            device_uuid = uuid.uuid5(
                uuid.NAMESPACE_DNS, f"{uuid.getnode():x}-{platform.node() or ''}"
            )
            self._device_id = base64.b64encode(device_uuid.hex.encode()).decode()
        return self._device_id

    @property
    def sessions(self) -> RetrySession:
        if not self._sessions:
            self._sessions = RetrySession(max_retries=4, delay=2, backoff=2)
        return self._sessions

    def _check_response_for_errors(self, response: dict[str, Any]) -> None:
        """Checks for errors in the API response.

        If an error is found, an exception is raised.
        A null responseHeader passes through unchecked; a missing one raises.
        retCode known values:
        - S: success
        - F: failure
        resCode / resMsg known values:
        - 0000: no error
        - 7110: OTP Required (MFA verification needed)
        - 7312: PIN mismatch (verify-PIN, #1565)
        - 7313: PIN token expired (verify-PIN, #1565)
        - 7314: PIN authentication failed (verify-PIN, #1565)
        - 7316: PIN locked (verify-PIN; reset on the vehicle or web)
        - 7401: Wrong credential
        - 7402 / 7530 / 7531 / 7532: Account Locked Out
        - 7403: Authentication expired
        - 7404 / 7435: Wrong username/password / account does not exist
        - 7445: Request could not be processed
        - 7549: Portal login captcha challenge required (
          Hyundai-Kia-Connect/kia_uvo#2025)
        - 7602: Access token deleted
        - 7603: Incorrect password
        - 7710: Device ID is not valid

        :param response: the API's JSON response
        """

        error_code_mapping = {
            "7401": AuthenticationInvalidCredentialsError,  # Wrong credential
            "7404": AuthenticationInvalidCredentialsError,
            "7435": AuthenticationInvalidCredentialsError,  # Account does not exist
            "7603": AuthenticationInvalidCredentialsError,  # Incorrect password
            "7312": AuthenticationInvalidCredentialsError,  # PIN mismatch
            "7314": AuthenticationInvalidCredentialsError,  # PIN auth failed
            "7313": AuthenticationTokenExpiredError,  # PIN token expired
            "7316": AuthenticationBlockedError,  # PIN locked
            "7402": AuthenticationBlockedError,  # Account locked out (7530-7532)
            "7530": AuthenticationBlockedError,
            "7531": AuthenticationBlockedError,
            "7532": AuthenticationBlockedError,
            "7403": AuthenticationTokenExpiredError,  # Expired - triggers re-login
            "7602": AuthenticationTokenExpiredError,  # Access token deleted
            "7549": AuthenticationError,  # Portal login captcha challenge
            "15109": UnsupportedControlError,  # Command body rejected for the vehicle
        }
        if response.get("responseHeader") is None and "responseHeader" in response:
            return
        response_code = response.get("responseHeader", {}).get("responseCode")
        if response_code is None:
            raise APIError(f"Unexpected response shape: {response}")
        if response_code == 1:
            error = response.get("error")
            if not isinstance(error, dict):
                raise APIError(f"Unexpected error response shape: {response}")
            error_code = error.get("errorCode")
            # Don't raise error for 7110 - it's handled in login method
            if error_code == "7110":
                return
            if error_code in error_code_mapping:
                raise error_code_mapping[error_code](error.get("errorDesc", error_code))
            raise APIError(
                f"Server returned: '{error.get('errorDesc', error.get('errorCode', 'unknown'))}'"
            )

    def login(
        self,
        username: str,
        password: str,
        pin: str | None = None,
    ) -> Token | OTPRequest:
        # Sign In with Email and Password and Get Authorization Code
        url = self.API_URL + "v2/login"
        data = {"loginId": username, "password": password}
        headers = self.API_HEADERS.copy()
        headers.pop("accessToken", None)

        # Use deterministic device ID based on MAC address to avoid OTP triggers
        device_id = self._get_device_id()
        _LOGGER.debug(f"{DOMAIN} - Using deterministic device ID")

        headers["Deviceid"] = device_id
        response = self.sessions.post(url, json=data, headers=headers)
        try:
            response_json = response.json()
        except ValueError as err:
            raise APIError(
                f"Login returned a non-JSON response (HTTP {response.status_code}, "
                f"server={response.headers.get('server')}, "
                f"cf-ray={response.headers.get('cf-ray')}): {response.text[:200]!r}"
            ) from err

        # Check if OTP is required (error code 7110)
        if (
            response_json["responseHeader"]["responseCode"] == 1
            and response_json.get("error", {}).get("errorCode") == "7110"
        ):
            _LOGGER.info(f"{DOMAIN} - OTP verification required for new device")

            # Call mfa/selverifmeth to get userInfoUuid and available methods
            selverifmeth_url = self.API_URL + "mfa/selverifmeth"
            selverifmeth_headers = self.API_HEADERS.copy()
            selverifmeth_headers.pop("accessToken", None)
            selverifmeth_headers["Deviceid"] = self._get_device_id()
            selverifmeth_data = {"mfaApiCode": "0107", "userAccount": username}

            selverifmeth_response = self.sessions.post(
                selverifmeth_url, json=selverifmeth_data, headers=selverifmeth_headers
            )
            _LOGGER.debug(
                f"{DOMAIN} - Select Verification Method Response {selverifmeth_response.text}"
            )
            selverifmeth_json = selverifmeth_response.json()

            # Check for errors
            if selverifmeth_json.get("responseHeader", {}).get("responseCode") != 0:
                error_desc = selverifmeth_json.get("error", {}).get(
                    "errorDesc", "Unknown error"
                )
                raise APIError(f"Failed to get verification methods: {error_desc}")

            # Extract userInfoUuid and emailList
            result = selverifmeth_json.get("result", {})
            user_info_uuid = result.get("userInfoUuid")
            email_list = result.get("emailList", [])
            phone = result.get("userPhone")

            return OTPRequest(
                request_id=user_info_uuid,
                otp_key=None,
                has_email=True,
                has_sms=bool(phone),
                email=email_list[0] if email_list else username,
                sms=phone,
            )

        # Check for other errors
        self._check_response_for_errors(response_json)

        # Normal login successful
        response_data = response_json["result"]["token"]
        token_expire_in = int(response_data["expireIn"]) - 60
        access_token = response_data["accessToken"]
        refresh_token = response_data["refreshToken"]

        valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=token_expire_in)

        return Token(
            username=username,
            password=password,
            access_token=access_token,
            refresh_token=refresh_token,
            device_id=self._get_device_id(),
            valid_until=valid_until,
            pin=pin,
        )

    def refresh_access_token(self, token: Token) -> Token | OTPRequest:
        """Refresh via gtothbyrftkn (Hyundai; SPA host) or re-login (Kia/Genesis, the proven pre-#1496 path).

        The Hyundai app refreshes with POST gtothbyrftkn (refresh token in the
        body, SPA headers, no accessToken); CWP carries the 7549 captcha
        challenge (Hyundai-Kia-Connect/kia_uvo#2025). Failure falls back to
        re-login, carrying the persisted device_id (
        Hyundai-Kia-Connect/kia_uvo#1715). kiaconnect.ca rejects SPA-shaped
        v2/login (7404), so Kia/Genesis re-login instead: the pre-#1496
        behavior without the 7602 freeze.
        """
        if token.device_id:
            self._device_id = token.device_id
        if BRANDS[self.brand] == BRAND_KIA:
            # kiaconnect.ca rejects SPA-shaped v2/login (7404, measured); the app logs in via
            # Kia-Account OAuth, so the portal profile mints through a full re-login (pre-#1496)
            return self.login(
                username=token.username, password=token.password, pin=token.pin
            )
        if token.refresh_token:
            url = self.API_URL + "gtothbyrftkn"
            data = {"refTokenData": token.refresh_token}
            headers = self.API_HEADERS.copy()
            headers.pop("accessToken", None)
            headers["Deviceid"] = self._get_device_id()
            try:
                response = self.sessions.post(url, json=data, headers=headers)
                response_json = response.json()
                if response_json["responseHeader"]["responseCode"] == 0:
                    response_data = response_json["result"]
                    token_expire_in = int(response_data["expireIn"]) - 60
                    valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(
                        seconds=token_expire_in
                    )
                    return Token(
                        username=token.username,
                        password=token.password,
                        access_token=response_data["accessToken"],
                        refresh_token=response_data["refreshToken"],
                        device_id=self._get_device_id(),
                        valid_until=valid_until,
                        pin=token.pin,
                    )
                _LOGGER.debug(f"{DOMAIN} - Refresh rejected: {response_json}")
            except Exception:
                _LOGGER.debug(
                    f"{DOMAIN} - Refresh request failed; falling back to login"
                )

        return self.login(
            username=token.username, password=token.password, pin=token.pin
        )

    def send_otp(self, otp_request: OTPRequest, notify_type: OTP_NOTIFY_TYPE) -> None:
        """Sends OTP to the user via selected destination"""
        url = self.API_URL + "mfa/sendotp"
        headers = self.API_HEADERS.copy()
        headers["Deviceid"] = self._get_device_id()
        if notify_type == OTP_NOTIFY_TYPE.EMAIL:
            data = {
                "otpMethod": "E",
                "mfaApiCode": "0107",
                "userAccount": otp_request.email,
                "userPhone": "",
                "userInfoUuid": otp_request.request_id,
            }
        elif notify_type == OTP_NOTIFY_TYPE.SMS:
            data = {
                "otpMethod": "S",
                "mfaApiCode": "0107",
                "userAccount": otp_request.email,
                "userPhone": otp_request.sms,
                "userInfoUuid": otp_request.request_id,
            }
        else:  # Should never happen due to enum, but just in case
            raise ValueError("Invalid notify type")

        response = self.sessions.post(url, headers=headers, json=data)
        _LOGGER.debug(f"{DOMAIN} - Send OTP Response {response.text}")
        response_json = response.json()

        if response_json["responseHeader"]["responseCode"] != 0:
            error_desc = response_json.get("error", {}).get(
                "errorDesc", "Unknown error"
            )
            raise APIError(f"Failed to send OTP: {error_desc}")

        otp_key = response_json["result"]["otpKey"]
        otp_request.otp_key = otp_key

    def verify_otp_and_complete_login(
        self,
        username: str,
        password: str,
        otp_code: str,
        otp_request: OTPRequest,
        pin: str | None = None,
    ) -> Token:
        """Confirms OTP code sent to the user and completes login"""
        url = self.API_URL + "mfa/validateotp"
        headers = self.API_HEADERS.copy()
        headers["Deviceid"] = self._get_device_id()
        data = {
            "otpNo": otp_code,
            "userAccount": username,
            "otpKey": otp_request.otp_key,
            "mfaApiCode": "0107",
        }

        response = self.sessions.post(url, headers=headers, json=data)
        _LOGGER.debug(f"{DOMAIN} - Verify OTP Response {response.text}")
        response_json = response.json()

        if response_json["responseHeader"]["responseCode"] != 0:
            error_desc = response_json.get("error", {}).get(
                "errorDesc", "Invalid OTP code"
            )
            raise AuthenticationError(f"OTP verification failed: {error_desc}")

        if not response_json["result"].get("verifiedOtp", False):
            raise AuthenticationError("OTP verification failed")

        otp_validation_key = response_json["result"]["otpValidationKey"]

        # Call mfa/genmfatkn to get the access token and refresh token
        genmfatkn_url = self.API_URL + "mfa/genmfatkn"
        genmfatkn_headers = self.API_HEADERS.copy()
        genmfatkn_headers["Deviceid"] = self._get_device_id()
        genmfatkn_data = {
            "userAccount": username,
            "otpEmail": otp_request.email,
            "mfaApiCode": "0107",
            "otpValidationKey": otp_validation_key,
            "mfaYn": "Y",
        }

        genmfatkn_response = self.sessions.post(
            genmfatkn_url, json=genmfatkn_data, headers=genmfatkn_headers
        )
        genmfatkn_json = genmfatkn_response.json()

        if genmfatkn_json["responseHeader"]["responseCode"] != 0:
            error_desc = genmfatkn_json.get("error", {}).get(
                "errorDesc", "Token generation failed"
            )
            raise AuthenticationError(f"Failed to generate token: {error_desc}")

        token_data = genmfatkn_json["result"]["token"]
        token_expire_in = int(token_data["expireIn"]) - 60
        access_token = token_data["accessToken"]
        refresh_token = token_data["refreshToken"]

        valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=token_expire_in)

        return Token(
            username=username,
            password=password,
            access_token=access_token,
            refresh_token=refresh_token,
            device_id=self._get_device_id(),
            valid_until=valid_until,
            pin=pin,
        )

    def test_token(self, token: Token) -> bool:
        # Use "get vehicle list" to test the token and keep it alive
        # Calling this endpoint every 5 minutes prevents the accessToken from expiring
        url = self.API_URL + "vhcllst"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        response = self.sessions.post(url, headers=headers)
        _LOGGER.debug(f"{DOMAIN} - Test Token Response {response.text}")
        response = response.json()
        # 7403/7602: token expired/deleted. 7606: CA binds the access token to
        # the IP that issued it, and rejects it outright if the caller's IP has
        # since changed (e.g. an ISP lease renewal around a nightly HA restart)
        # rather than expiring it normally. Treating 7606 as valid left
        # check_and_refresh_token() reusing the stale token, which then failed
        # again in get_vehicles() as an unhandled APIError (Hyundai-Kia-Connect/kia_uvo#1715).
        token_errors = ["7403", "7602", "7606"]
        return not (
            response["responseHeader"]["responseCode"] == 1
            and response["error"]["errorCode"] in token_errors
        )

    def get_vehicles(self, token: Token) -> list[Vehicle]:
        url = self.API_URL + "vhcllst"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        response = self.sessions.post(url, headers=headers)
        _LOGGER.debug(f"{DOMAIN} - Get Vehicles Response {response.text}")
        response = response.json()

        # Check for errors (including 7602 - access token deleted)
        self._check_response_for_errors(response)

        result = []
        for entry in response["result"]["vehicles"]:
            entry_engine_type = None
            if entry["fuelKindCode"] == "G":
                entry_engine_type = ENGINE_TYPES.ICE
            elif entry["fuelKindCode"] == "E":
                entry_engine_type = ENGINE_TYPES.EV
            elif entry["fuelKindCode"] == "P":
                entry_engine_type = ENGINE_TYPES.PHEV
            vehicle: Vehicle = Vehicle(
                id=entry["vehicleId"],
                name=entry["nickName"],
                model=entry.get("modelName"),
                year=int(entry.get("modelYear", 1900)),
                VIN=entry["vin"],
                engine_type=entry_engine_type,
                timezone=self.data_timezone,
                dtc_count=entry["dtcCount"],
                generation=entry.get("genType"),
            )
            vehicle.supports.window_control = False
            vehicle.supports.valet_mode = False
            vehicle.supports.svm = False
            result.append(vehicle)
        return result

    def update_vehicle_with_cached_state(self, token: Token, vehicle: Vehicle) -> None:
        state = self._get_cached_vehicle_state(token, vehicle)
        self._update_vehicle_properties_base(vehicle, state)

        # Service Status Call
        service = self._get_next_service(token, vehicle)

        # Get location if the car has moved since last call, or if no location
        # is known yet: coordinates live only in the in-memory Vehicle object,
        # so after a restart/reload a parked car would otherwise never get a
        # location fetch and the location sensors stay unavailable until the
        # car physically moves (Hyundai-Kia-Connect/kia_uvo#1844). The
        # unknown-location fetch is bounded to one attempt per session (the
        # flag is in-memory like the coordinates) so a persistently failing
        # Find-My-Car response cannot re-run on every poll.
        if vehicle.odometer:
            if vehicle.odometer < get_child_value(service, "currentOdometer") or (
                vehicle.location_latitude is None
                and not vehicle._location_fetch_attempted
            ):
                if vehicle.location_latitude is None:
                    vehicle._location_fetch_attempted = True
                location = self._get_location(token, vehicle)
                self._update_vehicle_properties_location(vehicle, location)
        else:
            location = self._get_location(token, vehicle)
            self._update_vehicle_properties_location(vehicle, location)

        # Update service after the fact so we still have the old odometer
        # reading available for above.
        self._update_vehicle_properties_service(vehicle, service)
        self._update_maintenance_report(token, vehicle)
        if vehicle.engine_type == ENGINE_TYPES.EV:
            charge = self._get_charge_limits(token, vehicle)
            self._update_vehicle_properties_charge(vehicle, charge)
            self._update_vehicle_properties_trip_details(token, vehicle)
            self._update_charge_schedule(token, vehicle)
            self._update_hvac_schedule(token, vehicle)

    def force_refresh_vehicle_state(self, token: Token, vehicle: Vehicle) -> None:
        state = self._get_forced_vehicle_state(token, vehicle)

        # lastStatusDate uses one of the Canadian timezones configured through
        # the car entertainment system.
        last_updated_at = parse_datetime(
            get_child_value(state, "status.lastStatusDate"), dt.UTC
        )
        ref_date = dt.datetime.now(tz=dt.UTC)
        if last_updated_at is None:
            _LOGGER.debug(f"{DOMAIN} - no lastStatusDate; skipping timezone guess")
        elif (
            abs(raw_delta_seconds := (ref_date - last_updated_at).total_seconds())
            < 20 * 60
        ):
            # Timestamp is already in UTC (e.g. fresh forced-refresh response);
            # reinterpreting it as a Canadian local time would always fail — skip silently.
            _LOGGER.debug(
                f"{DOMAIN} - lastStatusDate delta is {raw_delta_seconds:.1f}s; "
                "skipping Canadian timezone guess (timestamp appears to be UTC)"
            )
        else:
            tz = detect_timezone_for_date(last_updated_at, ref_date, CA_TIMEZONES)
            if tz:
                _LOGGER.debug(f"{DOMAIN} - Set vehicle.timezone to {tz} (guessed)")
                vehicle.timezone = tz
            else:
                _LOGGER.warning(
                    f"{DOMAIN} - could not guess Canadian timezone! "
                    f"delta is {raw_delta_seconds / 3600} hours"
                )

        self._update_vehicle_properties_base(vehicle, state)

        # Service Status Call
        service = self._get_next_service(token, vehicle)

        # Get location if the car has moved since last call, or if no location
        # is known yet (same restart/reload rationale and same one-attempt
        # bound as the cached-state path above,
        # Hyundai-Kia-Connect/kia_uvo#1844).
        if vehicle.odometer:
            if vehicle.odometer < get_child_value(service, "currentOdometer") or (
                vehicle.location_latitude is None
                and not vehicle._location_fetch_attempted
            ):
                if vehicle.location_latitude is None:
                    vehicle._location_fetch_attempted = True
                location = self._get_location(token, vehicle)
                self._update_vehicle_properties_location(vehicle, location)
        else:
            location = self._get_location(token, vehicle)
            self._update_vehicle_properties_location(vehicle, location)

        # Update service after the fact so we still have the old odometer
        # reading available for above.
        self._update_vehicle_properties_service(vehicle, service)
        self._update_maintenance_report(token, vehicle)

        if vehicle.engine_type == ENGINE_TYPES.EV:
            charge = self._get_charge_limits(token, vehicle)
            self._update_vehicle_properties_charge(vehicle, charge)
            self._update_vehicle_properties_trip_details(token, vehicle)
            self._update_charge_schedule(token, vehicle)
            self._update_hvac_schedule(token, vehicle)

    def _update_maintenance_report(self, token: Token, vehicle: Vehicle) -> None:
        """Fetch the newest monthly maintenance report when a new one appears.

        The list call runs on every update (same per-poll pattern as the
        next-service read); the report is re-fetched only when its id changes.
        """
        report_list = self._get_mvr_list(token, vehicle)
        reports = report_list.get("MVRs") if isinstance(report_list, dict) else None
        if not reports:
            return
        if get_child_value(reports[0], "reportId") in (
            None,
            vehicle.maintenance_report_last_id,
        ):
            return
        vehicle.maintenance_report_last_id = get_child_value(reports[0], "reportId")
        vehicle.maintenance_report_date = get_child_value(reports[0], "reportDate")
        report = self._get_mvr_report(
            token, vehicle, vehicle.maintenance_report_last_id
        )
        vehicle.maintenance_report_odometer = get_child_value(report, "odometer")
        vehicle.maintenance_report_odometer_unit = report.get("odometerUnitStr")
        vehicle.maintenance_report_systems = get_child_value(report, "systems")

    def _get_mvr_list(self, token: Token, vehicle: Vehicle) -> dict[str, Any]:
        url = self.API_URL + "gtmvrlst"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        response = self.sessions.post(url, headers=headers, json={})
        response_json = response.json()
        self._check_response_for_errors(response_json)
        return response_json.get("result") or {}

    def _get_mvr_report(
        self, token: Token, vehicle: Vehicle, report_id: int
    ) -> dict[str, Any]:
        url = self.API_URL + "gtmvrrpt"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        response = self.sessions.post(
            url, headers=headers, json={"reportId": report_id}
        )
        response_json = response.json()
        self._check_response_for_errors(response_json)
        return response_json.get("result", {}).get("MVR") or {}

    def _update_vehicle_properties_base(
        self, vehicle: Vehicle, state: dict[str, Any]
    ) -> None:
        _LOGGER.debug(f"{DOMAIN} - Old Vehicle Last Updated: {vehicle.last_updated_at}")
        vehicle.last_updated_at = parse_datetime(
            get_child_value(state, "status.lastStatusDate"), self.data_timezone
        )
        _LOGGER.debug(
            f"{DOMAIN} - Current Vehicle Last Updated: {vehicle.last_updated_at}"
        )
        # Converts temp to usable number. Currently only support celsius.
        # Future to do is check unit in case the care itself is set to F.
        if (
            get_child_value(state, "status.airTemp.value") is not None
            and get_child_value(state, "status.airTemp.value") != "OFF"
            and get_child_value(state, "status.airTemp.value")[-1] == "H"
        ):
            tempIndex = cast(
                int,
                get_hex_temp_into_index(get_child_value(state, "status.airTemp.value")),
            )
            if get_child_value(state, "status.airTemp.unit") == 0:
                if (
                    vehicle.year is not None
                    and vehicle.year >= self.temperature_range_model_year
                ):
                    state["status"]["airTemp"]["value"] = self.temperature_range_c_new[
                        tempIndex
                    ]

                else:
                    state["status"]["airTemp"]["value"] = self.temperature_range_c_old[
                        tempIndex
                    ]

        vehicle.total_driving_range = (
            get_child_value(
                state,
                "status.evStatus.drvDistance.0.rangeByFuel.totalAvailableRange.value",
            ),
            DISTANCE_UNITS[
                get_child_value(
                    state,
                    "status.evStatus.drvDistance.0.rangeByFuel.totalAvailableRange.unit",
                )
            ],
        )

        vehicle.car_battery_percentage = normalize_battery_soc(
            get_child_value(state, "status.battery.batSoc")
        )
        vehicle.engine_is_running = get_child_value(state, "status.engine")
        vehicle.washer_fluid_warning_is_on = get_child_value(
            state, "status.washerFluidStatus"
        )
        vehicle.brake_fluid_warning_is_on = get_child_value(
            state, "status.breakOilStatus"
        )
        vehicle.tire_pressure_rear_left_warning_is_on = bool(
            get_child_value(state, "status.tirePressureLamp.tirePressureLampRL")
        )
        vehicle.tire_pressure_front_left_warning_is_on = bool(
            get_child_value(state, "status.tirePressureLamp.tirePressureLampFL")
        )
        vehicle.tire_pressure_front_right_warning_is_on = bool(
            get_child_value(state, "status.tirePressureLamp.tirePressureLampFR")
        )
        vehicle.tire_pressure_rear_right_warning_is_on = bool(
            get_child_value(state, "status.tirePressureLamp.tirePressureLampRR")
        )
        vehicle.tire_pressure_all_warning_is_on = bool(
            get_child_value(state, "status.tirePressureLamp.tirePressureLampAll")
        )
        vehicle.air_temperature = (
            get_child_value(state, "status.airTemp.value"),
            TEMPERATURE_UNITS[0],
        )
        vehicle.defrost_is_on = get_child_value(state, "status.defrost")
        vehicle.steering_wheel_heater_is_on = get_child_value(
            state, "status.steerWheelHeat"
        )
        vehicle.back_window_heater_is_on = get_child_value(
            state, "status.sideBackWindowHeat"
        )
        vehicle.side_mirror_heater_is_on = get_child_value(
            state, "status.sideMirrorHeat"
        )
        # lstvhclsts reports seats under seatHeaterVentInfo keyed driver/assist;
        # Canada is LHD, so driver is front left.
        seat_info = get_child_value(state, "status.seatHeaterVentInfo") or {}
        seat_state = get_child_value(state, "status.seatHeaterVentState") or {}
        vehicle.front_left_seat_status = SEAT_STATUS.get(
            seat_info.get("drvSeatHeatState", seat_state.get("flSeatHeatState"))
        )
        vehicle.front_right_seat_status = SEAT_STATUS.get(
            seat_info.get("astSeatHeatState", seat_state.get("frSeatHeatState"))
        )
        vehicle.rear_left_seat_status = SEAT_STATUS.get(
            seat_info.get("rlSeatHeatState", seat_state.get("rlSeatHeatState"))
        )
        vehicle.rear_right_seat_status = SEAT_STATUS.get(
            seat_info.get("rrSeatHeatState", seat_state.get("rrSeatHeatState"))
        )
        # Additional status fields observed in logs (exposed as binary sensors)
        vehicle.accessory_on = get_child_value(state, "status.acc")
        vehicle.ign3 = get_child_value(state, "status.ign3")
        vehicle.remote_ignition = get_child_value(state, "status.remoteIgnition")
        vehicle.transmission_condition = get_child_value(state, "status.transCond")
        vehicle.sleep_mode_check = get_child_value(state, "status.sleepModeCheck")

        # lamp wire status (nested)
        vehicle.headlamp_status = get_child_value(
            state, "status.lampWireStatus.headLamp.headLampStatus"
        )
        vehicle.headlamp_left_low = get_child_value(
            state, "status.lampWireStatus.headLamp.leftLowLamp"
        )
        vehicle.headlamp_right_low = get_child_value(
            state, "status.lampWireStatus.headLamp.rightLowLamp"
        )
        vehicle.headlamp_left_high = get_child_value(
            state, "status.lampWireStatus.headLamp.leftHighLamp"
        )
        vehicle.headlamp_right_high = get_child_value(
            state, "status.lampWireStatus.headLamp.rightHighLamp"
        )
        vehicle.headlamp_left_bifunc = get_child_value(
            state, "status.lampWireStatus.headLamp.leftBifuncLamp"
        )
        vehicle.headlamp_right_bifunc = get_child_value(
            state, "status.lampWireStatus.headLamp.rightBifuncLamp"
        )
        vehicle.stop_lamp_left = get_child_value(
            state, "status.lampWireStatus.stopLamp.leftLamp"
        )
        vehicle.stop_lamp_right = get_child_value(
            state, "status.lampWireStatus.stopLamp.rightLamp"
        )
        vehicle.turn_signal_left_front = get_child_value(
            state, "status.lampWireStatus.turnSignalLamp.leftFrontLamp"
        )
        vehicle.turn_signal_right_front = get_child_value(
            state, "status.lampWireStatus.turnSignalLamp.rightFrontLamp"
        )
        vehicle.turn_signal_left_rear = get_child_value(
            state, "status.lampWireStatus.turnSignalLamp.leftRearLamp"
        )
        vehicle.turn_signal_right_rear = get_child_value(
            state, "status.lampWireStatus.turnSignalLamp.rightRearLamp"
        )
        vehicle.is_locked = get_child_value(state, "status.doorLock")
        vehicle.front_left_door_is_open = get_child_value(
            state, "status.doorOpen.frontLeft"
        )
        vehicle.front_right_door_is_open = get_child_value(
            state, "status.doorOpen.frontRight"
        )
        vehicle.back_left_door_is_open = get_child_value(
            state, "status.doorOpen.backLeft"
        )
        vehicle.back_right_door_is_open = get_child_value(
            state, "status.doorOpen.backRight"
        )
        vehicle.hood_is_open = get_child_value(state, "status.hoodOpen")
        vehicle.sunroof_is_open = get_child_value(state, "status.sunroofOpen")

        vehicle.trunk_is_open = get_child_value(state, "status.trunkOpen")
        vehicle.front_left_window_is_open = get_child_value(
            state, "status.windowOpen.frontLeft"
        )
        vehicle.front_right_window_is_open = get_child_value(
            state, "status.windowOpen.frontRight"
        )
        vehicle.back_left_window_is_open = get_child_value(
            state, "status.windowOpen.backLeft"
        )
        vehicle.back_right_window_is_open = get_child_value(
            state, "status.windowOpen.backRight"
        )
        if vehicle.engine_type != ENGINE_TYPES.ICE:
            vehicle.ev_battery_percentage = get_child_value(
                state, "status.evStatus.batteryStatus"
            )
            vehicle.ev_battery_is_charging = get_child_value(
                state, "status.evStatus.batteryCharge"
            )
            vehicle.ev_battery_is_plugged_in = get_child_value(
                state, "status.evStatus.batteryPlugin"
            )
            vehicle.ev_driving_range = (
                get_child_value(
                    state,
                    "status.evStatus.drvDistance.0.rangeByFuel.evModeRange.value",
                ),
                DISTANCE_UNITS[
                    get_child_value(
                        state,
                        "status.evStatus.drvDistance.0.rangeByFuel.evModeRange.unit",
                    )
                ],
            )
            vehicle.ev_estimated_current_charge_duration = (
                get_child_value(state, "status.evStatus.remainTime2.atc.value"),
                "m",
            )
            vehicle.ev_estimated_fast_charge_duration = (
                get_child_value(state, "status.evStatus.remainTime2.etc1.value"),
                "m",
            )
            vehicle.ev_estimated_portable_charge_duration = (
                get_child_value(state, "status.evStatus.remainTime2.etc2.value"),
                "m",
            )
            vehicle.ev_estimated_station_charge_duration = (
                get_child_value(state, "status.evStatus.remainTime2.etc3.value"),
                "m",
            )
            vehicle.ev_battery_precondition_enabled = get_child_value(
                state, "status.evStatus.batteryPreconditiong"
            )
            vehicle.ev_estimated_station_charge_duration = (
                get_child_value(state, "status.evStatus.remainTime2.etc3.value"),
                "m",
            )
        vehicle.fuel_driving_range = (
            get_child_value(
                state,
                "status.evStatus.drvDistance.0.rangeByFuel.gasModeRange.value",
            ),
            DISTANCE_UNITS[
                get_child_value(
                    state, "status.evStatus.drvDistance.0.rangeByFuel.gasModeRange.unit"
                )
            ],
        )
        if vehicle.fuel_driving_range is None:
            vehicle.fuel_driving_range = (
                get_child_value(
                    state,
                    "status.dte.value",
                ),
                DISTANCE_UNITS[get_child_value(state, "status.dte.unit")],
            )

        vehicle.fuel_level_is_low = get_child_value(state, "status.lowFuelLight")
        vehicle.fuel_level = get_child_value(state, "status.fuelLevel")
        vehicle.air_control_is_on = get_child_value(state, "status.airCtrlOn")
        if vehicle.data is None:
            vehicle.data = {}
        vehicle.data["status"] = state["status"]

    def _update_vehicle_properties_service(
        self, vehicle: Vehicle, state: dict[str, Any]
    ) -> None:
        vehicle.odometer = (
            get_child_value(state, "currentOdometer"),
            DISTANCE_UNITS[get_child_value(state, "currentOdometerUnit")],
        )
        vehicle.next_service_distance = (
            get_child_value(state, "imatServiceOdometer"),
            DISTANCE_UNITS[get_child_value(state, "imatServiceOdometerUnit")],
        )
        vehicle.last_service_distance = (
            get_child_value(state, "msopServiceOdometer"),
            DISTANCE_UNITS[get_child_value(state, "msopServiceOdometerUnit")],
        )

        if vehicle.data is None:
            vehicle.data = {}
        vehicle.data["service"] = state

    def _update_vehicle_properties_location(
        self, vehicle: Vehicle, state: dict[str, Any] | None
    ) -> None:
        if get_child_value(state, "coord.lat"):
            vehicle.location = (
                get_child_value(state, "coord.lat"),
                get_child_value(state, "coord.lon"),
                parse_datetime(get_child_value(state, "time"), self.data_timezone),
            )
        if vehicle.data is None:
            vehicle.data = {}
        vehicle.data["vehicleLocation"] = state

    def _update_vehicle_properties_trip_details(
        self, token: Token, vehicle: Vehicle
    ) -> None:
        url = self.API_URL + "alerts/maintenance/evTripDetails"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id

        response = self.sessions.post(url, headers=headers)
        if response.ok:
            response = response.json()
            _LOGGER.debug(
                f"{DOMAIN} - Received _update_vehicle_properties_trip_details response {response}"
            )

            # Check for errors (including 7602 - access token deleted)
            self._check_response_for_errors(response)

            if "result" in response and "tripdetails" in response["result"]:
                trip_stats = []
                for trip in response["result"]["tripdetails"]:
                    processed_trip = DailyDrivingStats(
                        date=dt.datetime.strptime(
                            trip["startdate"], "%Y-%m-%d %H:%M:%S"
                        ),
                        total_consumed=get_child_value(trip, "totalused"),
                        engine_consumption=get_child_value(trip, "drivetrain"),
                        climate_consumption=get_child_value(trip, "climate"),
                        onboard_electronics_consumption=get_child_value(
                            trip, "accessories"
                        ),
                        battery_care_consumption=get_child_value(trip, "batterycare"),
                        regenerated_energy=get_child_value(trip, "regen"),
                        distance=get_child_value(trip, "distance"),
                        distance_unit=vehicle.odometer_unit,
                    )
                    trip_stats.append(processed_trip)
                vehicle.daily_stats = trip_stats
            else:
                _LOGGER.debug(
                    f"{DOMAIN} - Error with _update_vehicle_properties_trip_details response. Unknown format: {response}"
                )
        else:
            _LOGGER.debug(
                f"{DOMAIN} - Error with _update_vehicle_properties_trip_details response: {response.text}"
            )

    def _get_cached_vehicle_state(
        self, token: Token, vehicle: Vehicle
    ) -> dict[str, Any]:
        # Vehicle Status Call
        url = self.API_URL + "lstvhclsts"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id

        response = self.sessions.post(url, headers=headers)
        response = response.json()
        _LOGGER.debug(f"{DOMAIN} - get_cached_vehicle_status response {response}")

        # Check for errors (including 7602 - access token deleted)
        self._check_response_for_errors(response)

        response = response["result"]["status"]

        status = {}
        status["status"] = response

        return status

    def _get_forced_vehicle_state(
        self, token: Token, vehicle: Vehicle
    ) -> dict[str, Any]:
        url = self.API_URL + "rltmvhclsts"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id

        response = self.sessions.post(url, headers=headers)
        response = response.json()

        _LOGGER.debug(f"{DOMAIN} - Received forced vehicle data {response}")

        # Check for errors (including 7602 - access token deleted)
        self._check_response_for_errors(response)

        response = response["result"]["status"]
        status = {}
        status["status"] = response

        return status

    def _get_next_service(self, token: Token, vehicle: Vehicle) -> dict[str, Any]:
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        url = self.API_URL + "nxtsvc"
        response = self.sessions.post(url, headers=headers)
        response = response.json()
        _LOGGER.debug(f"{DOMAIN} - Get Service status data {response}")

        # Check for errors (including 7602 - access token deleted)
        self._check_response_for_errors(response)

        response = response["result"]["maintenanceInfo"]
        return cast(dict[str, Any], response)

    def _get_location(self, token: Token, vehicle: Vehicle) -> dict[str, Any] | None:
        url = self.API_URL + "fndmcr"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        # fndmcr refuses from:CWP with error 6459 (Hyundai-Kia-Connect/kia_uvo#1069)
        headers["from"] = "SPA"
        if BRANDS[self.brand] != BRAND_HYUNDAI:
            headers["Referer"] = f"https://{self.BASE_URL}/remote/"
        try:
            headers["pAuth"] = self._get_pin_token(token)
            response = self.sessions.post(url, headers=headers, json={"pin": token.pin})
            response = response.json()
            _LOGGER.debug(f"{DOMAIN} - Get Vehicle Location {response}")
            if response["responseHeader"]["responseCode"] != 0:
                raise APIError("No Location Located")
            return cast(dict[str, Any] | None, response["result"])
        except Exception:
            _LOGGER.warning(f"{DOMAIN} - Get vehicle location failed")
            return None

    def _get_pin_token(self, token: Token) -> str:
        url = self.API_URL + "vrfypin"
        # App shape (myHyundai CA getOnlyAccessTokenHeader, Genesis CA c.f):
        # accessToken only, no vehicleId.
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        response = self.sessions.post(url, headers=headers, json={"pin": token.pin})
        response_json = response.json()
        self._check_response_for_errors(response_json)
        return cast(str, response_json["result"]["pAuth"])

    def lock_action(
        self, token: Token, vehicle: Vehicle, action: VEHICLE_LOCK_ACTION
    ) -> str:
        _LOGGER.debug(f"{DOMAIN} - Action for lock is: {action}")
        if action == VEHICLE_LOCK_ACTION.LOCK:
            url = self.API_URL + "drlck"
            _LOGGER.debug(f"{DOMAIN} - Calling Lock")
        elif action == VEHICLE_LOCK_ACTION.UNLOCK:
            url = self.API_URL + "drulck"
            _LOGGER.debug(f"{DOMAIN} - Calling unlock")
        headers = self.API_HEADERS
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        headers["pAuth"] = self._get_pin_token(token)

        response = self.sessions.post(
            url, headers=headers, data=json.dumps({"pin": token.pin})
        )
        response_headers = response.headers
        response = response.json()

        _LOGGER.debug(f"{DOMAIN} - Received lock_action response {response}")
        self._check_response_for_errors(response)
        return response_headers["transactionId"]

    def start_climate(
        self, token: Token, vehicle: Vehicle, options: ClimateRequestOptions
    ) -> str:
        if vehicle.engine_type == ENGINE_TYPES.EV:
            url = self.API_URL + "evc/rfon"
        else:
            url = self.API_URL + "rmtstrt"
        headers = self.API_HEADERS
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        headers["pAuth"] = self._get_pin_token(token)

        if options.climate is None:
            options.climate = True
        if options.set_temp is None:
            options.set_temp = 21
        if options.duration is None:
            options.duration = 5
        if options.heating is None:
            options.heating = 0
        if options.defrost is None:
            options.defrost = False
        if options.front_left_seat is None:
            options.front_left_seat = 0
        if options.front_right_seat is None:
            options.front_right_seat = 0
        if options.rear_left_seat is None:
            options.rear_left_seat = 0
        if options.rear_right_seat is None:
            options.rear_right_seat = 0

        if (
            vehicle.year is not None
            and vehicle.year >= self.temperature_range_model_year
        ):
            hex_set_temp = get_index_into_hex_temp(
                self.temperature_range_c_new.index(options.set_temp)
            )
        else:
            hex_set_temp = get_index_into_hex_temp(
                self.temperature_range_c_old.index(options.set_temp)
            )
        # Other G3 EVs try remoteControl first; some (Kona EV, IONIQ 6)
        # reject it with 6452 and accept hvacInfo.
        fallback = False
        if vehicle.engine_type == ENGINE_TYPES.EV:
            model = (vehicle.model or "").replace(" ", "").upper()
            if model in _CA_REMOTE_CONTROL_CLIMATE_MODELS:
                body_key = "remoteControl"
            elif (
                vehicle.generation == "G3"
                and vehicle.id not in self._hvac_info_climate_ids
            ):
                body_key = "remoteControl"
                fallback = True
            else:
                body_key = "hvacInfo"
            payload: dict[str, Any] = {
                "pin": token.pin,
                body_key: {
                    "airCtrl": int(options.climate),
                    "defrost": options.defrost,
                    "heating1": options.heating,
                    "airTemp": {
                        "value": hex_set_temp,
                        "unit": 0,
                        "hvacTempType": 1,
                    },
                    "igniOnDuration": options.duration,
                    "seatHeaterVentCMD": {
                        "drvSeatOptCmd": options.front_left_seat,
                        "astSeatOptCmd": options.front_right_seat,
                        "rlSeatOptCmd": options.rear_left_seat,
                        "rrSeatOptCmd": options.rear_right_seat,
                    },
                },
            }
        else:
            payload = {
                "setting": {
                    "airCtrl": int(options.climate),
                    "defrost": options.defrost,
                    "heating1": options.heating,
                    "igniOnDuration": options.duration,
                    "ims": 0,
                    "airTemp": {"value": hex_set_temp, "unit": 0, "hvacTempType": 0},
                    "seatHeaterVentCMD": {
                        "drvSeatOptCmd": options.front_left_seat,
                        "astSeatOptCmd": options.front_right_seat,
                        "rlSeatOptCmd": options.rear_left_seat,
                        "rrSeatOptCmd": options.rear_right_seat,
                    },
                },
                "pin": token.pin,
            }
        response_headers, response = self._post_start_climate(url, headers, payload)
        error = response.get("error")
        retry = (
            fallback and isinstance(error, dict) and error.get("errorCode") == "6452"
        )
        if retry:
            payload["hvacInfo"] = payload.pop("remoteControl")
            headers["pAuth"] = self._get_pin_token(token)
            response_headers, response = self._post_start_climate(url, headers, payload)
        self._check_response_for_errors(response)
        if retry:
            self._hvac_info_climate_ids.add(vehicle.id)
        return response_headers["transactionId"]

    def _post_start_climate(
        self, url: str, headers: dict[str, Any], payload: dict[str, Any]
    ) -> tuple[requests.structures.CaseInsensitiveDict[str], dict[str, Any]]:
        _LOGGER.debug(
            f"{DOMAIN} - Planned start_climate payload {self._mask_sensitive_data(payload)}"
        )
        response = self.sessions.post(url, headers=headers, data=json.dumps(payload))
        body: dict[str, Any] = response.json()
        _LOGGER.debug(f"{DOMAIN} - Received start_climate response {body}")
        return response.headers, body

    def stop_climate(self, token: Token, vehicle: Vehicle) -> str:
        if vehicle.engine_type == ENGINE_TYPES.EV:
            url = self.API_URL + "evc/rfoff"
        else:
            url = self.API_URL + "rmtstp"
        headers = self.API_HEADERS
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        headers["pAuth"] = self._get_pin_token(token)

        response = self.sessions.post(
            url, headers=headers, data=json.dumps({"pin": token.pin})
        )
        response_headers = response.headers
        response = response.json()

        _LOGGER.debug(f"{DOMAIN} - Received stop_climate response: {response}")
        self._check_response_for_errors(response)
        return response_headers["transactionId"]

    def check_action_status(
        self,
        token: Token,
        vehicle: Vehicle,
        action_id: str,
        synchronous: bool = False,
        timeout: int = 0,
    ) -> ORDER_STATUS:
        if timeout < 0:
            return ORDER_STATUS.TIMEOUT
        start_time = dt.datetime.now()

        url = self.API_URL + "rmtsts"
        headers = self.API_HEADERS
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        headers["transactionId"] = action_id
        headers["pAuth"] = self._get_pin_token(token)
        # A status poll repeats harmlessly; commands below do not opt in.
        response = self.sessions.post(url, headers=headers, replay_safe=True)
        response = response.json()

        response_code = response.get("responseHeader", {}).get("responseCode")
        if response_code == 1:
            # Error envelope - no result/transaction block to read
            _LOGGER.debug(f"{DOMAIN} - Action status error response: {response}")
            return ORDER_STATUS.FAILED

        transaction = response.get("result", {}).get("transaction")
        if not isinstance(transaction, dict):
            raise InvalidAPIResponseError(
                f"Unexpected action status response shape: {response}"
            )

        api_status_code = transaction.get("apiStatusCode")
        if api_status_code is not None and api_status_code != "null":
            _LOGGER.debug(f"{DOMAIN} - Last action_status: {api_status_code}")

        if transaction.get("apiResult") == "C":
            return ORDER_STATUS.SUCCESS
        elif transaction.get("apiResult") == "P":
            if not synchronous:
                return ORDER_STATUS.PENDING
            else:
                timedelta = dt.datetime.now() - start_time
                time_left = timeout - timedelta.seconds - 10
                time.sleep(10)
                return self.check_action_status(
                    token, vehicle, action_id, synchronous, time_left
                )

        return ORDER_STATUS.FAILED

    def start_charge(self, token: Token, vehicle: Vehicle) -> str:
        url = self.API_URL + "evc/rcstrt"
        headers = self.API_HEADERS
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        headers["pAuth"] = self._get_pin_token(token)
        data = {"pin": token.pin}
        _LOGGER.debug(
            f"{DOMAIN} - Planned start_charge payload {self._mask_sensitive_data(data)}"
        )
        response = self.sessions.post(url, headers=headers, data=json.dumps(data))
        response_headers = response.headers
        response = response.json()

        _LOGGER.debug(f"{DOMAIN} - Received start_charge response {response}")
        self._check_response_for_errors(response)
        return response_headers["transactionId"]

    def stop_charge(self, token: Token, vehicle: Vehicle) -> str:
        url = self.API_URL + "evc/rcstp"
        headers = self.API_HEADERS
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        headers["pAuth"] = self._get_pin_token(token)

        response = self.sessions.post(
            url, headers=headers, data=json.dumps({"pin": token.pin})
        )
        response_headers = response.headers
        response = response.json()

        _LOGGER.debug(f"{DOMAIN} - Received stop_charge response {response}")
        self._check_response_for_errors(response)
        return response_headers["transactionId"]

    def _update_vehicle_properties_charge(
        self, vehicle: Vehicle, state: list[dict[str, Any]]
    ) -> None:
        try:
            if [x["level"] for x in state if x["plugType"] == 1][-1] <= 100:
                vehicle.ev_charge_limits_ac = [
                    x["level"] for x in state if x["plugType"] == 1
                ][-1]
            if [x["level"] for x in state if x["plugType"] == 0][-1] <= 100:
                vehicle.ev_charge_limits_dc = [
                    x["level"] for x in state if x["plugType"] == 0
                ][-1]
        except Exception:
            _LOGGER.debug(f"{DOMAIN} - SOC Levels couldn't be found. May not be an EV.")

    def _get_charge_limits(
        self, token: Token, vehicle: Vehicle
    ) -> list[dict[str, Any]]:
        url = self.API_URL + "evc/selsoc"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id

        response = self.sessions.post(url, headers=headers)
        response = response.json()
        _LOGGER.debug(f"{DOMAIN} - Received get_charge_limits: {response}")

        # Check for errors (including 7602 - access token deleted)
        self._check_response_for_errors(response)

        return cast(list[dict[str, Any]], response["result"])

    def set_charge_limits(
        self, token: Token, vehicle: Vehicle, ac: int, dc: int
    ) -> str:
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        headers["pAuth"] = self._get_pin_token(token)
        payload: dict[str, Any] = {"pin": token.pin}
        if BRANDS[self.brand] == BRAND_KIA and vehicle.generation == "G3":
            # kiaconnect.ca writes Gen3 limits here; evc/setsoc rejects them with 6454
            url = self.API_URL + "v2/ev/reserv/socset"
            headers["Referer"] = f"https://{self.BASE_URL}/remote/"
            payload["targetSOClist"] = [
                {"plugType": 0, "targetSOClevel": dc},
                {"plugType": 1, "targetSOClevel": ac},
            ]
        else:
            url = self.API_URL + "evc/setsoc"
            # setsoc expects the SPA channel plus portal extras on kiaconnect (Hyundai-Kia-Connect/kia_uvo#957)
            headers["from"] = "SPA"
            if BRANDS[self.brand] != BRAND_HYUNDAI:
                headers["offset"] = "-8"
                headers["priority"] = "u=1, i"
                headers["Referer"] = f"https://{self.BASE_URL}/remote/"
            payload["tsoc"] = [
                {"plugType": 0, "level": dc},
                {"plugType": 1, "level": ac},
            ]

        _LOGGER.debug(
            f"{DOMAIN} - Planned set_charge_limits payload {self._mask_sensitive_data(payload)}"
        )
        response = self.sessions.post(url, headers=headers, data=json.dumps(payload))
        response_headers = response.headers
        response = response.json()
        _LOGGER.debug(f"{DOMAIN} - Received set_charge_limits response {response}")
        self._check_response_for_errors(response)
        return response_headers["transactionId"]

    def _update_charge_schedule(self, token: Token, vehicle: Vehicle) -> None:
        url = self.API_URL + "v2/rc/ev/getrescharge"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        response = self.sessions.get(url, headers=headers)
        if not response.ok:
            _LOGGER.debug(f"{DOMAIN} - getrescharge failed: {response.text}")
            return
        response_json = response.json()
        _LOGGER.debug(f"{DOMAIN} - Received getrescharge response {response_json}")
        if get_child_value(response_json, "responseHeader.responseCode") != 0:
            return  # not every CA EV offers a charge schedule; keep the update
        result = response_json.get("result") or {}
        flag = result.get("reservFlag")
        vehicle.ev_schedule_charge_enabled = None if flag is None else flag == 1
        # Flat-body enum, as on the EU EV5-appMode path: 1 = off-peak only
        mode = result.get("offpeakPowerFlag")
        vehicle.ev_off_peak_charge_only_enabled = (
            True if mode == 1 else False if mode == 2 else None
        )
        vehicle.ev_off_peak_start_time = _reservation_time(
            result.get("reservStartTime")
        )
        vehicle.ev_off_peak_end_time = _reservation_time(result.get("reservEndTime"))

    def _update_hvac_schedule(self, token: Token, vehicle: Vehicle) -> None:
        """Scheduled HVAC slots (v2/rc/ev/getreshvac); reservHVACflag enables one slot."""
        url = self.API_URL + "v2/rc/ev/getreshvac"
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        response = self.sessions.get(url, headers=headers)
        if not response.ok:
            _LOGGER.debug(f"{DOMAIN} - getreshvac failed: {response.text}")
            return
        response_json = response.json()
        _LOGGER.debug(f"{DOMAIN} - Received getreshvac response {response_json}")
        if get_child_value(response_json, "responseHeader.responseCode") != 0:
            return  # not every CA EV offers the schedule reads; keep the update
        result = response_json.get("result") or {}
        for number, prefix in ((1, "ev_first_departure"), (2, "ev_second_departure")):
            slot = result.get(f"reservedHVACInfo{number}") or {}
            # Day 9 is the apps' no-days marker (0 = Sunday); an unconfigured
            # slot carries exactly [9] plus the "0000" time.
            days = get_child_value(slot, "reservInfo.day")
            setattr(vehicle, prefix + "_days", None if days == [9] else days or None)
            setattr(
                vehicle,
                prefix + "_time",
                _reservation_time(get_child_value(slot, "reservInfo.time")),
            )
            flag = slot.get("reservHVACflag")
            setattr(
                vehicle,
                prefix + "_climate_enabled",
                None if flag is None else flag == 1,
            )
            hvac_set = slot.get("reservHVACSet") or {}
            air_temp = hvac_set.get("airTemp") or {}
            # "OFF" (factory state) becomes None through the setter.
            setattr(
                vehicle,
                prefix + "_climate_temperature",
                (
                    air_temp.get("value"),
                    TEMPERATURE_UNITS.get(air_temp.get("unit")),
                ),
            )
            setattr(vehicle, prefix + "_climate_defrost", hvac_set.get("defrost"))

    def schedule_charging_and_climate(
        self,
        token: Token,
        vehicle: Vehicle,
        options: ScheduleChargingClimateRequestOptions,
    ) -> str:
        """Set the charge window (v2/rc/ev/reschargeset) and HVAC slots (v2/rc/ev/reshvacset)."""
        charge_active, climate_active = _schedule_charging_scopes(options)
        if not charge_active and not climate_active:
            raise ValueError("no schedule changes requested")
        transaction_id = ""
        if charge_active:
            _fill_schedule_options_from_vehicle(options, vehicle, scopes=("charge",))
            start, end = options.off_peak_start_time, options.off_peak_end_time
            assert start is not None and end is not None
            url = self.API_URL + "v2/rc/ev/reschargeset"
            headers = self.API_HEADERS.copy()
            headers["accessToken"] = token.access_token
            headers["vehicleId"] = vehicle.id
            headers["pAuth"] = self._get_pin_token(token)
            payload = {
                "reservFlag": 1 if options.charging_enabled else 0,
                "offpeakPowerFlag": 1 if options.off_peak_charge_only_enabled else 2,
                "reservStartTime": _reservation_time_body(start),
                "reservEndTime": _reservation_time_body(end),
                "pin": token.pin,
            }
            _LOGGER.debug(
                f"{DOMAIN} - Planned reschargeset payload {self._mask_sensitive_data(payload)}"
            )
            response = self.sessions.post(
                url, headers=headers, data=json.dumps(payload)
            )
            response_json = response.json()
            _LOGGER.debug(f"{DOMAIN} - Received reschargeset response {response_json}")
            self._check_response_for_errors(response_json)
            transaction_id = response.headers["transactionId"]
        if climate_active:
            _guard_schedule_temperature(options, vehicle)
            _fill_schedule_options_from_vehicle(options, vehicle, scopes=("climate",))
            departures = []
            for departure in (options.first_departure, options.second_departure):
                assert departure is not None  # the climate fill creates both
                departures.append(departure)
            temperature_unit = _vehicle_temperature_unit(vehicle) or 0

            def _hvac_set(
                dep: ScheduleChargingClimateRequestOptions.DepartureOptions,
            ) -> dict[str, Any]:
                temp = dep.temperature if dep.temperature is not None else 21.0
                if temperature_unit == 0:
                    # The CA apps pick off a 17-32 °C table in 0.5 °C steps;
                    # round to the step. The FATC 17-27 clamp is EU-only.
                    temp = round(temp * 2.0) / 2.0
                # airCtrl: the app sends the car's stored value back (1 in
                # every capture); reservHVACflag is the enable.
                return {
                    "airCtrl": 1,
                    "defrost": bool(dep.defrost),
                    "airTemp": {"value": f"{temp:.1f}", "unit": temperature_unit},
                }

            url = self.API_URL + "v2/rc/ev/reshvacset"
            headers = self.API_HEADERS.copy()
            headers["accessToken"] = token.access_token
            headers["vehicleId"] = vehicle.id
            headers["pAuth"] = self._get_pin_token(token)
            payload = {
                "pin": token.pin,
                **{
                    key: {
                        "reservHVACflag": 1 if dep.climate_enabled else 0,
                        "reservInfo": {
                            "day": dep.days,
                            "time": _reservation_time_body(cast("dt.time", dep.time)),
                        },
                        "reservHVACSet": _hvac_set(dep),
                    }
                    for key, dep in (
                        ("reservedHVACInfo1", departures[0]),
                        ("reservedHVACInfo2", departures[1]),
                    )
                },
            }
            _LOGGER.debug(
                f"{DOMAIN} - Planned reshvacset payload {self._mask_sensitive_data(payload)}"
            )
            response = self.sessions.post(
                url, headers=headers, data=json.dumps(payload)
            )
            response_json = response.json()
            _LOGGER.debug(f"{DOMAIN} - Received reshvacset response {response_json}")
            self._check_response_for_errors(response_json)
            transaction_id = response.headers["transactionId"]
        return transaction_id

    def _vehicle_headers(self, token: Token, vehicle: Vehicle) -> dict[str, str | None]:
        """Headers for the vehicle-scoped calls: access token + vehicle id."""
        headers = self.API_HEADERS.copy()
        headers["accessToken"] = token.access_token
        headers["vehicleId"] = vehicle.id
        return headers

    def update_vehicle_profile(self, token: Token, vehicle: Vehicle) -> None:
        """Read the CA vehicle profile (sltvhcl) and update the vehicle.

        sltvhcl is the CA per-vehicle profile rather than an SVM endpoint:
        it carries featuresModel (ParkingSvm, Fod, ...), the per-seat
        heat/vent options, hvacTempType, strgWhlHeatingOption and
        photoUrl/trim. Only the SVM capability is mapped so far — further
        values belong in _update_vehicle_profile_properties, so the fetch
        stays the same.
        """
        url = self.API_URL + "sltvhcl"
        response = self.sessions.post(
            url, headers=self._vehicle_headers(token, vehicle)
        )
        raise_for_http_status(response, "vehicle profile")
        response_json = response.json()
        self._check_response_for_errors(response_json)
        self._update_vehicle_profile_properties(
            vehicle, response_json.get("result") or {}
        )

    def _update_vehicle_profile_properties(
        self, vehicle: Vehicle, profile: dict[str, Any]
    ) -> None:
        # The flag the app gates its Surround View menu on. Reading the
        # profile is what makes this per-vehicle rather than per-region.
        vehicle.supports.svm = _profile_has_feature(profile, "ParkingSvm")

    def get_svm_details(self, token: Token, vehicle: Vehicle) -> SVMDetails:
        """Return the latest stored SVM capture and its metadata.

        POST rfc/lastmcrsvm lists the captures the server holds for the
        vehicle; the newest one is parsed into SVMDetails. This is a cached
        read — the car is not contacted and does not wake.
        """
        url = self.API_URL + "rfc/lastmcrsvm"
        response = self.sessions.post(
            url, headers=self._vehicle_headers(token, vehicle)
        )
        response_json = response.json()
        self._check_response_for_errors(response_json)
        _LOGGER.debug(
            f"{DOMAIN} - get_svm_details response: {redact_svm_metadata(response_json)}"
        )
        return parse_svm_response(response_json)

    def request_svm_capture(
        self,
        token: Token,
        vehicle: Vehicle,
        acknowledged_warning: bool = False,
    ) -> SVMDetails:
        """Trigger a fresh SVM capture and return the resulting image.

        The official app verifies the PIN (vrfypin) and then POSTs
        rfc/fndmcrsvm with only the access token and the vehicle id; the
        server wakes the car, takes the capture and stores it, and the new
        image is read back through get_svm_details.

        Raises:
            SafetyAcknowledgmentError: acknowledged_warning is False.
            APIError: the server refused the request. A capture that is
                already pending carries its own error code, which is not
                mapped to DuplicateRequestError yet.
            RequestTimeoutError: no new capture appeared within the timeout.
        """
        if not acknowledged_warning:
            raise SafetyAcknowledgmentError(
                "request_svm_capture requires acknowledged_warning=True"
            )

        # Freshness baseline; a car with no stored capture yet has none, and
        # then any capture the poll returns counts as new.
        baseline_time: dt.datetime | None = None
        baseline_raw: str | None = None
        try:
            baseline = self.get_svm_details(token, vehicle)
        except APIError:
            _LOGGER.debug(f"{DOMAIN} - No baseline SVM capture available")
        else:
            baseline_time = baseline.captured_at
            baseline_raw = baseline.captured_at_raw

        # The app verifies the PIN before asking for a capture; the request
        # itself carries only the access token and the vehicle id.
        self._get_pin_token(token)
        url = self.API_URL + "rfc/fndmcrsvm"
        response = self.sessions.post(
            url, headers=self._vehicle_headers(token, vehicle)
        )
        response_json = response.json()
        self._check_response_for_errors(response_json)
        _LOGGER.debug(
            f"{DOMAIN} - request_svm_capture transaction: "
            f"{response.headers.get('transactionId')}"
        )

        time.sleep(self._SVM_INITIAL_WAIT_SECONDS)
        elapsed = self._SVM_INITIAL_WAIT_SECONDS
        while elapsed < self._SVM_POLL_TIMEOUT_SECONDS:
            try:
                details = self.get_svm_details(token, vehicle)
            except APIError:
                details = None
            if details is not None and (
                (baseline_time is None and baseline_raw is None)
                or svm_is_fresh(details, baseline_time, baseline_raw)
            ):
                return details
            time.sleep(self._SVM_POLL_INTERVAL_SECONDS)
            elapsed += self._SVM_POLL_INTERVAL_SECONDS

        raise RequestTimeoutError(
            "SVM capture did not produce a new image within "
            f"{self._SVM_POLL_TIMEOUT_SECONDS} seconds"
        )

    def _mask_sensitive_data(self, data: dict[str, Any]) -> dict[str, Any]:
        """Create a copy of data with sensitive fields masked for logging."""
        import copy

        masked = copy.deepcopy(data)
        sensitive_keys = ["pin", "password"]
        for key in sensitive_keys:
            if key in masked:
                masked[key] = "****"
        return masked
