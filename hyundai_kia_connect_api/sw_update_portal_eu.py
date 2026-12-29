"""sw_update_portal_eu.py — infotainment updates, EU update portal.

``POST {host}/api/search/vin`` is the public per-VIN catalog behind the
update.hyundai.com and update.kia.com owner pages (no authentication;
works without a subscription). It tracks ccNC pendrive updates only —
the ECU/OTA wire fields (``needUpdate``, ota-updates) are a separate
surface. Brand codes HM (Hyundai) and KM (Kia) are live-verified
2026-12-24, GN (Genesis) 2026-12-25 — all on the shared host.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

import requests

from .const import DOMAIN
from .utils import int_or_none, raise_for_http_status
from .Vehicle import Vehicle

_LOGGER = logging.getLogger(DOMAIN)


class SwUpdatePortalMixin:
    """Look up pendrive infotainment updates for the VIN on the public
    EU update catalog; hosts without a verified brand code skip the read.
    """

    SW_UPDATE_PORTAL_HOST: str | None = None
    SW_UPDATE_PORTAL_BRAND_CODE: str | None = None

    def update_sw_update_info(self, vehicle: Vehicle) -> None:
        """Refresh ``vehicle.sw_update_*`` from the public catalog."""

        if not self.SW_UPDATE_PORTAL_BRAND_CODE:
            return
        response = requests.post(
            f"{self.SW_UPDATE_PORTAL_HOST}/api/search/vin",
            json={
                "commonCode": {
                    "brand": self.SW_UPDATE_PORTAL_BRAND_CODE,
                    "reg": "EU",
                    "lang": "EN",
                },
                "vin": vehicle.VIN or "",
            },
            timeout=(5, 30),
        )
        raise_for_http_status(response, "sw update portal")
        answer = response.json()
        available, target = self._parse_sw_update_answer(
            answer, vehicle.software_version
        )
        vehicle.sw_update_available = available
        vehicle.sw_update_target = target
        vehicle.sw_update_last_updated_at = dt.datetime.now(dt.UTC)
        _LOGGER.debug(
            f"{DOMAIN} - sw update portal answer: available={available}, "
            f"target={target}"
        )

    @staticmethod
    def _parse_sw_update_answer(
        answer: dict[str, Any], current_version: str | None
    ) -> tuple[bool | None, str | None]:
        """Resolve the availability and pendrive target from a catalog answer.

        Availability is only decidable when the catalog knows the car's
        current version (``usrSwVersion``) to compare the published rows
        against; inner statuses other than 200 (e.g. 4413, no vehicle for
        the VIN) and versions the catalog does not know both answer None.
        """
        if answer.get("status") != 200:
            return None, None
        entries = answer.get("data")
        if not isinstance(entries, list):
            return None, None
        entry = next(
            (
                e
                for e in entries
                if isinstance(e, dict) and e.get("usrSwVersion") == current_version
            ),
            None,
        )
        if entry is None or entry.get("usrSwVersion") is None:
            if current_version:
                # The catalog never learned this build (stale catalog entry):
                # published targets settle it — the car already runs one.
                published = {
                    sw_ver
                    for e in entries
                    if isinstance(e, dict)
                    for info in e.get("swInfo", [])
                    if isinstance(info, dict) and info.get("downYn") == "Y"
                    for sw_ver in (info.get("swVer") or [])
                    if isinstance(sw_ver, str)
                }
                if current_version in published:
                    return False, None
            return None, None
        # The catalog lists every model-year binary for the gen (ERT/Lite vs
        # EUR, KN25/26/27 suffixes): they are sibling-car files at the same
        # build. An update is a row built NEWER than the car's own build —
        # the trailing dot segment (e.g. 260828), not a string difference.
        current_build = int_or_none(
            str(entry.get("usrSwVersion", "")).rsplit(".", 1)[-1]
        )
        targets = [
            sw_ver
            for info in entry.get("swInfo", [])
            if isinstance(info, dict) and info.get("downYn") == "Y"
            for sw_ver in (info.get("swVer") or [])
            if isinstance(sw_ver, str)
            and (sw_build := int_or_none(sw_ver.rsplit(".", 1)[-1])) is not None
            and current_build is not None
            and sw_build > current_build
        ]
        if not targets:
            return False, None
        pick = next(
            (t for t in targets if ".EUR." in t and "_Lite" not in t), targets[0]
        )
        return True, pick
