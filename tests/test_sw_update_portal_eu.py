"""Portal-backed infotainment update availability (EU CCI classes)."""

import json
from pathlib import Path
from unittest.mock import patch

from hyundai_kia_connect_api.HyundaiCciApiEU import HyundaiCciApiEU
from hyundai_kia_connect_api.Vehicle import Vehicle

FIXTURES = Path(__file__).parent / "fixtures" / "sw_updates"


def _answer(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _hyundai() -> HyundaiCciApiEU:
    return HyundaiCciApiEU(9, 2, "en")


def _vehicle() -> Vehicle:
    return Vehicle(id="VEHICLE-1", VIN="TESTVIN0000000001")


def test_sw_update_available_pins_the_capable_capture() -> None:
    """The Santa Fe capture answers True with the .EUR. pendrive target."""
    api = _hyundai()
    vehicle = _vehicle()
    vehicle.software_version = "MX5.EUR.ccNC.001.002.260312"
    with patch(
        "hyundai_kia_connect_api.sw_update_portal_eu.requests.post",
        return_value=_json_response(_answer("sw_update_available.json")),
    ):
        api.update_sw_update_info(vehicle)
    assert vehicle.sw_update_available is True
    assert vehicle.sw_update_target == "MX5.EUR.ccNC.001.002.260828"


def test_sw_update_unversioned_stays_unknown() -> None:
    """The MY2027 Sportage capture: the portal does not know the car's
    version, so the comparison is impossible and the fields stay None."""
    api = _hyundai()
    vehicle = Vehicle(id="VEHICLE-1", VIN="TESTVIN0000000002")
    with patch(
        "hyundai_kia_connect_api.sw_update_portal_eu.requests.post",
        return_value=_json_response(_answer("sw_update_unversioned.json")),
    ):
        api.update_sw_update_info(vehicle)
    assert vehicle.sw_update_available is None
    assert vehicle.sw_update_target is None


def test_sw_update_unpublished_stays_unknown() -> None:
    """No swInfo rows for the gen: the portal publishes nothing for it."""
    api = _hyundai()
    vehicle = Vehicle(id="VEHICLE-1", VIN="TESTVIN0000000003")
    with patch(
        "hyundai_kia_connect_api.sw_update_portal_eu.requests.post",
        return_value=_json_response(_answer("sw_update_unregistered.json")),
    ):
        api.update_sw_update_info(vehicle)
    assert vehicle.sw_update_available is None
    assert vehicle.sw_update_target is None


def test_sw_update_unknown_vin_stays_unknown() -> None:
    """Inner status 4413 (no vehicle for the VIN) answers nothing."""
    api = _hyundai()
    vehicle = Vehicle(id="VEHICLE-1", VIN="TESTVIN0000000009")
    with patch(
        "hyundai_kia_connect_api.sw_update_portal_eu.requests.post",
        return_value=_json_response(_answer("sw_update_unknown_vin.json")),
    ):
        api.update_sw_update_info(vehicle)
    assert vehicle.sw_update_available is None
    assert vehicle.sw_update_target is None


def test_gen_anchor_uses_the_current_software_version() -> None:
    """The gen whose usrSwVersion matches vehicle.software_version is the
    catalog anchor; the parser compares the .EUR. target against it."""
    answer = _answer("sw_update_available.json")
    api = _hyundai()
    vehicle = _vehicle()
    vehicle.software_version = "MX5.EUR.ccNC.001.002.260828"
    with patch(
        "hyundai_kia_connect_api.sw_update_portal_eu.requests.post",
        return_value=_json_response(answer),
    ):
        api.update_sw_update_info(vehicle)
    assert vehicle.sw_update_available is False
    assert vehicle.sw_update_target is None


def test_sw_update_last_updated_set_on_every_answered_call() -> None:
    """The timestamp records each completed portal call, whatever the
    fields resolved to (the caller's cadence control)."""
    api = _hyundai()
    vehicle = _vehicle()
    vehicle.software_version = "MX5.EUR.ccNC.001.002.260312"
    assert vehicle.sw_update_last_updated_at is None
    with patch(
        "hyundai_kia_connect_api.sw_update_portal_eu.requests.post",
        return_value=_json_response(_answer("sw_update_unversioned.json")),
    ):
        api.update_sw_update_info(vehicle)
    assert vehicle.sw_update_available is None
    assert vehicle.sw_update_last_updated_at is not None


def test_unmapped_brand_skips_the_portal() -> None:
    """No host/brand code: the read is skipped and the fields stay None."""
    api = _hyundai()
    api.SW_UPDATE_PORTAL_BRAND_CODE = None
    vehicle = _vehicle()
    with patch("hyundai_kia_connect_api.sw_update_portal_eu.requests.post") as post:
        api.update_sw_update_info(vehicle)
    post.assert_not_called()
    assert vehicle.sw_update_available is None


def _json_response(body: dict):
    from unittest.mock import MagicMock

    response = MagicMock()
    response.status_code = 200
    response.json.return_value = body
    return response


def test_sw_update_already_current_answers_false() -> None:
    """The IONIQ 5 N capture: the catalog version equals the published
    target, so there is nothing newer to download."""
    api = _hyundai()
    vehicle = Vehicle(id="VEHICLE-1", VIN="TESTVIN0000000004")
    vehicle.software_version = "NE1KN.EUR.ccNC.001.002.260828"
    with patch(
        "hyundai_kia_connect_api.sw_update_portal_eu.requests.post",
        return_value=_json_response(_answer("sw_update_already_current.json")),
    ):
        api.update_sw_update_info(vehicle)
    assert vehicle.sw_update_available is False
    assert vehicle.sw_update_target is None
