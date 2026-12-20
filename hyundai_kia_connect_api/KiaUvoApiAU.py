"""KiaUvoApiAU"""

import base64
import datetime as dt
import logging
from time import sleep
from typing import Any, cast
from zoneinfo import ZoneInfo

from .ApiImpl import ApiImplSession, ClimateRequestOptions, WindowRequestOptions
from .ApiImplType1 import (
    USER_AGENT_OK_HTTP,
    ApiImplType1,
    _check_response_for_errors,
    _retry_on_device_id_error,
)
from .const import (
    BRAND_GENESIS,
    BRAND_HYUNDAI,
    BRAND_KIA,
    BRANDS,
    CHARGE_PORT_ACTION,
    DOMAIN,
    ENGINE_TYPES,
    LOGIN_TOKEN_LIFETIME,
    REGION_AUSTRALIA,
    REGION_NZ,
    REGIONS,
    SEAT_LOCATION,
)
from .exceptions import AuthenticationError
from .Token import Token
from .utils import (
    get_child_value,
    parse_datetime,
)
from .Vehicle import (
    Vehicle,
)

_LOGGER = logging.getLogger(__name__)


class KiaUvoApiAU(ApiImplType1):
    data_timezone = ZoneInfo("Australia/Sydney")
    temperature_range = tuple(x * 0.5 for x in range(34, 54))

    DRIVING_INFO_ALLTIME_KEY: str = "drivingInfoDetail"

    def __init__(self, region: int, brand: int, language: str) -> None:
        super().__init__()
        self.brand = brand
        if BRANDS[brand] == BRAND_KIA and REGIONS[region] == REGION_AUSTRALIA:
            self.BASE_URL = "au-apigw.ccs.kia.com.au:8082"
            self.CCSP_SERVICE_ID = "8acb778a-b918-4a8d-8624-73a0beb64289"
            self.APP_ID = "4ad4dcde-be23-48a8-bc1c-91b94f5c06f8"  # Android app ID
            self.BASIC_AUTHORIZATION = "Basic OGFjYjc3OGEtYjkxOC00YThkLTg2MjQtNzNhMGJlYjY0Mjg5OjdTY01NbTZmRVlYZGlFUEN4YVBhUW1nZVlkbFVyZndvaDRBZlhHT3pZSVMyQ3U5VA=="
            self.CFB = base64.b64decode(
                "SGGCDRvrzmRa2WTNFQPUaNfSFdtPklZ48xUuVckigYasxmeOQqVgCAC++YNrI1vVabI="
            )
        elif BRANDS[brand] == BRAND_GENESIS and REGIONS[region] == REGION_AUSTRALIA:
            # Genesis Connected Services AU (Android app com.genesis.aus v1.0.15).
            # The Stamp CFB keystream was recovered from the app's whitebox
            # AES-CFB implementation (IV "iv.ccsp.stamp.ap").
            self.BASE_URL: str = "au-apigw-genesis.ccs.hyundai.com.au:8081"
            self.CCSP_SERVICE_ID: str = "c56c78de-b2c2-4831-b776-7bb6830eea97"
            self.APP_ID: str = "e4bfae6c-ba94-4226-b545-72a08d85944f"  # Android app ID
            self.BASIC_AUTHORIZATION: str = "Basic YzU2Yzc4ZGUtYjJjMi00ODMxLWI3NzYtN2JiNjgzMGVlYTk3OnhzNWoyVjdGYlF5UzJ3MGhURkFEYW1EVEhDcE15MVFKSFgwVkQ2SElPUm44S1BSNA=="
            self.CFB = base64.b64decode(
                "Z31R4ngT9T1snjynGKRcSFMadGU7uBn4U7oJ4r0DyDLPvsSzf+g/m3zTq2chbyI="
            )
        elif BRANDS[brand] == BRAND_HYUNDAI:
            self.BASE_URL = "au-apigw.ccs.hyundai.com.au:8080"
            self.CCSP_SERVICE_ID = "855c72df-dfd7-4230-ab03-67cbf902bb1c"
            self.APP_ID = "f9ccfdac-a48d-4c57-bd32-9116963c24ed"  # Android app ID
            self.BASIC_AUTHORIZATION = "Basic ODU1YzcyZGYtZGZkNy00MjMwLWFiMDMtNjdjYmY5MDJiYjFjOmU2ZmJ3SE0zMllOYmhRbDBwdmlhUHAzcmY0dDNTNms5MWVjZUEzTUpMZGJkVGhDTw=="
            self.CFB = base64.b64decode(
                "nGDHng3k4Cg9gWV+C+A6Yk/ecDopUNTkGmDpr2qVKAQXx9bvY2/YLoHPfObliK32mZQ="
            )
        elif BRANDS[brand] == BRAND_KIA and REGIONS[region] == REGION_NZ:
            self.BASE_URL = "au-apigw.ccs.kia.com.au:8082"
            self.CCSP_SERVICE_ID = "4ab606a7-cea4-48a0-a216-ed9c14a4a38c"
            self.APP_ID = "97745337-cac6-4a5b-afc3-e65ace81c994"  # Android app ID
            self.BASIC_AUTHORIZATION = "Basic NGFiNjA2YTctY2VhNC00OGEwLWEyMTYtZWQ5YzE0YTRhMzhjOjBoYUZxWFRrS2t0Tktmemt4aFowYWt1MzFpNzRnMHlRRm01b2QybXo0TGRJNW1MWQ=="
            self.CFB = base64.b64decode(
                "SGGCDRvrzmRa2WTNFQPUaC1OsnAhQgPgcQETEfbY8abEjR/ICXK0p+Rayw5tHCGyiUA="
            )

        self.USER_API_URL: str = "https://" + self.BASE_URL + "/api/v1/user/"
        self.SPA_API_URL: str = "https://" + self.BASE_URL + "/api/v1/spa/"
        self.SPA_API_URL_V2: str = "https://" + self.BASE_URL + "/api/v2/spa/"
        self.CLIENT_ID: str = self.CCSP_SERVICE_ID
        self.PUSH_TYPE: str = "GCM"

    def _get_vehicle_headers(self, token: Token, vehicle: Vehicle) -> dict[str, Any]:
        return self._get_authenticated_headers(token)

    def login(
        self,
        username: str,
        password: str,
        pin: str | None = None,
    ) -> Token:
        stamp = self._get_stamp()
        device_id = self._get_device_id(stamp)
        cookies = self._get_cookies()
        # self._set_session_language(cookies)
        authorization_code = None
        try:
            authorization_code = self._get_authorization_code_with_redirect_url(
                username, password, cookies
            )
        except Exception:
            _LOGGER.debug(f"{DOMAIN} - get_authorization_code_with_redirect_url failed")

        if authorization_code is None:
            raise AuthenticationError("Login Failed")

        _, access_token, refresh_token, expires_in = self._get_access_token(
            authorization_code, stamp
        )
        if expires_in is not None:
            valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(
                seconds=int(expires_in)
            )
        else:
            valid_until = dt.datetime.now(dt.UTC) + LOGIN_TOKEN_LIFETIME

        return Token(
            username=username,
            password=password,
            access_token=access_token,
            refresh_token=refresh_token,
            device_id=device_id,
            valid_until=valid_until,
            pin=pin,
        )

    def update_vehicle_with_cached_state(self, token: Token, vehicle: Vehicle) -> None:
        url = self.SPA_API_URL + "vehicles/" + vehicle.id
        is_ccs2 = vehicle.ccu_ccs2_protocol_support != 0
        if is_ccs2:
            url += "/ccs2/carstatus/latest"
        else:
            url += "/status/latest"

        response = self.session.get(
            url,
            headers=self._get_authenticated_headers(
                token, vehicle.ccu_ccs2_protocol_support
            ),
        ).json()

        _LOGGER.debug(f"{DOMAIN} - get_cached_vehicle_status response: {response}")
        _check_response_for_errors(response)

        if is_ccs2:
            state = response["resMsg"]["state"]["Vehicle"]
            self._update_vehicle_properties_ccs2(vehicle, state)
            # The CCS2 status response embeds a stale cached location.
            # Override it with the more current /location/park endpoint.
            location = self._get_location(token, vehicle)
            if location and get_child_value(location, "coord.lat"):
                vehicle.location = (
                    get_child_value(location, "coord.lat"),
                    get_child_value(location, "coord.lon"),
                    parse_datetime(
                        get_child_value(location, "time"), self.data_timezone
                    ),
                )
        else:
            location = self._get_location(token, vehicle)
            self._update_vehicle_properties(
                vehicle,
                {
                    "status": response["resMsg"],
                    "vehicleLocation": location,
                },
            )

        if (
            vehicle.engine_type == ENGINE_TYPES.EV
            or vehicle.engine_type == ENGINE_TYPES.PHEV
        ):
            try:
                state = self._get_driving_info(token, vehicle)
            except Exception as e:
                # we don't know if all car types (ex: ICE cars) provide this
                # information. We also don't know what the API returns if
                # the info is unavailable. So, catch any exception and move on.
                _LOGGER.exception(
                    """Failed to parse driving info. Possible reasons:
                                    - incompatible vehicle (ICE)
                                    - new API format
                                    - API outage
                            """,
                    exc_info=e,
                )
            else:
                self._update_vehicle_drive_info(vehicle, state)

    def force_refresh_vehicle_state(self, token: Token, vehicle: Vehicle) -> None:
        is_ccs2 = vehicle.ccu_ccs2_protocol_support != 0
        if is_ccs2:
            self._force_refresh_vehicle_state_ccs2(token, vehicle)
        else:
            status = self._get_forced_vehicle_state(token, vehicle)
            location = self._get_location(token, vehicle)
            self._update_vehicle_properties(
                vehicle,
                {
                    "status": status,
                    "vehicleLocation": location,
                },
            )
        # Only call for driving info on cars we know have a chance of supporting it.
        # Could be expanded if other types do support it.
        if (
            vehicle.engine_type == ENGINE_TYPES.EV
            or vehicle.engine_type == ENGINE_TYPES.PHEV
        ):
            try:
                state = self._get_driving_info(token, vehicle)
            except Exception as e:
                # we don't know if all car types (ex: ICE cars) provide this
                # information. We also don't know what the API returns if
                # the info is unavailable. So, catch any exception and move on.
                _LOGGER.exception(
                    """Failed to parse driving info. Possible reasons:
                                    - incompatible vehicle (ICE)
                                    - new API format
                                    - API outage
                            """,
                    exc_info=e,
                )
            else:
                self._update_vehicle_drive_info(vehicle, state)

    def _force_refresh_vehicle_state_ccs2(self, token: Token, vehicle: Vehicle) -> None:
        """Force-refresh CCS2 state: wake the vehicle, wait, read the cached snapshot.

        GET /ccs2/carstatus (no /latest) wakes the vehicle but returns an async
        command envelope ({retCode, resCode, msgId}), not state — reading
        resMsg.state.Vehicle from it raised KeyError: 'resMsg' (kia_uvo #1786,
        #1806). Instead: wake, sleep for the car to report (~20s live-measured),
        then read the now-fresh cached /latest snapshot.

        The wake GET must return valid JSON; its body is discarded but errors
        propagate, so a failed wake does not fall through to a stale /latest apply.
        """
        headers = self._get_authenticated_headers(
            token, vehicle.ccu_ccs2_protocol_support
        )
        trigger_url = self.SPA_API_URL + "vehicles/" + vehicle.id + "/ccs2/carstatus"
        self.session.get(trigger_url, headers=headers).json()
        sleep(25)
        latest_url = trigger_url + "/latest"
        response = self.session.get(latest_url, headers=headers).json()
        _LOGGER.debug(
            f"{DOMAIN} - Force refresh CCS2 vehicle status response: {response}"
        )
        _check_response_for_errors(response)
        state = response["resMsg"]["state"]["Vehicle"]
        self._update_vehicle_properties_ccs2(vehicle, state)
        location = self._get_location(token, vehicle)
        if location and get_child_value(location, "coord.lat"):
            vehicle.location = (
                get_child_value(location, "coord.lat"),
                get_child_value(location, "coord.lon"),
                parse_datetime(get_child_value(location, "time"), self.data_timezone),
            )

    def _get_location(self, token: Token, vehicle: Vehicle) -> dict[str, Any] | None:
        url = self.SPA_API_URL + "vehicles/" + vehicle.id + "/location/park"

        try:
            response = self.session.get(
                url, headers=self._get_authenticated_headers(token)
            ).json()
            _LOGGER.debug(f"{DOMAIN} - _get_location response: {response}")
            _check_response_for_errors(response)
            return cast(dict[str, Any] | None, response["resMsg"])
        except Exception:
            _LOGGER.debug(f"{DOMAIN} - _get_location failed")
            return None

    def charge_port_action(
        self, token: Token, vehicle: Vehicle, action: CHARGE_PORT_ACTION
    ) -> str:
        payload: dict[str, Any]
        if vehicle.ccu_ccs2_protocol_support:
            # CCS2 vehicles (EV9, IONIQ 9, ...) ignore the legacy
            # /control/portdoor call: the gateway answers resCode 0000 but the
            # car never acts on it (hyundai_kia_connect_api#1684). The Kia
            # Connect AU app (com.kia.kiaconnect.aus) sends the charge port
            # door to /ccs2/control/portdoor with {"command": "open"|"close"}
            # and no deviceId. Vehicles without CCS2 keep the legacy request.
            url = (
                self.SPA_API_URL_V2
                + "vehicles/"
                + vehicle.id
                + "/ccs2/control/portdoor"
            )
            payload = {"command": action.value}
        else:
            # TODO: needs verification
            url = self.SPA_API_URL_V2 + "vehicles/" + vehicle.id + "/control/portdoor"
            payload = {"action": action.value, "deviceId": token.device_id}
        _LOGGER.debug(f"{DOMAIN} - Charge Port Action Request: {payload}")
        response = self.session.post(
            url, json=payload, headers=self._get_control_headers(token, vehicle)
        ).json()
        _LOGGER.debug(f"{DOMAIN} - Charge Port Action Response: {response}")
        _check_response_for_errors(response)
        return cast(str, response["msgId"])

    @_retry_on_device_id_error
    def _post_engine_command(
        self, token: Token, vehicle: Vehicle, payload: dict[str, Any]
    ) -> str:
        url = self.SPA_API_URL_V2 + "vehicles/" + vehicle.id + "/ccs2/control/engine"
        _LOGGER.debug(f"{DOMAIN} - Engine Action Request: {payload}")
        response = self.session.post(
            url, json=payload, headers=self._get_control_headers(token, vehicle)
        ).json()
        _LOGGER.debug(f"{DOMAIN} - Engine Action Response: {response}")
        _check_response_for_errors(response)
        return cast(str, response["msgId"])

    def _window_control_request(
        self, vehicle: Vehicle, options: WindowRequestOptions
    ) -> tuple[str, dict[str, Any]]:
        # CCS2 vehicles (EV9, Carnival, ...) ignore the legacy
        # /control/windowcurtain call: the gateway answers resCode 0000 but the
        # car never acts on it (kia_uvo#1633, #2073). The Kia Connect AU app
        # (com.kia.kiaconnect.aus) sends windows to
        # /ccs2/control/windowcurtain with seat-based keys (drvSeatWindow,
        # psgSeatWindow, rlSeatWindow, rrSeatWindow, rl/rrSeatWindowCurtain)
        # and drvSeatLoc; keys it doesn't set are left out. Values are
        # 0 = close, 1 = open, 2 = ventilate. Vehicles without CCS2 keep the
        # legacy endpoint and body.
        if not vehicle.ccu_ccs2_protocol_support:
            return super()._window_control_request(vehicle, options)
        drv_seat_loc = options.driver_seat_location or self._get_drv_seat_loc(vehicle)
        # front_left/front_right are physical sides; on RHD the driver's seat
        # (drvSeatWindow) is the front-right window.
        if drv_seat_loc == SEAT_LOCATION.RIGHT:
            drv_state, psg_state = options.front_right, options.front_left
        else:
            drv_state, psg_state = options.front_left, options.front_right
        seats = {
            "drvSeatWindow": drv_state,
            "psgSeatWindow": psg_state,
            "rlSeatWindow": options.back_left,
            "rrSeatWindow": options.back_right,
            "rlSeatWindowCurtain": options.rear_left_curtain,
            "rrSeatWindowCurtain": options.rear_right_curtain,
        }
        payload: dict[str, Any] = {
            key: state.value for key, state in seats.items() if state is not None
        }
        payload["drvSeatLoc"] = drv_seat_loc
        return "ccs2/control/windowcurtain", payload

    def start_climate(
        self, token: Token, vehicle: Vehicle, options: ClimateRequestOptions
    ) -> str:
        # CCS2 ICE vehicles use /ccs2/control/engine; the temperature endpoint
        # rejects them with resCode 4005.
        if not (
            vehicle.engine_type == ENGINE_TYPES.ICE
            and vehicle.ccu_ccs2_protocol_support
        ):
            return super().start_climate(token, vehicle, options)
        payload: dict[str, Any] = {
            "command": "start",
            "ignitionDuration": 5 if options.duration is None else options.duration,
            "hvacCtrl": 0 if options.climate is False else 1,
            "windshieldFrontDefogState": bool(options.defrost),
            "drvSeatLoc": self._get_drv_seat_loc(vehicle),
        }
        # The app sends the setpoint as a string, and only with HVAC on.
        if options.set_temp is not None and options.climate is not False:
            # "LO" and "HI" (maximum cooling/heating) are setpoints, not numbers.
            payload["hvacTemp"] = (
                options.set_temp
                if options.set_temp in ("LO", "HI")
                else str(float(options.set_temp))
            )
            payload["hvacTempType"] = (
                1 if options.hvac_temp_type is None else options.hvac_temp_type
            )
            payload["tempUnit"] = "C"
        return self._post_engine_command(token, vehicle, payload)

    def stop_climate(self, token: Token, vehicle: Vehicle) -> str:
        if not (
            vehicle.engine_type == ENGINE_TYPES.ICE
            and vehicle.ccu_ccs2_protocol_support
        ):
            return super().stop_climate(token, vehicle)
        return self._post_engine_command(token, vehicle, {"command": "stop"})

    def _get_drv_seat_loc(self, vehicle: Vehicle) -> SEAT_LOCATION:
        """Australia uses RHD vehicles regardless of the odometer unit."""
        return SEAT_LOCATION.RIGHT

    def _get_cookies(self) -> dict[str, Any]:
        # Get Cookies #
        url = (
            self.USER_API_URL
            + "oauth2/authorize?response_type=code&client_id="
            + self.CLIENT_ID
            + "&redirect_uri="
            + "https://"
            + self.BASE_URL
            + "/api/v1/user/oauth2/redirect&lang=en"
        )

        _LOGGER.debug(f"{DOMAIN} - Get cookies request: {url}")
        session = ApiImplSession()
        _ = session.get(url)
        return cast(dict[str, Any], session.cookies.get_dict())

    def _get_access_token(
        self, authorization_code: str, stamp: str
    ) -> tuple[str, str, str, Any]:
        # Get Access Token #
        url = self.USER_API_URL + "oauth2/token"
        headers = {
            "Authorization": self.BASIC_AUTHORIZATION,
            "Stamp": stamp,
            "Content-type": "application/x-www-form-urlencoded",
            "Host": self.BASE_URL,
            "Connection": "close",
            "Accept-Encoding": "gzip, deflate",
            "User-Agent": USER_AGENT_OK_HTTP,
        }

        data = (
            "grant_type=authorization_code&redirect_uri=https%3A%2F%2F"
            + self.BASE_URL
            + "%2Fapi%2Fv1%2Fuser%2Foauth2%2Fredirect&code="
            + authorization_code
        )
        response = self.session.post(url, data=data, headers=headers)
        response = response.json()

        token_type = response["token_type"]
        access_token = token_type + " " + response["access_token"]
        # Keep the refresh token verbatim: the oauth2/token refresh_token grant
        # rejects "Bearer "-prefixed values and access tokens in the
        # refresh_token slot with 4002 (kia_uvo #1778).
        refresh_token = response["refresh_token"]
        expires_in = response.get("expires_in")
        return token_type, access_token, refresh_token, expires_in

    def _refresh_access_token_headers(self) -> dict[str, str]:
        """AU requires the Stamp header on the refresh_token grant."""
        return {"Stamp": self._get_stamp()}
