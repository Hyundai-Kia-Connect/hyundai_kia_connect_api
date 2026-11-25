"""KiaCciApiEU.py — Kia EU CCI/GSPA API.

Kia-specific EU implementation inheriting the OneApp (CCI) login flow,
vehicle listing, and the GSPA secure-request layer from ``GspaApiEU``.
This module keeps Kia brand constants. Remote actions are gated: only
live-verified endpoints pass (GSPA_VERIFIED_ENDPOINTS); force refresh
wakes the car and waits for a newer stored-status. Kia EU CCI remote
control beyond the verified set awaits live verification (D6). Cached-state parsing
uses the shared CCS2 property parser (moved to ``GspaApiEU``): the Kia
stored-status envelope and vehicle state tree match the Hyundai shape
(confirmed live on a real EV6). Extended reads (driving info, history,
breakdowns, DTC) are Hyundai-specific parsers and are intentionally
not present on Kia; they are added once live fixtures from a real Kia
vehicle confirm their payload shapes.
"""

import logging
from typing import Any

from .driving_insight_eu import DrivingInsightMixin
from .exceptions import APIError
from .GspaApiEU import GspaApiEU
from .mqtt_service_hub_eu import MqttServiceHubMixin
from .Token import Token
from .Vehicle import Vehicle

_LOGGER = logging.getLogger(__name__)


class KiaCciApiEU(DrivingInsightMixin, MqttServiceHubMixin, GspaApiEU):
    """Kia EU CCI/GSPA API.

    Uses the CCI login flow (OneApp client_id 01b36c86) confirmed on
    production endpoints. Login, token lifecycle, and the GSPA
    secure-request layer are inherited from ``GspaApiEU``. GSPA
    remote control ships through the verified-endpoint gate
    (GSPA_VERIFIED_ENDPOINTS): door lock/unlock (granular per-action
    endpoints plus the legacy "door" shape), climate start/stop, lamp,
    hazard lights, horn + hazard and charge start/stop — each
    confirmed live on EU vehicles in the 2026-10 vehicle run (EV6,
    EV3, eNiro 2021, Inster 2026); the remaining commands still raise
    NotImplementedError until live verification. Action-status
    polling returns PENDING on this backend and stays gated; command
    outcomes arrive via the push channel or the cached state read.
    """

    SW_UPDATE_PORTAL_BRAND_CODE = "KM"

    # Door lock and unlock via the shared "door" endpoint +
    # {"command": "close"/"open"} live-proven on a Kia PV5 (2026-09-19):
    # 202 S 202-000, fresh stored-status 7 s (lock) / 4 s (unlock)
    # after sending. The vehicle re-locks itself after ~30 s if no door
    # is opened. Climate start/stop via the "temperature" endpoint also
    # live-proven on the same PV5 (2026-09-19): 202 S 202-000 both
    # directions, reaction ~5 s awake / ~21 s from sleep. tempUnit must
    # be a string ("C"/"F"); the int form is rejected with 400-002, and
    # without tempUnit/hvacTempType the backend applies the car's
    # stored set point instead of the requested one. Lamp all-off via
    # the "lamp" endpoint live-proven on a Kia EV6 (2026-09-23): 202
    # APPLIED with the stored-status lastUpdateTime advancing, and
    # prewakeup accepted with HTTP 202 on the same vehicle. Prewakeup is
    # inherited from GspaApiEU (brand-neutral raw POST with the standard
    # bearer headers — confirmed shape {"action": "prewakeup"}).
    # Verified endpoints (2026-10 vehicle run: EV6, EV3, eNiro 2021,
    # Inster 2026; doors+climate+lamp also on the earlier PV5/EV6 runs):
    # hazard lights("light"), horn+hazard("hornlight"), charge start/stop,
    # and windows via the scope-based "windowcurtain" endpoint (accepted
    # with a polling SID and confirmed on the car, EV6 2026-10-18; Hyundai
    # parity: IONIQ 5, Tucson PHEV, Kona 2025). Scope commands only.
    # Charge limits and charging current live-proven on a Kia PV5 (2026,
    # 2026-10-20): 202 S 202-000, applied values confirmed in the stored
    # status (TargetSoC.Quick/Standard follow the plugType 0=DC/1=AC
    # mapping; ElectricCurrentLevel.State 2 -> 1 for 100 %). Both use the
    # bearer auth mode and need no cable connected.
    # V2L discharge limit, charge alarm and the flat reservation-charge
    # body live-proven on the same PV5 (2026-10-22): 202 with the stored
    # fields following (VehicleToLoad.DischargeLimitation.SoC 20 -> 30,
    # Setting.CompleteAlarm flags, Reservation.OffPeakTime 12:00-12:30 ->
    # 12:00-13:00). Bearer-only as well.
    # reservation-hvac live-proven on a PV5 (2026-10-31): 202-000 with
    # 22/22 Reservation.Departure fields following.
    GSPA_VERIFIED_ENDPOINTS = frozenset(
        {
            "door",
            "door-lock",
            "door-unlock",
            "temperature",
            "lamp",
            "light",
            "hornlight",
            "charge",
            "windowcurtain",
            "charge-target",
            "charging-current",
            "discharge-limit",
            "charge-alarm",
            "reservation-charge",
            "reservation-hvac",
        }
    )

    def _parse_vehicles_from_cci(self, data: dict[str, Any]) -> list[Vehicle]:
        vehicles = super()._parse_vehicles_from_cci(data)
        for vehicle in vehicles:
            vehicle.supports.window_control = True
        return vehicles

    # Action-status polling on the EU CCI backend returned PENDING for
    # every poll across the 2026-10 vehicle run (brand-independent), so
    # check_action_status stays gated in this region: outcomes reach the
    # integration through vehicle-status pushes or the cached state read.
    # Observed per command on EV6, EV3, eNiro, I5, Tucson and IONIQ 6.

    # Push (Service Hub) REST base, live-probed on production.
    SERVICE_HUB_BASE = "egw-svchub-ccs-k-eu.eu-central.hmgmobility.com:31010"

    CCSP_CLIENT_SERVICE_ID = "01b36c86-79e8-486c-8009-15f2ad88d670"
    PUSH_PROVIDER_ID = "3863bdda-b753-4edb-9fbf-38288a353fe1"

    # Brand constants (Kia OneApp EU, confirmed on production endpoints).
    ONEAPP_CLIENT_ID = "01b36c86-79e8-486c-8009-15f2ad88d670"
    ONEAPP_REDIRECT_URI = "https://oneapp.kia.com/redirect"
    CCI_API_URL = "https://cci-api-eu.kia.com"
    CCI_PACKAGE_ID = "com.kia.oneapp.eu"
    GSPA_BASE_URL = "https://gspa-ccs-eu.kia.com/"
    LOGIN_FORM_HOST = "https://idpconnect-eu.kia.com"
    CIPHER_BRAND = "kia"
    REQUEST_ID_HEADER = "X-Request-Id"
    DEVICE_ID_HEADER = "X-Userdevice-Id"

    # Driving Insight reads, live-verified on a PV5 by the #1319/#1320
    # reporter.
    DI_BASE_URL = "https://apigw-eu.hmg-corp.io/di-kia-eu/v0100"
    DRIVING_INSIGHT_VERIFIED = True

    def update_vehicle_with_cached_state(self, token: Token, vehicle: Vehicle) -> None:
        """Fetch GSPA stored-status and update vehicle properties.

        Same response shape as Hyundai EU CCI (``state.Vehicle`` in CCS2
        nested format), so the shared CCS2 property parser applies.
        Unlike the Hyundai implementation, driving info and history are
        not fetched: on Kia these endpoints currently fail server-side
        (confirmed live on a real EV6), so a cached-state update stays
        limited to stored-status plus the GSPA location stored-status
        fallback for vehicles with no Location node, plus the cached
        GSPA server reads (software-version/OTA/valet, live on a PV5 in
        #1320).
        """
        if not (token.access_token or token.exchangeable_token):
            raise APIError("No CCS token — cannot fetch GSPA stored-status")
        data = self.get_stored_status(token, vehicle)
        if not data:
            raise APIError("GSPA stored-status returned no data")
        self._apply_stored_status(token, vehicle, data)
        self._update_vehicle_gspa_data(token, vehicle)
        self._update_di_data(token, vehicle)

    # ------------------------------------------------------------------
    # Door control (Kia per-action endpoints)
    #
    # Confirmed endpoints (Kia OneApp request dispatch + live):
    #   POST /gspa/v1/remote/vehicles/{carId}/door              {"command": "close" | "open"}
    #   POST /gspa/v1/remote/vehicles/{carId}/door-lock          {"command": "set"}
    #   POST /gspa/v1/remote/vehicles/{carId}/door-unlock        {"command": "set"}
    #   POST /gspa/v1/remote/vehicles/{carId}/door-lock-safety   {"command": "set"} — untested
    #   POST /gspa/v1/remote/vehicles/{carId}/door-unlock-safety {"command": "set"} — untested
    # The action lives in the endpoint; bodies are case-sensitive
    # ("lock"/"LOCK"/"CLOSE" are rejected with 400-002, live-verified on
    # a PV5). Both lock and unlock are live-proven on a PV5
    # (2026-09-19): door + close/open and door-lock/door-unlock + set
    # all returned 202 S 202-000 with a fresh stored-status 4-7 s
    # after. The SID shape is endpoint-independent (short msgId or
    # UUID, alternating between runs). lock_action covers both
    # directions via the shared "door" endpoint; the safety variants
    # stay gated until live-verified (D6).
    # ------------------------------------------------------------------
