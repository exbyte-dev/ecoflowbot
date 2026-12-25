"""What the station reports, as typed values. Anything it hasn't said is None."""

from dataclasses import dataclass, field
from typing import Any

GRID_MIN_VOLTS = 80
NO_ESTIMATE_MINUTES = 5900  # the station sends ~5999 when it can't tell

# Serial prefix -> family. The families take slightly different commands.
_FAMILIES = {
    "R331": "delta2", "R335": "delta2",
    "R351": "delta2max", "R354": "delta2max",
    "R601": "river2", "R603": "river2", "R611": "river2",
    "R613": "river2", "R621": "river2", "R623": "river2",
}


def family_of(device_sn: str) -> str:
    return _FAMILIES.get(device_sn[:4].upper(), "delta2")


@dataclass
class DeviceState:
    values: dict[str, Any] = field(default_factory=dict)
    family: str = "delta2"
    name: str = "EcoFlow"
    online: bool | None = None
    updated_at: float = 0.0  # unix time of the last fresh reading, 0 = never

    def num(self, *keys: str) -> float | None:
        for key in keys:
            try:
                return float(self.values[key])
            except (KeyError, TypeError, ValueError):
                continue
        return None

    def _flag(self, *keys: str) -> bool | None:
        value = self.num(*keys)
        return None if value is None else value == 1

    def _volts(self, key: str) -> float | None:
        millivolts = self.num(key)
        return None if millivolts is None else millivolts / 1000

    @property
    def soc(self) -> float | None:
        return self.num("pd.soc", "bms_emsStatus.lcdShowSoc", "bms_bmsStatus.soc")

    @property
    def watts_in(self) -> float | None:
        return self.num("pd.wattsInSum", "inv.inputWatts")

    @property
    def watts_out(self) -> float | None:
        return self.num("pd.wattsOutSum", "inv.outputWatts")

    @property
    def solar_watts(self) -> float | None:
        return self.num("mppt.inWatts")

    @property
    def grid_volts(self) -> float | None:
        return self._volts("inv.acInVol")

    @property
    def grid(self) -> bool | None:
        """Is the grid there? Judged by voltage: a full battery draws no watts from a working grid."""
        volts, watts = self.grid_volts, self.num("inv.inputWatts")
        if volts is None and watts is None:
            return None
        return (volts or 0) > GRID_MIN_VOLTS or (watts or 0) > 5

    @property
    def direction(self) -> str:
        if self.watts_in is None or self.watts_out is None:
            return "unknown"
        if self.watts_in > self.watts_out + 3:
            return "charging"
        return "discharging" if self.watts_out > self.watts_in + 3 else "idle"

    @property
    def remaining_minutes(self) -> int | None:
        key = {"charging": "chgRemainTime", "discharging": "dsgRemainTime"}.get(self.direction)
        minutes = self.num(f"bms_emsStatus.{key}") if key else None
        return int(minutes) if minutes and 0 < minutes < NO_ESTIMATE_MINUTES else None

    def output(self, name: str) -> bool | None:
        """Is an output ("ac", "usb", "dc") on? None if this model doesn't have or report it."""
        if name == "ac":
            return self._flag("inv.cfgAcEnabled") if self.family == "delta2max" \
                else self._flag("mppt.cfgAcEnabled", "inv.cfgAcEnabled")
        if name == "usb":
            return None if self.family == "river2" else self._flag("pd.dcOutState")
        return self._flag("pd.carState")
