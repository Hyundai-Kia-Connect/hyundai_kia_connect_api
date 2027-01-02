"""CCI auth helpers shared by the EU OneApp/CCI login flows.

KiaUvoApiEU (region 1, CCAPI vehicle endpoints) and GspaApiEU (region 9,
GSPA vehicle endpoints) log in through the same cci-api-eu host. The
header builders and token exchanges below were duplicated in both classes;
they live here so a fix to the gate handling lands in both regions at once.

The host class provides CCI_API_URL, CCI_DOMAIN_API_URL, CCI_PACKAGE_ID,
the _cci_client_* identity attributes, LANGUAGE, brand and data_timezone.
"""

import base64
import datetime as dt
import json
import logging
from typing import Any

import requests

from .cci_fingerprint import (
    build_fp_headers,
    client_name_for_brand,
    compute_x_fingerprint,
    is_gate_rejection,
)
from .const import (
    BRANDS,
    CCI_MIN_LOGIN_INTERVAL_SECONDS,
    CCI_TOKEN_REFRESH_MARGIN_SECONDS,
    CCI_TOKEN_ROTATION_FLOOR_SECONDS,
    DOMAIN,
    USER_AGENT_OK_HTTP,
)
from .exceptions import (
    AuthenticationCciTokenExchangeError,
    AuthenticationCcsTokenExchangeError,
    ServiceTemporaryUnavailable,
)

_LOGGER = logging.getLogger(__name__)


class CciAuthMixin:
    """CCI header builders and auth-code / CCS token exchanges."""

    CCI_API_URL: str
    CCI_PACKAGE_ID: str
    LANGUAGE: str
    brand: int
    data_timezone: dt.tzinfo
    _cci_client_name: str
    _cci_client_version: str
    _cci_client_os_version: str
    _cci_notification_provider: str
    _cci_last_login: dt.datetime | None = None
    _cci_refresh_error: str | None = None

    @property
    def CCI_DOMAIN_API_URL(self) -> str:
        return self.CCI_API_URL + "/domain/api/"

    @staticmethod
    def _raise_for_server_error(resp: requests.Response, step: str) -> None:
        """An HTTP 5xx is a server-side error, not a credentials problem."""
        if resp.status_code >= 500:
            raise ServiceTemporaryUnavailable(
                f"{step} failed: HTTP {resp.status_code} — {resp.text[:200]}"
            )

    @staticmethod
    def _cci_session_end(non_ccs_refresh_token: str | None) -> dt.datetime | None:
        """exp of the nonCcsRefreshToken, or None if it carries none.

        The server ends a password-created CCI session there: refreshes never
        extend it past login + 4 h, and the next refresh answers 9034 (#1338).
        Read without signature check; it only schedules the next login.
        """
        try:
            part = (non_ccs_refresh_token or "").split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
            return dt.datetime.fromtimestamp(int(claims["exp"]), dt.UTC)
        except (IndexError, KeyError, TypeError, ValueError, OverflowError, OSError):
            return None

    def _cci_cap_valid_until(
        self, ccs_valid_until: dt.datetime, non_ccs_refresh_token: str | None
    ) -> dt.datetime:
        """Pull valid_until in so the token is re-checked before the session ends."""
        session_end = self._cci_session_end(non_ccs_refresh_token)
        if session_end is None:
            return ccs_valid_until
        now = dt.datetime.now(dt.UTC)
        capped = min(
            ccs_valid_until,
            session_end - dt.timedelta(seconds=CCI_TOKEN_REFRESH_MARGIN_SECONDS),
        )
        return max(capped, now + dt.timedelta(seconds=CCI_TOKEN_ROTATION_FLOOR_SECONDS))

    def _cci_login_done(self) -> None:
        self._cci_last_login = dt.datetime.now(dt.UTC)
        self._cci_refresh_error = None

    def _cci_login_allowed(self) -> bool:
        """Whether the last login is long enough ago for an automatic one."""
        return self._cci_last_login is None or dt.datetime.now(
            dt.UTC
        ) - self._cci_last_login >= dt.timedelta(seconds=CCI_MIN_LOGIN_INTERVAL_SECONDS)

    def _cci_raise_if_login_on_hold(self) -> None:
        """After a failed refresh, send nothing until the next login is allowed.

        kia_uvo retries every 60 s, so repeating the refresh would add requests.
        """
        if self._cci_refresh_error and not self._cci_login_allowed():
            raise ServiceTemporaryUnavailable(
                f"CCI token refresh failed ({self._cci_refresh_error}), next login "
                f"at the earliest {CCI_MIN_LOGIN_INTERVAL_SECONDS // 60} min after "
                "the last one"
            )

    def _cci_timezone_offset(self) -> str:
        """Current UTC offset of the data timezone as '+HH:MM'."""
        aware = dt.datetime.now(dt.UTC).astimezone(self.data_timezone)
        off = aware.strftime("%z")  # e.g. +0200
        return f"{off[:3]}:{off[3:]}" if off else "+00:00"

    def _cci_fp_headers(self, device_id: str, body: str = "") -> dict[str, Any]:
        """Header set for the fingerprint-gated CCI endpoints (see #1888).

        The gate validates the X-Fingerprint HMAC against the client identity
        in these headers, so this uses the live-verified OneApp build identity
        (cci_fingerprint module constants), not the legacy CCI header values.
        Pass the exact request body so the signature covers it.
        """
        headers = build_fp_headers(
            package_id=self.CCI_PACKAGE_ID,
            client_name=client_name_for_brand(self.brand),
            device_id=device_id,
            locale=self.LANGUAGE,
            timezone=self._cci_timezone_offset(),
            brand_label=BRANDS[self.brand],
        )
        ts = str(int(dt.datetime.now(dt.UTC).timestamp() * 1000))
        headers["X-Timestamp"] = ts
        headers["X-Fingerprint"] = compute_x_fingerprint(headers, self.brand, body)
        return headers

    def _get_cci_headers(
        self,
        device_id: str,
        cci_access_token: str | None = None,
        non_ccs_token: str | None = None,
        exchangeable_token: str | None = None,
        content_type: str | None = None,
    ) -> dict[str, Any]:
        """Headers for the legacy (unsigned) CCI API routes.

        - Authentication: raw nonCcsToken (no Bearer prefix)
        - authorization: "Bearer " + CCI accessToken
        - exchangeable-token / non-ccs-token (kebab-case)
        """
        headers = {
            "client-id": self.CCI_PACKAGE_ID,
            "client-name": self._cci_client_name,
            "client-version": self._cci_client_version,
            "client-os-code": "ios",
            "client-os-version": self._cci_client_os_version,
            "client-device-id": device_id or "",
            "client-device-model": "iPhone",
            "client-notification-provider-type": self._cci_notification_provider,
            "locale": self.LANGUAGE.upper(),
            "timezone": self._cci_timezone_offset(),
            "Accept": "application/json",
            "Accept-Language": self.LANGUAGE,
            "User-Agent": USER_AGENT_OK_HTTP,
        }
        if non_ccs_token is not None:
            headers["Authentication"] = non_ccs_token
        if cci_access_token is not None:
            cci_access_token = cci_access_token.removeprefix("Bearer ").strip()
            headers["authorization"] = f"Bearer {cci_access_token}"
        if exchangeable_token is not None:
            headers["exchangeable-token"] = exchangeable_token
            headers["non-ccs-token"] = non_ccs_token or ""
        if content_type:
            headers["Content-Type"] = content_type
        else:
            headers["Content-Length"] = "0"
        return headers

    def _exchange_auth_code_for_cci_tokens(
        self, device_id: str, auth_code: str
    ) -> dict[str, Any]:
        """POST the auth code for CCI tokens and return the token payload.

        All EU OneApp auth endpoints are fingerprint-gated (2026-10-14):
        /auth/v1/token with the signed X-Fingerprint identity headers goes
        first; the legacy domain/api exchange runs as fallback so a gate
        rollback keeps working.
        """
        resp = self._fp_exchange_auth_code(device_id, auth_code)
        if resp.status_code != 200 and is_gate_rejection(resp.status_code, resp.text):
            _LOGGER.error(
                f"{DOMAIN} - Fingerprint gate rejected the signed auth-code "
                f"exchange (HTTP {resp.status_code}); fell back to the legacy "
                "route. This fallback is transitional - report this log so "
                "the fallback can be removed"
            )
            resp = self._legacy_exchange_auth_code(device_id, auth_code)
        self._raise_for_server_error(resp, "CCI token exchange")
        if resp.status_code != 200:
            raise AuthenticationCciTokenExchangeError(
                f"CCI token exchange failed: HTTP {resp.status_code} — "
                f"{resp.text[:200]}. This may indicate an API change."
            )
        payload: dict[str, Any] = resp.json()
        return payload

    def _legacy_exchange_auth_code(
        self, device_id: str, auth_code: str
    ) -> requests.Response:
        """POST code to the legacy domain/api exchange (no fingerprint)."""
        headers = self._get_cci_headers(device_id)
        return requests.post(
            f"{self.CCI_DOMAIN_API_URL}v1/auth/token",
            params={"code": auth_code},
            headers=headers,
            timeout=(5, 30),
        )

    def _fp_exchange_auth_code(
        self, device_id: str, auth_code: str
    ) -> requests.Response:
        """POST code to the fingerprint-gated /auth/v1/token exchange."""
        return requests.post(
            f"{self.CCI_API_URL}/auth/v1/token",
            params={"code": auth_code},
            headers=self._cci_fp_headers(device_id),
            timeout=(5, 30),
        )

    def _exchange_ccs_token(
        self,
        device_id: str,
        cci_access_token: str,
        non_ccs_token: str,
        exchangeable_token: str,
        service_type: str = "CCS",
    ) -> tuple[str, dt.datetime]:
        """Exchange a CCI access token for a service token (token-exchange).

        The token-exchange endpoint is fingerprint-gated like the other /auth
        endpoints (unsigned calls answer 9035, field-verified 2026-10-14 on
        Hyundai): the signed primary carries the CCI token headers on the
        OneApp identity, the legacy domain/api route runs unsigned as
        fallback. service_type carries the exchange family: "CCS" (the
        default CCS token) or "DI" (Driving Insight, live-verified
        2026-11-23 on Hyundai EU CCI).

        The CCS token is accepted as a Bearer access_token by the legacy
        ccapi:8080 endpoints (region 1) and the GSPA REST endpoints
        (region 9). Returns (access_token, valid_until) for the requested
        service token family.
        """
        headers = self._cci_fp_headers(device_id)
        headers["authorization"] = (
            "Bearer " + (cci_access_token or "").removeprefix("Bearer ").strip()
        )
        headers["Authentication"] = non_ccs_token or ""
        if exchangeable_token:
            headers["exchangeable-token"] = exchangeable_token
            headers["non-ccs-token"] = non_ccs_token or ""
        resp = requests.post(
            f"{self.CCI_API_URL}/auth/v1/token-exchange",
            params={"serviceType": service_type},
            headers=headers,
            timeout=(5, 30),
        )
        if resp.status_code != 200 and is_gate_rejection(resp.status_code, resp.text):
            _LOGGER.error(
                f"{DOMAIN} - Fingerprint gate rejected the signed "
                f"{service_type} token-exchange (HTTP {resp.status_code}); fell "
                "back to the legacy route. This fallback is transitional "
                "- report this log so the fallback can be removed"
            )
            headers = self._get_cci_headers(
                device_id,
                cci_access_token=cci_access_token,
                non_ccs_token=non_ccs_token,
                exchangeable_token=exchangeable_token,
            )
            resp = requests.post(
                f"{self.CCI_DOMAIN_API_URL}v1/auth/token-exchange",
                params={"serviceType": service_type},
                headers=headers,
                timeout=(5, 30),
            )
        self._raise_for_server_error(resp, "CCS token exchange")
        if resp.status_code != 200:
            raise AuthenticationCcsTokenExchangeError(
                f"{service_type} token exchange failed: HTTP {resp.status_code} "
                f"with {resp.text[:200]}. This may indicate an API change."
            )
        data = resp.json()
        service_token = data.get("accessToken") or data.get("ccsAccessToken") or ""
        if not service_token:
            raise AuthenticationCcsTokenExchangeError(
                f"{service_type} token exchange returned no accessToken: "
                f"{resp.text[:200]}"
            )
        # expiresTime is the token TTL in seconds, not an epoch. Treat it
        # as a relative duration from now; fall back to +1h. Observed values:
        # 86400 (24h) in older captures, 3600 (1h) live 2026-10-30 on both EU
        # regions (Hyundai/Kia), and 3600 for serviceType=DI (live
        # 2026-11-23 on Hyundai).
        expires_in = data.get("expiresTime")
        if expires_in:
            ttl = int(expires_in) - CCI_TOKEN_REFRESH_MARGIN_SECONDS
        else:
            ttl = 3600 - CCI_TOKEN_REFRESH_MARGIN_SECONDS
        service_valid_until = dt.datetime.now(dt.UTC) + dt.timedelta(
            seconds=max(ttl, CCI_TOKEN_ROTATION_FLOOR_SECONDS)
        )
        return service_token, service_valid_until
