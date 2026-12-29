import datetime as dt

import pytest

from hyundai_kia_connect_api.ApiImpl import ApiImpl
from hyundai_kia_connect_api.const import OTP_NOTIFY_TYPE
from hyundai_kia_connect_api.exceptions import (
    AuthenticationError,
    UnsupportedControlError,
)
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle
from hyundai_kia_connect_api.VehicleManager import VehicleManager


class DummyApi(ApiImpl):
    def __init__(self):
        super().__init__()
        self.login_calls = 0

    def login(self, username, password, token=None, otp_handler=None, pin=None):
        self.login_calls += 1
        return Token(
            username=username,
            password=password,
            valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1),
        )

    def get_vehicles(self, token):
        return []

    def refresh_vehicles(self, token, vehicles):
        return vehicles


def test_check_and_refresh_token_handles_min_datetime(monkeypatch):
    dummy_api = DummyApi()
    monkeypatch.setattr(
        VehicleManager,
        "get_implementation_by_region_brand",
        lambda *args, **kwargs: dummy_api,
    )
    manager = VehicleManager(
        region=3,
        brand=1,
        username="user",
        password="pass",
        pin="1234",
        geocode_api_enable=False,
    )
    manager.token = Token(
        username="test-user", password="test-pass", valid_until=dt.datetime.min
    )
    assert manager.check_and_refresh_token() is True
    assert dummy_api.login_calls == 1


def test_login_returns_false_without_token_or_otp(monkeypatch):
    dummy_api = DummyApi()
    monkeypatch.setattr(dummy_api, "login", lambda **kwargs: None)
    monkeypatch.setattr(
        VehicleManager,
        "get_implementation_by_region_brand",
        lambda *args, **kwargs: dummy_api,
    )
    manager = VehicleManager(
        region=3, brand=1, username="user", password="pass", pin="1234"
    )
    assert manager.login() is False


def test_otp_steps_before_login_raise_authentication_error(monkeypatch):
    """send_otp / verify_otp_and_complete_login without a pending OTP
    request raise AuthenticationError instead of passing None on."""
    dummy_api = DummyApi()
    monkeypatch.setattr(
        VehicleManager,
        "get_implementation_by_region_brand",
        lambda *args, **kwargs: dummy_api,
    )
    manager = VehicleManager(
        region=3, brand=1, username="user", password="pass", pin="1234"
    )
    with pytest.raises(AuthenticationError):
        manager.send_otp(OTP_NOTIFY_TYPE.EMAIL)
    with pytest.raises(AuthenticationError):
        manager.verify_otp_and_complete_login("123456")


def test_api_calls_before_login_raise_authentication_error(monkeypatch):
    dummy_api = DummyApi()
    monkeypatch.setattr(
        VehicleManager,
        "get_implementation_by_region_brand",
        lambda *args, **kwargs: dummy_api,
    )
    manager = VehicleManager(
        region=3, brand=1, username="user", password="pass", pin="1234"
    )
    with pytest.raises(AuthenticationError):
        manager.initialize_vehicles()


@pytest.mark.parametrize(
    "method",
    [
        "schedule_reservation_charge",
        "schedule_reservation_hvac",
        "schedule_reservation_engine",
    ],
)
def test_reservation_calls_before_login_raise_authentication_error(monkeypatch, method):
    dummy_api = DummyApi()
    monkeypatch.setattr(
        VehicleManager,
        "get_implementation_by_region_brand",
        lambda *args, **kwargs: dummy_api,
    )
    manager = VehicleManager(
        region=3, brand=1, username="user", password="pass", pin="1234"
    )
    with pytest.raises(AuthenticationError):
        getattr(manager, method)("vehicle-id", None)


class RecordingApi(ApiImpl):
    """Records delegated command calls; the manager gate must fire first."""

    def __init__(self):
        super().__init__()
        self.calls: list[str] = []

    def lock_action(self, token, vehicle, action):
        self.calls.append(f"lock_action:{action.value}")
        return "ok"

    def start_climate(self, token, vehicle, options):
        self.calls.append("start_climate")
        return "ok"

    def turn_off_lamp(self, token, vehicle, mode):
        self.calls.append("turn_off_lamp")
        return "ok"

    def charge_port_action(self, token, vehicle, action):
        self.calls.append(f"charge_port_action:{action.value}")
        return "ok"

    def start_hazard_lights_and_horn(self, token, vehicle):
        self.calls.append("hazard")
        return "ok"


def _command_manager(monkeypatch) -> tuple[VehicleManager, Vehicle]:
    api = RecordingApi()
    monkeypatch.setattr(
        VehicleManager,
        "get_implementation_by_region_brand",
        lambda *args, **kwargs: api,
    )
    manager = VehicleManager(
        region=3, brand=1, username="user", password="pass", pin="1234"
    )
    manager.token = Token(
        username="user",
        password="pass",
        valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
    )
    vehicle = Vehicle(id="car-123")
    manager.vehicles = {vehicle.id: vehicle}
    return manager, vehicle


_COMMAND_CASES = [
    ("lock", "door_lock"),
    ("unlock", "door_unlock"),
    ("start_climate", "climate_start"),
    ("turn_off_lamp", "lamp_off"),
    ("open_charge_port", "charge_port_open"),
    ("close_charge_port", "charge_port_close"),
]


def _call_command(manager: VehicleManager, method: str) -> None:
    if method == "start_climate":
        from hyundai_kia_connect_api.ApiImpl import ClimateRequestOptions

        manager.start_climate("car-123", ClimateRequestOptions())
    elif method == "turn_off_lamp":
        manager.turn_off_lamp("car-123")
    elif method.startswith("open_charge_port") or method == "open_charge_port":
        manager.open_charge_port("car-123")
    elif method == "close_charge_port":
        manager.close_charge_port("car-123")
    else:
        getattr(manager, method)("car-123")


@pytest.mark.parametrize("method,item", _COMMAND_CASES)
def test_manager_command_gates_raise_on_false(monkeypatch, method, item):
    """The capability gate lives at the delegation point: an explicit False
    stops the command before the region implementation is reached."""
    manager, vehicle = _command_manager(monkeypatch)
    setattr(vehicle.supports, item, False)
    with pytest.raises(UnsupportedControlError):
        _call_command(manager, method)
    assert manager.api.calls == []


@pytest.mark.parametrize("method,item", _COMMAND_CASES)
def test_manager_command_gates_pass_on_unknown(monkeypatch, method, item):
    """None (unknown) and True delegate as today."""
    manager, _vehicle = _command_manager(monkeypatch)
    _call_command(manager, method)
    assert manager.api.calls


def test_hazard_lights_stay_ungated(monkeypatch):
    """Panel-hide does not match the server: the light endpoint accepted
    hazard commands live, so supports.hazard never gates them."""
    manager, vehicle = _command_manager(monkeypatch)
    vehicle.supports.hazard = False
    manager.start_hazard_lights_and_horn("car-123")
    assert manager.api.calls == ["hazard"]


def test_concurrent_refresh_uses_one_token_rotation(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    api = DummyApi()
    monkeypatch.setattr(
        VehicleManager, "get_implementation_by_region_brand", lambda *a: api
    )
    manager = VehicleManager(region=3, brand=1, username="u", password="p", pin="1234")
    manager.token = Token(username="u", password="p", valid_until=dt.datetime.min)
    entered, release, second_started = Event(), Event(), Event()
    calls = []

    def refresh(token):
        calls.append(token)
        entered.set()
        assert release.wait(2)
        return Token(
            username="u",
            password="p",
            valid_until=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
        )

    def second():
        second_started.set()
        return manager.check_and_refresh_token()

    monkeypatch.setattr(api, "refresh_access_token", refresh)
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(manager.check_and_refresh_token)
        assert entered.wait(1)
        b = pool.submit(second)
        assert second_started.wait(1)
        # Allow the second caller to reach the refresh path if it isn't serialized.
        try:
            b.result(timeout=0.1)
        except TimeoutError:
            pass
        release.set()
        assert a.result(timeout=2) is True
        assert b.result(timeout=2) is False
    assert len(calls) == 1


def test_failed_refresh_is_not_immediately_repeated(monkeypatch):
    from hyundai_kia_connect_api.exceptions import ServiceTemporaryUnavailable

    api = DummyApi()
    monkeypatch.setattr(
        VehicleManager, "get_implementation_by_region_brand", lambda *a: api
    )
    manager = VehicleManager(region=3, brand=1, username="u", password="p", pin="1234")
    manager.token = Token(username="u", password="p", valid_until=dt.datetime.min)
    calls = []

    def refresh(token):
        calls.append(token)
        raise ServiceTemporaryUnavailable("temporary")

    monkeypatch.setattr(api, "refresh_access_token", refresh)
    for _ in range(2):
        with pytest.raises(ServiceTemporaryUnavailable):
            manager.check_and_refresh_token()
    assert len(calls) == 1
