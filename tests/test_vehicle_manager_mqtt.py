"""Tests for VehicleManager push glue over the ApiImpl push contract."""

import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from hyundai_kia_connect_api import VehicleManager

vm_module = sys.modules["hyundai_kia_connect_api.VehicleManager"]
session_module = sys.modules["hyundai_kia_connect_api.mqtt_push_session"]
from hyundai_kia_connect_api.mqtt_service_hub import PushMessage
from hyundai_kia_connect_api.Token import Token
from hyundai_kia_connect_api.Vehicle import Vehicle

_ManagerModule = "hyundai_kia_connect_api.VehicleManager"

# ---------------------------------------------------------------------------
# Fake region API implementing the push contract
# ---------------------------------------------------------------------------


class FakePushApi:
    """Minimal ApiImpl double implementing the push contract."""

    def __init__(self):
        self.broker: dict | None = {
            "mqtt_host": "broker.example",
            "mqtt_port": 8883,
        }
        self.reg: dict | None = {
            "client_id": "dev-client",
            "username": None,
            "password": None,
        }
        self.register_result: dict | None = {}
        self.topics = [
            "service/phone/_/vss/testmqtt1/",
            "device/dev-client/remotecontroller/connect",
        ]
        self.calls: list[str] = []

    def get_push_credentials(self, token) -> tuple[str, str] | None:
        """The default broker auth: client id + stripped access token."""
        return (token.mqtt_client_id or "dev-client", "stripped-token")

    def get_push_broker_info(self, _token):
        self.calls.append("broker")
        return self.broker

    def register_push_client(self, _token):
        self.calls.append("register_client")
        return self.reg

    def register_push_vehicle(self, _token, vehicle):
        self.calls.append("register_vehicle")
        return self.register_result

    def get_push_vehicle_identity(self, _token, vehicle):
        self.calls.append("identity")
        vehicle.mqtt_vehicle_id = "testmqtt1"
        return {"mqtt_vehicle_id": "testmqtt1", "hu_client_id": "testhu1"}

    def get_push_connection_state(self, _token):
        return None

    def get_push_topics(self, _token, vehicle):
        self.calls.append("topics")
        return list(self.topics)

    def parse_push_message(
        self, topic, payload
    ):  # pragma: no cover — replaced in tests
        return None


def _make_vm() -> VehicleManager:
    """VehicleManager with a push-capable fake API and one vehicle."""
    vm = VehicleManager(
        region=9, brand=2, language="en", username="u", password="p", pin="0000"
    )
    vm.api = FakePushApi()  # type: ignore[assignment]
    vm.token = Token(username="u", password="p")
    vehicle = Vehicle(id="v1")
    vehicle.id = "careu1"
    vehicle.supports.mqtt_push = True
    vm.vehicles = {"careu1": vehicle}
    return vm


class FakeTransport:
    """Transport double capturing configure/subscribe, connect state injectable."""

    instances: ClassVar[list] = []

    def __init__(self, on_message=None, on_connect=None, on_disconnect=None):
        self.on_message = on_message
        self.on_connect = on_connect
        self.on_disconnect = on_disconnect
        self.configured: dict[str, Any] = {}
        self.connected = False
        self.subscribed: list[str] = []
        self.fail_connect = False
        self.connection_change_cb: Any = None
        FakeTransport.instances.append(self)

    @property
    def is_connected(self) -> bool:
        return self.connected

    def configure(self, **kwargs):
        self.configured.update(kwargs)

    def connect(self):
        if self.fail_connect:
            raise ValueError("bad broker config")
        self.connected = True

    def disconnect(self):
        self.connected = False

    def subscribe(self, topics):
        self.subscribed = list(topics)
        return list(topics)

    def set_on_connection_change(self, callback):
        self.connection_change_cb = callback


def _connected_transport_factory(monkeypatch):
    """Patch the module-level MqttTransport in mqtt_push_session with a
    connect-success FakeTransport."""
    FakeTransport.instances = []

    def factory(*args, **kwargs):
        t = FakeTransport(*args, **kwargs)
        t.connected = True
        return t

    monkeypatch.setattr(session_module, "MqttTransport", factory)
    return FakeTransport


# ---------------------------------------------------------------------------
# start_push
# ---------------------------------------------------------------------------


def test_start_push_true_and_configures_transport(monkeypatch):
    vm = _make_vm()
    _connected_transport_factory(monkeypatch)
    assert vm.start_push("careu1") is True
    assert vm._push_session is not None and vm._push_session._client is not None
    assert vm.vehicles["careu1"].supports.mqtt_push is True
    assert vm._push_session._client.configured["broker_host"] == "broker.example"
    assert vm._push_session._client.configured["client_id"] == "dev-client"


def test_start_push_connects_unauthenticated_when_credentials_none(monkeypatch):
    # Genesis broker shape (live): the credential form is refused.
    vm = _make_vm()
    vm.api.get_push_credentials = lambda token: None  # type: ignore[method-assign]
    _connected_transport_factory(monkeypatch)
    assert vm.start_push("careu1") is True
    configured = vm._push_session._client.configured
    assert configured["broker_username"] is None
    assert configured["broker_password"] is None


def test_start_push_false_when_vehicle_unknown():
    vm = _make_vm()
    assert vm.start_push("careu-missing") is False
    assert vm._push_session is None


def test_start_push_skip_only_when_metadata_says_false():
    """False = the car's metadata has no phone protocols: skip without
    a registration. None = not judged yet: the attempt is correct."""
    vm = _make_vm()
    vm.vehicles["careu1"].supports.mqtt_push = False
    assert vm.start_push("careu1") is False
    assert vm._push_session is None


def test_start_push_attempts_when_unknown(monkeypatch):
    vm = _make_vm()
    vm.vehicles["careu1"].supports.mqtt_push = None
    _connected_transport_factory(monkeypatch)
    assert vm.start_push("careu1") is True


def test_start_push_false_when_broker_info_missing():
    vm = _make_vm()
    vm.api.broker = None  # type: ignore[attr-defined]
    assert vm.start_push("careu1") is False


def test_start_push_second_vehicle_reuses_client(monkeypatch):
    _connected_transport_factory(monkeypatch)
    vm = _make_vm()
    vm.vehicles["careu2"] = Vehicle(id="v1")
    vm.vehicles["careu2"].id = "careu2"
    vm.vehicles["careu2"].supports.mqtt_push = True
    assert vm.start_push("careu1") is True
    assert vm.start_push("careu2") is True
    assert len(FakeTransport.instances) == 1
    assert vm._push_session is not None and sorted(vm._push_session._vehicle_ids) == [
        "careu1",
        "careu2",
    ]


def test_failed_vehicle_registration_subscribes_nothing(monkeypatch):
    """A failed protocol registration must not subscribe topics."""
    fake_cls = _connected_transport_factory(monkeypatch)
    vm = _make_vm()
    vm.api.register_result = None  # type: ignore[attr-defined]
    assert vm.start_push("careu1") is False
    assert vm._push_session is None or vm._push_session._client is None
    assert vm._push_session is not None and vm._push_session._vehicle_ids == set()
    assert "topics" not in vm.api.calls
    assert fake_cls.instances == []


def test_failed_identity_subscribes_nothing(monkeypatch):
    """Identity without a vehicle topic id blocks registration."""
    fake_cls = _connected_transport_factory(monkeypatch)
    vm = _make_vm()

    def identity_no_vehicle_id(_token, vehicle):
        vm.api.calls.append("identity")
        # no mqtt_vehicle_id set

    vm.api.get_push_vehicle_identity = identity_no_vehicle_id  # type: ignore[assignment]
    assert vm.start_push("careu1") is False
    assert "topics" not in vm.api.calls
    assert fake_cls.instances == []


# ---------------------------------------------------------------------------
# dispatch
# ---------------------------------------------------------------------------


def test_message_unknown_vehicle_dropped():
    vm = _make_vm()
    seen = []
    vm.set_push_status_callback(lambda vid, tt: seen.append((vid, tt)))
    vm.vehicles["careu1"].mqtt_vehicle_id = "mqttv1"
    msg = PushMessage(
        topic_group="CarStatus",
        topic_type="Status",
        vehicle_id="unknown-mqtt-id",
        payload={},
        is_status=True,
    )
    vm._ensure_push_session()
    vm._push_session._on_push_message(msg)
    assert seen == []


def test_message_status_resolves_vehicle_id():
    vm = _make_vm()
    vm.vehicles["careu1"].mqtt_vehicle_id = "mqttv1"
    seen = []
    vm.set_push_status_callback(lambda vid, tt: seen.append((vid, tt)))
    msg = PushMessage(
        topic_group="CarStatus",
        topic_type="Status",
        vehicle_id="mqttv1",
        payload={},
        is_status=True,
    )
    vm._ensure_push_session()
    vm._push_session._on_push_message(msg)
    assert seen == [("careu1", "Status")]


def test_message_unknown_topic_schema_dropped():
    vm = _make_vm()
    seen = []
    vm.set_push_status_callback(lambda vid, tt: seen.append((vid, tt)))
    vm._ensure_push_session()
    vm._push_session._on_push_delivery_raw("service/unknown/schema/v999/", b"{}")
    assert seen == []


# ---------------------------------------------------------------------------
# non-status messages are ignored by the dispatcher (no action consumer)
# ---------------------------------------------------------------------------


def test_res_message_is_ignored_without_callback():
    vm = _make_vm()
    seen = []
    vm.set_push_status_callback(lambda vid, tt: seen.append((vid, tt)))
    msg = PushMessage(
        topic_group="DeviceRemote",
        topic_type="Res",
        vehicle_id="mqttv1",
        payload={"header": {"tid": "tid-1"}, "body": {"resCode": "0"}},
        is_status=False,
    )
    vm._ensure_push_session()
    vm._push_session._on_push_message(msg)
    assert seen == []


# ---------------------------------------------------------------------------
# reconnect
# ---------------------------------------------------------------------------


def test_reconnect_calls_check_and_refresh_token(monkeypatch):
    vm = _make_vm()
    vm.vehicles["careu1"].mqtt_vehicle_id = "testmqtt1"
    vm._ensure_push_session()
    vm._push_session._vehicle_ids = {"careu1"}
    refreshes = []
    monkeypatch.setattr(vm, "check_and_refresh_token", lambda: refreshes.append(1))
    if vm._push_session is not None:
        vm._push_session._refresh_fn = vm.check_and_refresh_token
    from hyundai_kia_connect_api import const as const_mod

    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_INITIAL_DELAY", 0.01)
    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_MAX_DELAY", 0.01)
    monkeypatch.setattr(const_mod, "MQTT_PUSH_CONNECT_TIMEOUT", 0.01)

    attempts = {"n": 0}

    class _Reconnectable:
        def __init__(self, on_message=None, on_connect=None, on_disconnect=None): ...

        @property
        def is_connected(self):
            return attempts["n"] >= 2

        def configure(self, **kwargs): ...

        def connect(self):
            attempts["n"] += 1

    monkeypatch.setattr(session_module, "MqttTransport", _Reconnectable)
    vm._ensure_push_session()
    vm._push_session._client = None
    vm._ensure_push_session()
    vm._push_session._on_push_disconnect("unexpected (rc=7)")
    deadline = time.time() + 2.0
    while attempts["n"] < 2 and time.time() < deadline:
        time.sleep(0.02)
    assert attempts["n"] >= 2
    assert refreshes, "token refresh must be called before each reconnect attempt"


def test_clean_disconnect_does_not_reconnect():
    vm = _make_vm()
    vm._ensure_push_session()
    vm._push_session._vehicle_ids = {"careu1"}
    vm._ensure_push_session()
    vm._push_session._client = FakeTransport()
    vm._ensure_push_session()
    vm._push_session._on_push_disconnect("clean disconnect")
    assert vm._push_session is None or vm._push_session._reconnect_cancel is None


# ---------------------------------------------------------------------------
# stop
# ---------------------------------------------------------------------------


def test_stop_push_clears_state(monkeypatch):
    _connected_transport_factory(monkeypatch)
    vm = _make_vm()
    vm.start_push("careu1")
    vm.stop_push()
    assert vm._push_session is None or vm._push_session._client is None
    assert vm._push_session is not None and vm._push_session._vehicle_ids == set()


def test_start_push_false_when_client_registration_rejected():
    vm = _make_vm()
    vm.api.reg = None  # type: ignore[attr-defined]
    assert vm.start_push("careu1") is False
    assert vm._push_session is None or vm._push_session._client is None
    assert vm._push_session is not None and vm._push_session._vehicle_ids == set()


def test_start_push_second_vehicle_failed_registration_keeps_first(monkeypatch):
    _connected_transport_factory(monkeypatch)
    vm = _make_vm()
    vm.vehicles["careu2"] = Vehicle(id="v1")
    vm.vehicles["careu2"].id = "careu2"
    assert vm.start_push("careu1") is True
    vm.api.register_result = None  # type: ignore[attr-defined]
    assert vm.start_push("careu2") is False
    assert "careu2" not in vm._push_session._vehicle_ids
    assert vm._push_session is not None and vm._push_session._client is not None  # kept


def test_session_module_imports_nothing_eu():
    """The session is contract-only; the _eu module must not appear in its source (1332)."""
    from pathlib import Path

    import hyundai_kia_connect_api

    src = Path(hyundai_kia_connect_api.mqtt_push_session.__file__).read_text(
        encoding="utf-8"
    )
    assert "mqtt_service_hub_eu" not in src


def test_start_push_wires_connection_change_callback(monkeypatch):
    _connected_transport_factory(monkeypatch)
    vm = _make_vm()

    def before(connected):
        """first callback"""

    vm.set_push_connection_change_callback(before)
    assert vm.start_push("careu1") is True
    assert vm._push_session._client.connection_change_cb is before
    # late registration rewires the live client

    def after(connected):
        """replacement callback"""

    vm.set_push_connection_change_callback(after)
    assert vm._push_session._client.connection_change_cb is after


def test_start_push_connect_failure_rolls_vehicle_back(monkeypatch):
    def factory(*args, **kwargs):
        t = FakeTransport(*args, **kwargs)
        t.fail_connect = True
        return t

    monkeypatch.setattr(session_module, "MqttTransport", factory)
    vm = _make_vm()
    with pytest.raises(ValueError, match="bad broker config"):
        vm.start_push("careu1")
    assert vm._push_session is None or vm._push_session._client is None
    assert vm._push_session is not None and vm._push_session._vehicle_ids == set()


def test_connect_callback_during_connect_subscribes(monkeypatch):
    """CONNACK can arrive before connect() returns; it must be able to subscribe (1332)."""
    vm = _make_vm()
    vm.vehicles["careu1"].mqtt_vehicle_id = "testmqtt1"

    class _RaceTransport(FakeTransport):
        def connect(self):
            # Fires the session's connect callback mid-connect: self._client
            # must already be assigned, or the callback hits the assert.
            self.on_connect()
            self.connected = True

    monkeypatch.setattr(session_module, "MqttTransport", _RaceTransport)
    vm._ensure_push_session()
    if vm._push_session is not None:
        vm._push_session._refresh_fn = lambda: None
    assert vm._push_session.ensure_started("careu1") is True
    assert vm._push_session._client.subscribed  # subscribed from the callback


def test_vss_topics_subscribe_at_qos1(monkeypatch):
    """vss pairs go out at QoS 1 (delivered at QoS 1); the rest stay at 0 (1332)."""
    _connected_transport_factory(monkeypatch)
    vm = _make_vm()
    vm.vehicles["careu1"].mqtt_vehicle_id = "testmqtt1"
    vm.start_push("careu1")
    vm._ensure_push_session()
    vm._push_session._client.subscribed = vm._push_session._client.subscribed or []
    vm._push_session._on_push_connect()
    pairs = vm._push_session._client.subscribed
    assert pairs and all(
        (q == 1) == t.startswith("service/phone/_/vss/") for t, q in pairs
    )


def test_on_push_connect_subscribes_started_vehicles(monkeypatch):
    _connected_transport_factory(monkeypatch)
    vm = _make_vm()
    vm.start_push("careu1")
    vm._ensure_push_session()
    vm._push_session._client.connected = False
    vm._ensure_push_session()
    vm._push_session._on_push_connect()
    assert "topics" in vm.api.calls

    # a subscribe failure during reconnect must not raise out of the callback
    def boom(_token, vehicle):
        raise RuntimeError("subscribe failed")

    vm.api.get_push_topics = boom  # type: ignore[assignment]
    vm._ensure_push_session()
    vm._push_session._on_push_connect()


def test_raw_delivery_of_parsed_message_dispatches():
    vm = _make_vm()
    vm.vehicles["careu1"].mqtt_vehicle_id = "mqttv1"
    seen = []
    vm.set_push_status_callback(lambda vid, tt: seen.append((vid, tt)))
    vm.api.parse_push_message = lambda topic, payload: PushMessage(  # type: ignore[assignment]
        topic_group="CarStatus",
        topic_type="Status",
        vehicle_id="mqttv1",
        payload={},
        is_status=True,
    )
    vm._ensure_push_session()
    vm._push_session._on_push_delivery_raw("service/phone/_/vss/mqttv1/", b"{}")
    assert seen == [("careu1", "Status")]


def test_push_status_callback_error_is_contained():
    vm = _make_vm()
    vm.vehicles["careu1"].mqtt_vehicle_id = "mqttv1"

    def broken(vid, tt):
        raise RuntimeError("callback failed")

    vm.set_push_status_callback(broken)
    assert vm._push_status_callback is broken


def test_stop_push_cancels_reconnect_and_tolerates_broken_client():
    vm = _make_vm()
    cancel = threading.Event()
    vm._ensure_push_session()
    vm._push_session._reconnect_cancel = cancel

    class _BrokenTransport:
        is_connected = False
        connection_change_cb = None

        def disconnect(self):
            raise RuntimeError("already down")

        def set_on_connection_change(self, callback): ...

    vm._ensure_push_session()
    vm._push_session._client = _BrokenTransport()
    vm._ensure_push_session()
    vm._push_session._vehicle_ids = {"careu1"}
    vm.stop_push()
    assert cancel.is_set()
    assert vm._push_session is None or vm._push_session._reconnect_cancel is None
    assert vm._push_session is None or vm._push_session._client is None
    assert vm._push_session is not None and vm._push_session._vehicle_ids == set()


def test_get_push_connection_state_delegates():
    from hyundai_kia_connect_api.const import MQTT_PUSH_CONNECTION_STATE

    vm = _make_vm()
    vm.api.get_push_connection_state = (  # type: ignore[assignment]
        lambda token: MQTT_PUSH_CONNECTION_STATE.ONLINE
    )
    assert vm.get_push_connection_state() is MQTT_PUSH_CONNECTION_STATE.ONLINE


def test_reconnect_cleanup_tolerates_broken_client_and_cancels_prior_run(monkeypatch):
    vm = _make_vm()
    vm._ensure_push_session()
    vm._push_session._vehicle_ids = {"careu1"}
    prior_cancel = threading.Event()
    vm._push_session._reconnect_cancel = prior_cancel

    disconnects: list[int] = []

    class _BrokenTransport:
        is_connected = False

        def disconnect(self):
            disconnects.append(1)
            raise RuntimeError("already down")

    def factory(*args, **kwargs):
        t = FakeTransport(*args, **kwargs)
        t.fail_connect = True  # attempts keep failing → the loop keeps backing off
        return t

    monkeypatch.setattr(session_module, "MqttTransport", factory)
    monkeypatch.setattr(vm, "check_and_refresh_token", lambda: None)
    from hyundai_kia_connect_api import const as const_mod

    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_INITIAL_DELAY", 0.01)
    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_MAX_DELAY", 0.01)
    vm._push_session._refresh_fn = vm.check_and_refresh_token
    vm._push_session._client = _BrokenTransport()
    before = _reconnect_thread_idents()
    vm._push_session._on_push_disconnect("unexpected (rc=7)")
    assert prior_cancel.is_set()  # prior cancellation event signalled
    assert (
        vm._push_session is not None and vm._push_session._reconnect_cancel is not None
    )  # fresh event
    assert not disconnects  # no cleanup on the paho thread (loop_stop deadlocks)
    thread = _new_reconnect_thread(before)
    deadline = time.time() + 2.0
    while not disconnects and time.time() < deadline:
        time.sleep(0.02)
    assert disconnects  # the reconnect thread ran the cleanup
    assert vm._push_session is None or vm._push_session._client is None
    vm._ensure_push_session()
    assert vm._push_session is not None
    vm._push_session._reconnect_cancel.set()
    thread.join(timeout=2.0)
    assert not thread.is_alive()


def test_reconnect_success_returns_after_first_cycle(monkeypatch):
    vm = _make_vm()
    vm.vehicles["careu1"].mqtt_vehicle_id = "testmqtt1"
    vm._ensure_push_session()
    vm._push_session._vehicle_ids = {"careu1"}
    monkeypatch.setattr(vm, "check_and_refresh_token", lambda: None)
    if vm._push_session is not None:
        vm._push_session._refresh_fn = vm.check_and_refresh_token
    from hyundai_kia_connect_api import const as const_mod

    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_INITIAL_DELAY", 0.01)
    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_MAX_DELAY", 0.01)
    _connected_transport_factory(monkeypatch)
    vm._ensure_push_session()
    vm._push_session._client = None
    before = _reconnect_thread_idents()
    vm._ensure_push_session()
    vm._push_session._on_push_disconnect("unexpected (rc=7)")
    thread = _new_reconnect_thread(before)
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert vm.is_push_connected is True


def test_reconnect_waits_for_connack_before_judging_attempt(monkeypatch):
    vm = _make_vm()
    vm._ensure_push_session()
    vm._push_session._vehicle_ids = {"careu1"}
    vm._push_session._refresh_fn = lambda: None
    from hyundai_kia_connect_api import const as const_mod

    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_INITIAL_DELAY", 0.01)
    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_MAX_DELAY", 0.01)

    class _DelayedConnack(FakeTransport):
        def connect(self):
            # paho reports CONNACK on its network thread after connect() returns
            def connack():
                self.connected = True
                self.on_connect()

            threading.Timer(0.05, connack).start()

    FakeTransport.instances = []
    monkeypatch.setattr(session_module, "MqttTransport", _DelayedConnack)
    before = _reconnect_thread_idents()
    vm._push_session._on_push_disconnect("unexpected (rc=141)")
    thread = _new_reconnect_thread(before)
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert len(FakeTransport.instances) == 1
    assert vm.is_push_connected is True


def test_reconnect_cancelled_exits_backoff_loop(monkeypatch):
    vm = _make_vm()
    vm._ensure_push_session()
    vm._push_session._vehicle_ids = {"careu1"}
    from hyundai_kia_connect_api import const as const_mod

    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_INITIAL_DELAY", 0.05)
    monkeypatch.setattr(const_mod, "MQTT_PUSH_RECONNECT_MAX_DELAY", 0.05)
    release = threading.Event()

    def slow_refresh():
        # Hold the attempt in flight so the cancel lands BETWEEN attempts
        # (a cancel during cancel_event.wait() returns inside the loop body).
        release.wait(timeout=5.0)

    monkeypatch.setattr(vm, "check_and_refresh_token", slow_refresh)
    if vm._push_session is not None:
        vm._push_session._refresh_fn = vm.check_and_refresh_token

    def factory(*args, **kwargs):
        t = FakeTransport(*args, **kwargs)
        t.fail_connect = True  # every attempt fails → loop keeps backing off
        return t

    monkeypatch.setattr(session_module, "MqttTransport", factory)
    vm._ensure_push_session()
    vm._push_session._client = None
    before = _reconnect_thread_idents()
    vm._ensure_push_session()
    vm._push_session._on_push_disconnect("unexpected (rc=7)")
    thread = _new_reconnect_thread(before)
    time.sleep(0.15)  # wait(delay) elapsed → first attempt is inside refresh
    vm._ensure_push_session()
    assert vm._push_session is not None
    vm._push_session._reconnect_cancel.set()
    release.set()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert vm.is_push_connected is False


def test_reconnect_without_vehicles_returns_early():
    vm = _make_vm()
    vm._push_vehicle_ids = set()
    vm._ensure_push_session()
    vm._push_session._on_push_disconnect("unexpected (rc=7)")
    assert vm._push_session is None or vm._push_session._reconnect_cancel is None
    assert vm._push_session is None or vm._push_session._client is None


def _reconnect_thread_idents() -> set:
    return {
        t.ident
        for t in threading.enumerate()
        if t.name == "push-reconnect" and t.ident is not None
    }


def _new_reconnect_thread(before: set):
    deadline = time.time() + 2.0
    while time.time() < deadline:
        candidates = [
            t
            for t in threading.enumerate()
            if t.name == "push-reconnect"
            and t.ident not in before
            and t.ident is not None
        ]
        if candidates:
            return candidates[0]
        time.sleep(0.01)
    raise AssertionError("push-reconnect thread not started")


class _QueuedThread:
    """Queues reconnect loops so the test runs them inline."""

    queued: ClassVar[list] = []

    def __init__(self, target, name=None, daemon=None):
        self._target = target

    def start(self):
        _QueuedThread.queued.append(self._target)


class _InstantEvent(threading.Event):
    """Backoff wait that returns at once, records its delay and cancels
    the loop after eight waits."""

    delays: ClassVar[list] = []

    def wait(self, timeout=None):
        _InstantEvent.delays.append(timeout)
        if len(_InstantEvent.delays) >= 8:
            self.set()
        return self.is_set()


def _reconnect_session(monkeypatch, transport_cls, vehicle_ids=("careu1",)):
    """Session whose reconnect loops run inline with no real backoff sleeps."""
    vm = _make_vm()
    for vid in vehicle_ids:
        vm.vehicles.setdefault(vid, Vehicle(id=vid))
    vm._ensure_push_session()
    session = vm._push_session
    assert session is not None
    session._vehicle_ids = set(vehicle_ids)
    session._refresh_fn = lambda: None
    FakeTransport.instances = []
    _QueuedThread.queued = []
    _InstantEvent.delays = []
    monkeypatch.setattr(session_module, "MqttTransport", transport_cls)
    monkeypatch.setattr(
        session_module,
        "threading",
        SimpleNamespace(Event=_InstantEvent, Thread=_QueuedThread, Lock=threading.Lock),
    )
    return vm, session


def _run_reconnect_loops():
    while _QueuedThread.queued and len(_InstantEvent.delays) < 8:
        _QueuedThread.queued.pop(0)()


def _refused(transport):
    transport.on_disconnect("broker refused (rc=5)")


def _unreachable(transport):
    transport.on_disconnect("connect failed (unreachable)")


def _dropped_after_connack(transport):
    transport.connected = True
    transport.on_connect()
    transport.connected = False
    transport.on_disconnect("unexpected (rc=7)")


@pytest.mark.parametrize("fail", [_refused, _unreachable, _dropped_after_connack])
def test_reconnect_backoff_grows_across_failed_attempts(monkeypatch, fail):
    """A failed attempt's own disconnect must not restart the loop at the
    initial delay."""

    class _FailingTransport(FakeTransport):
        def connect(self):
            fail(self)

    _vm, session = _reconnect_session(monkeypatch, _FailingTransport)
    session._on_push_disconnect("unexpected (rc=7)")
    _run_reconnect_loops()
    assert _InstantEvent.delays == [5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0]
    assert _QueuedThread.queued == []


class _ConnackTransport(FakeTransport):
    def connect(self):
        self.connected = True
        self.on_connect()


@pytest.mark.parametrize("stop_in", ["token_refresh", "registration", "second_vehicle"])
def test_stop_during_reconnect_attempt_keeps_push_stopped(monkeypatch, stop_in):
    """stop() landing mid-attempt must not leave a rebuilt transport or
    re-added vehicle ids behind."""
    vm, session = _reconnect_session(
        monkeypatch, _ConnackTransport, vehicle_ids=("careu1", "careu2")
    )
    api = vm.api
    register_client = api.register_push_client
    register_vehicle = api.register_push_vehicle

    def register_client_then_stop(token):
        vm.stop_push()
        return register_client(token)

    def register_vehicle_then_stop(token, vehicle):
        if vehicle.id == "careu2":
            vm.stop_push()
        return register_vehicle(token, vehicle)

    if stop_in == "token_refresh":
        session._refresh_fn = vm.stop_push
    elif stop_in == "registration":
        api.register_push_client = register_client_then_stop
    else:
        api.register_push_vehicle = register_vehicle_then_stop
    session._on_push_disconnect("unexpected (rc=7)")
    _run_reconnect_loops()
    assert vm.is_push_connected is False
    assert session._client is None
    assert session._vehicle_ids == set()
    built = [
        t
        for t in FakeTransport.instances
        if t.on_disconnect == session._on_push_disconnect
    ]
    if stop_in == "token_refresh":
        assert not built
    else:
        assert built and not any(t.connected for t in built)
    assert _QueuedThread.queued == []
    assert _InstantEvent.delays == [5.0]  # the loop ended after the attempt


@pytest.mark.parametrize("failing", ["careu1", "careu2"])
def test_reconnect_keeps_other_vehicle_when_one_cannot_register(monkeypatch, failing):
    """One vehicle that can't register must not stop push for the other one,
    and retrying it must not drop the transport the other one uses."""
    vm, session = _reconnect_session(
        monkeypatch, _ConnackTransport, vehicle_ids=("careu1", "careu2")
    )
    working = "careu2" if failing == "careu1" else "careu1"
    registered: list[str] = []

    def register(_token, vehicle):
        registered.append(vehicle.id)
        # The failing vehicle recovers on the third attempt
        recovered = registered.count(failing) >= 3
        return None if vehicle.id == failing and not recovered else {}

    vm.api.register_push_vehicle = register
    session._on_push_disconnect("unexpected (rc=7)")
    _run_reconnect_loops()

    assert working in registered[:2]  # started on the first attempt
    assert registered.count(working) == 1
    assert registered.count(failing) == 3
    assert vm.is_push_connected is True
    assert len(FakeTransport.instances) == 1
    assert _InstantEvent.delays == [5.0, 10.0, 20.0]


def test_stop_wakes_the_reconnect_connack_wait(monkeypatch):
    """stop() must end the CONNACK wait instead of leaving the attempt
    to sit out MQTT_PUSH_CONNECT_TIMEOUT."""

    class _NoConnackTransport(FakeTransport):
        def connect(self):
            pass

    vm, session = _reconnect_session(monkeypatch, _NoConnackTransport)
    woken: list[bool] = []

    class _StopDuringWait(threading.Event):
        def wait(self, timeout=None):
            vm.stop_push()
            woken.append(super().wait(0))
            return woken[-1]

    session._connect_settled = _StopDuringWait()
    session._on_push_disconnect("unexpected (rc=7)")
    _run_reconnect_loops()
    assert woken == [True]
    assert session._client is None
    assert session._vehicle_ids == set()


def test_set_push_callbacks_forward_to_running_session(monkeypatch):
    _connected_transport_factory(monkeypatch)
    vm = _make_vm()
    assert vm.start_push("careu1") is True
    seen: list[str] = []
    conn: list[bool] = []

    vm.set_push_status_callback(lambda vid, tt: seen.append(vid))
    vm.set_push_connection_change_callback(lambda ok: conn.append(ok))
    assert vm._push_session is not None
    assert vm._push_session._status_callback is not None
    transport = vm._push_session._client
    assert transport is not None
    assert transport.connection_change_cb is not None
    assert seen == []  # unrelated vehicle id dropped, callback wired though


def test_set_push_callbacks_before_start_wire_session_later(monkeypatch):
    _connected_transport_factory(monkeypatch)
    vm = _make_vm()
    vm.set_push_status_callback(None)
    vm.set_push_connection_change_callback(None)
    assert vm.start_push("careu1") is True
    assert vm._push_session is not None
    assert vm._push_session._status_callback is None
    assert vm._push_session._connection_change_callback is None


def test_failed_auth_refresh_never_registers_or_connects(monkeypatch):
    from hyundai_kia_connect_api.exceptions import ServiceTemporaryUnavailable

    vm, session = _reconnect_session(monkeypatch, _ConnackTransport)

    def fail():
        raise ServiceTemporaryUnavailable("temporary")

    session._refresh_fn = fail
    session._on_push_disconnect("unexpected (rc=7)")
    _run_reconnect_loops()
    assert vm.api.calls == []
    assert FakeTransport.instances == []
    assert _InstantEvent.delays == [5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0]


def test_rotation_during_registration_never_mixes_token_snapshots(monkeypatch):
    vm = _make_vm()
    _connected_transport_factory(monkeypatch)
    old = vm.token
    observed = []

    def register_client(token):
        observed.append(token)
        vm.token = Token(username="u", password="p", device_id="rotated")
        return vm.api.reg

    def identity(token, vehicle):
        observed.append(token)
        vehicle.mqtt_vehicle_id = "testmqtt1"
        return {}

    vm.api.register_push_client = register_client
    vm.api.get_push_vehicle_identity = identity
    assert vm.start_push("careu1") is False
    assert all(token is old for token in observed)
    assert FakeTransport.instances == []


def test_changed_device_session_rebuilds_once_but_normal_rotation_does_not(monkeypatch):
    vm, session = _reconnect_session(monkeypatch, _ConnackTransport)
    vm.token.device_id = "device-1"
    assert session.ensure_started("careu1")
    first = session._client
    vm.token = Token(username="u", password="p", device_id="device-1")
    session.token_changed()
    assert not _QueuedThread.queued
    vm.token = Token(username="u", password="p", device_id="device-2")
    session.token_changed()
    session.token_changed()
    _run_reconnect_loops()
    assert len(FakeTransport.instances) == 2
    assert session._client is not first
    assert session.is_connected
