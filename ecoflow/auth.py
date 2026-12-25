"""
EcoFlow Open API over HTTPS: signed requests, device snapshots and the
short-lived MQTT login.

Reference: https://developer.ecoflow.com/us/document/generalInfo
"""

import hashlib
import hmac
import random
import threading
import time
from dataclasses import dataclass

import requests


class EcoFlowError(Exception):
    """EcoFlow couldn't be reached or refused the request."""


@dataclass
class MqttCredentials:
    username: str
    password: str
    host: str
    port: int
    tls: bool


class EcoFlowApi:
    """Signed client. One session is shared, so a batch of calls costs one TLS handshake."""

    def __init__(self, host: str, access_key: str, secret_key: str) -> None:
        self.access_key = access_key
        self._host = host.rstrip("/")
        self._secret_key = secret_key
        self._session = requests.Session()
        self._lock = threading.Lock()

    def _headers(self, params: dict) -> dict:
        """Sign the sorted parameters followed by accessKey, nonce and timestamp."""
        meta = {
            "accessKey": self.access_key,
            "nonce": str(random.randint(100_000, 999_999)),
            "timestamp": str(int(time.time() * 1000)),
        }
        parts = [f"{k}={params[k]}" for k in sorted(params)] + [f"{k}={v}" for k, v in meta.items()]
        sign = hmac.new(self._secret_key.encode(), "&".join(parts).encode(), hashlib.sha256).hexdigest()
        return {**meta, "sign": sign}

    def _get(self, path: str, **params: str):
        try:
            with self._lock:
                response = self._session.get(
                    f"{self._host}/iot-open/sign{path}",
                    headers=self._headers(params), params=params, timeout=15,
                )
            response.raise_for_status()
            body = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise EcoFlowError(f"Can't reach EcoFlow ({type(exc).__name__})") from exc
        if str(body.get("code")) != "0":
            raise EcoFlowError(f"EcoFlow says: {body.get('message', 'unknown error')} (code {body.get('code')})")
        return body.get("data")

    def snapshot(self, device_sn: str) -> dict:
        """Every property as flat keys ("pd.soc"). An offline station returns its old values."""
        return self._get("/device/quota/all", sn=device_sn) or {}

    def device(self, device_sn: str) -> dict:
        """The device's entry in the account's list: deviceName, online, ..."""
        for device in self._get("/device/list") or []:
            if device.get("sn") == device_sn:
                return device
        raise EcoFlowError("DEVICE_SN isn't on this EcoFlow account")

    def mqtt_credentials(self) -> MqttCredentials:
        data = self._get("/certification") or {}
        try:
            return MqttCredentials(
                username=data["certificateAccount"],
                password=data["certificatePassword"],
                host=data["url"],
                port=int(data["port"]),
                tls=data.get("protocol", "mqtts") != "mqtt",
            )
        except (KeyError, ValueError) as exc:
            raise EcoFlowError("Unexpected MQTT login from EcoFlow") from exc
