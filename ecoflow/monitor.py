"""
Keeps an up-to-date reading of the station and reports what matters.

Two modes, switchable while running:
    live   the station's MQTT pushes, every few seconds
    saver  one HTTPS snapshot every few minutes; pushes only while a switch
           is waiting for the station's answer

Everything here runs on background threads. Events reach the bot through
on_event(name, state, seconds), with these names:
    grid_lost, grid_restored       seconds = how long the previous state lasted (0 = unknown)
    voltage_high, voltage_normal
    offline, online
"""

import hashlib
import json
import logging
import random
import socket
import ssl
import threading
import time
from collections.abc import Callable
from typing import Any

import paho.mqtt.client as mqtt

from .auth import EcoFlowApi, EcoFlowError
from .state import DeviceState, family_of

logger = logging.getLogger(__name__)

LIVE, SAVER = "live", "saver"
QUIET_SECONDS = 180      # live mode without pushes for this long: take a snapshot
CONFIRM_SECONDS = 12     # how long the station gets to confirm a switch
GRID_SETTLE = 6          # a change must last this long to count, so a flicker isn't an alert
OFFLINE_SETTLE = 180
VOLTAGE_CLEAR = 300
VOLTAGE_MARGIN = 5
TICK = 1.0

_TYPE_CODES = {
    "pdStatus": "pd", "mpptStatus": "mppt", "invStatus": "inv",
    "emsStatus": "bms_emsStatus", "bmsStatus": "bms_bmsStatus", "bmsInfo": "bms_bmsInfo",
}
_MODULES = {1: "pd", 3: "inv", 5: "mppt"}  # 2 is ambiguous without a typeCode


def _flatten(obj: dict, prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in obj.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flat.update(_flatten(value, name))
        else:
            flat[name] = value
    return flat


def parse_push(message: dict) -> dict[str, Any]:
    """An MQTT message with the same keys a snapshot uses."""
    params = message.get("params", message.get("param"))
    if not isinstance(params, dict):
        return {}
    module = message.get("moduleType")
    prefix = _TYPE_CODES.get(message.get("typeCode")) or _MODULES.get(module)
    if prefix is None and module == 2:
        prefix = "bms_emsStatus" if {"chgRemainTime", "chgState"} & params.keys() else "bms_bmsStatus"
    return _flatten(params, prefix or "")


def stable_client_id(access_key: str) -> str:
    """The same MQTT client ID on every start: EcoFlow reportedly allows about ten new ones a day."""
    try:
        with open("/etc/machine-id") as f:
            machine = f.read().strip()
    except OSError:
        machine = socket.gethostname()
    return "ecoflowbot-" + hashlib.sha256(f"{machine}{access_key}".encode()).hexdigest()[:16]


class Settled:
    """A value that only changes once the new one has lasted."""

    def __init__(self) -> None:
        self.value: Any = None
        self.since = 0.0
        self._candidate: Any = None
        self._candidate_since = 0.0

    def update(self, raw: Any, now: float, hold: float) -> float | None:
        """Returns how long the old value lasted when it changes, else None. The first value is silent."""
        if self.value is None:
            self.value = raw
            return None
        if raw == self.value:
            self._candidate = None
            return None
        if raw != self._candidate:
            self._candidate, self._candidate_since = raw, now
        if now - self._candidate_since < hold:
            return None
        # since stays 0 for the first value: nobody saw when it began
        lasted = self._candidate_since - self.since if self.since else 0.0
        self.value, self.since, self._candidate = raw, self._candidate_since, None
        return lasted


class EcoFlowMonitor:
    def __init__(
        self,
        api: EcoFlowApi,
        device_sn: str,
        on_event: Callable[[str, DeviceState, float], None],
        mode: str = LIVE,
        poll_minutes: float = 5,
        high_volts: float = 260,
        ac_settings: dict[str, int] | None = None,
    ) -> None:
        self.mode = mode
        self.poll_minutes = poll_minutes
        self.error = ""  # why there's no fresh data, for the status embed
        self._api, self._sn, self._on_event = api, device_sn, on_event
        self._high_volts = high_volts
        # -1 / 255 = leave the station's own setting alone
        self._ac_settings = {"out_voltage": -1, "out_freq": 255, "xboost": 255, **(ac_settings or {})}

        self._changed = threading.Condition()  # guards everything below
        self._state = DeviceState(family=family_of(device_sn))
        self._client: mqtt.Client | None = None
        self._topic = ""
        self._connected = self._refused = self._subscribed = False
        self._switching = 0
        self._last_data = 0.0  # last push or snapshot attempt; 0 = take one now

        self._grid, self._offline, self._voltage = Settled(), Settled(), Settled()
        self._refresh_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="ecoflow", daemon=True)

    # ── Used by the bot (blocking: call from a worker thread) ──────────

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def state(self) -> DeviceState:
        with self._changed:
            s = self._state
            return DeviceState(dict(s.values), s.family, s.name, s.online, s.updated_at)

    def set_mode(self, mode: str) -> None:
        with self._changed:
            self.mode = mode
            self._sync_pushes()

    def refresh(self) -> DeviceState:
        """Take a snapshot now. Raises EcoFlowError."""
        with self._refresh_lock:
            try:
                device = self._api.device(self._sn)
                values = _flatten(self._api.snapshot(self._sn))
            except EcoFlowError as exc:
                self.error = str(exc)
                raise
            finally:
                with self._changed:
                    self._last_data = time.time()
            with self._changed:
                self._state.values.update(values)
                self._state.online = str(device.get("online")) == "1"
                self._state.name = device.get("deviceName") or device.get("productName") or "EcoFlow"
                if self._state.online:
                    self._state.updated_at = time.time()
                self.error = ""
                self._changed.notify_all()
        return self.state()

    def switch(self, output: str, on: bool) -> bool:
        """Turn "ac", "usb" or "dc" on or off. True once the station confirms, False if it doesn't."""
        with self._changed:
            if not self._connected:
                raise EcoFlowError("Not connected to EcoFlow")
            if self._state.online is False:
                raise EcoFlowError("The station is offline")
            if self._state.output(output) is None:
                raise EcoFlowError("This station doesn't have that output")
            self._switching += 1
            try:
                self._sync_pushes()  # listen first, so the answer isn't missed
                # qos 0: never deliver a command late, after a reconnect
                self._client.publish(f"{self._topic}/set", json.dumps(self._command(output, on)), qos=0)
                logger.info("Turning %s %s", output, "on" if on else "off")
                confirmed = self._changed.wait_for(lambda: self._state.output(output) is on, CONFIRM_SECONDS)
            finally:
                self._switching -= 1
                self._sync_pushes()
        return confirmed or self.refresh().output(output) is on

    # ── Commands ───────────────────────────────────────────────────────

    def _command(self, output: str, on: bool) -> dict:
        max_model = self._state.family == "delta2max"
        module, operate, params = {
            "ac": (3 if max_model else 5, "acOutCfg", self._ac_settings),
            "usb": (1, "dcOutCfg", {}),
            "dc": (5, "mpptCar", {}),
        }[output]
        message = {
            "id": random.randint(100_000, 999_999), "version": "1.0",
            "moduleType": module, "operateType": operate, "params": {"enabled": int(on), **params},
        }
        if max_model and output != "dc":
            message["moduleSn"] = self._sn
        return message

    # ── MQTT (paho's thread) ───────────────────────────────────────────

    def _sync_pushes(self) -> None:
        """Subscribe to the pushes only while something needs them. Call with the lock held."""
        want = self.mode == LIVE or self._switching > 0
        if self._connected and want != self._subscribed:
            topic = f"{self._topic}/quota"
            self._client.subscribe(topic, 1) if want else self._client.unsubscribe(topic)
            self._subscribed = want

    def _on_connect(self, client, userdata, flags, reason, properties) -> None:
        with self._changed:
            self._connected, self._subscribed = not reason.is_failure, False
            self._refused = reason.is_failure
            if reason.is_failure:
                logger.error("EcoFlow refused the MQTT login: %s", reason)
                return
            logger.info("MQTT connected")
            client.subscribe(f"{self._topic}/status", 1)
            self._sync_pushes()

    def _on_disconnect(self, client, userdata, flags, reason, properties) -> None:
        with self._changed:
            self._connected = self._subscribed = False
        if not self._stop.is_set():
            logger.warning("MQTT disconnected (%s), reconnecting", reason)

    def _on_message(self, client, userdata, message) -> None:
        try:
            body = json.loads(message.payload.decode("utf-8", "ignore"))
        except ValueError:
            return
        if not isinstance(body, dict):
            return
        with self._changed:
            if message.topic.endswith("/status"):
                status = (body.get("params") or {}).get("status")
                if str(status) == "0":
                    self._state.online = False
                elif status is not None and not self._state.online:
                    self._last_data = 0  # back: the values we hold are old, take a snapshot
                return
            values = parse_push(body)
            if not values:
                return
            self._state.values.update(values)
            if self._state.online:
                self._state.updated_at = self._last_data = time.time()
            else:
                self._last_data = 0
            self._changed.notify_all()

    # ── Background loop ────────────────────────────────────────────────

    def _connect(self) -> None:
        self.refresh()
        login = self._api.mqtt_credentials()
        self._topic = f"/open/{login.username}/{self._sn}"
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=stable_client_id(self._api.access_key), protocol=mqtt.MQTTv311,
        )
        client.username_pw_set(login.username, login.password)
        if login.tls:
            client.tls_set_context(ssl.create_default_context())
        client.reconnect_delay_set(2, 120)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        self._refused = False
        self._client = client
        client.connect_async(login.host, login.port, keepalive=60)
        client.loop_start()

    def _disconnect(self) -> None:
        if self._client:
            self._client.disconnect()
            self._client.loop_stop()
            with self._changed:
                self._connected = self._subscribed = False

    def _run(self) -> None:
        delay = 10
        while not self._stop.is_set():
            started = time.time()
            try:
                self._connect()
                while not self._refused and not self._stop.wait(TICK):
                    self._tick()
            except EcoFlowError as exc:
                logger.error("%s", exc)
            except Exception:
                logger.exception("EcoFlow monitor failed")
            self._disconnect()
            # A refused login gets fresh credentials on the next round, more slowly each time
            delay = 10 if time.time() - started > 600 else min(delay * 2, 600)
            self._stop.wait(delay)

    def _tick(self) -> None:
        every = QUIET_SECONDS if self.mode == LIVE else self.poll_minutes * 60
        if time.time() - self._last_data > every:
            try:
                self.refresh()
            except EcoFlowError as exc:
                logger.warning("%s", exc)
        self._detect()

    def _detect(self) -> None:
        now, state = time.time(), self.state()
        if state.online is not None:
            lasted = self._offline.update(not state.online, now, 0 if state.online else OFFLINE_SETTLE)
            if lasted is not None:
                self._emit("online" if state.online else "offline", state, lasted)
        if not state.online:
            return  # old values say nothing about the grid
        if state.grid is not None:
            lasted = self._grid.update(state.grid, now, GRID_SETTLE)
            if lasted is not None:
                self._emit("grid_restored" if state.grid else "grid_lost", state, lasted)
        volts = state.grid_volts
        if volts is not None:
            if self._voltage.value is None:
                self._voltage.value = False  # high at startup is worth an alert too
            if not state.grid:
                self._voltage.value = False  # no grid, nothing to say about it
                return
            limit = self._high_volts - (VOLTAGE_MARGIN if self._voltage.value else 0)
            high = volts > limit
            if self._voltage.update(high, now, GRID_SETTLE if high else VOLTAGE_CLEAR) is not None:
                self._emit("voltage_high" if high else "voltage_normal", state, 0)

    def _emit(self, name: str, state: DeviceState, seconds: float) -> None:
        logger.info("%s (battery %s%%, grid %s V)", name, state.soc, state.grid_volts)
        try:
            self._on_event(name, state, seconds)
        except Exception:
            logger.exception("Event handler failed")
