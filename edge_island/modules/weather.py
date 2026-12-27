"""Opt-in Open-Meteo weather module (no API key, off by default)."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import threading
from typing import Any, Optional
import urllib.parse
import urllib.request

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.core.theme import THEME_COLORS
from edge_island.core.persistence import atomic_write_text
from edge_island.ui.widgets.icons import make_icon

log = get_logger("modules.weather")

_WMO_MAP: dict[int, tuple[str, str]] = {
    0: ("Clear", "Clear"),
    1: ("Clear", "Mostly Clear"),
    2: ("Cloudy", "Partly Cloudy"),
    3: ("Cloudy", "Overcast"),
    45: ("Fog", "Fog"),
    48: ("Fog", "Rime Fog"),
    51: ("Drizzle", "Light Drizzle"),
    53: ("Drizzle", "Drizzle"),
    55: ("Drizzle", "Dense Drizzle"),
    61: ("Rain", "Light Rain"),
    63: ("Rain", "Rain"),
    65: ("Rain", "Heavy Rain"),
    71: ("Snow", "Snow"),
    80: ("Showers", "Showers"),
    95: ("Storm", "Thunderstorm"),
}


def _wmo_info(code: int) -> tuple[str, str]:
    return _WMO_MAP.get(code, ("Weather", f"Code {code}"))


def _finite_number(value: Any, minimum: float, maximum: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and minimum <= number <= maximum else None


def validate_weather_payload(value: Any) -> dict[str, Any] | None:
    """Keep only the small, typed subset of a valid Open-Meteo response."""
    if not isinstance(value, dict) or not isinstance(value.get("current"), dict):
        return None
    raw = value["current"]
    current: dict[str, int | float] = {}
    for name, low, high in (
        ("temperature_2m", -100, 70),
        ("apparent_temperature", -120, 90),
        ("relative_humidity_2m", 0, 100),
        ("wind_speed_10m", 0, 500),
    ):
        number = _finite_number(raw.get(name), low, high)
        if number is None:
            return None
        current[name] = number
    code = raw.get("weather_code")
    if isinstance(code, bool) or not isinstance(code, int) or not 0 <= code <= 999:
        return None
    current["weather_code"] = code

    daily: dict[str, list[Any]] = {
        "time": [], "temperature_2m_max": [], "temperature_2m_min": [], "weather_code": []
    }
    raw_daily = value.get("daily")
    if raw_daily is not None:
        if not isinstance(raw_daily, dict):
            return None
        dates = raw_daily.get("time", [])
        highs = raw_daily.get("temperature_2m_max", [])
        lows = raw_daily.get("temperature_2m_min", [])
        codes = raw_daily.get("weather_code", [])
        if not all(isinstance(items, list) for items in (dates, highs, lows, codes)):
            return None
        count = min(3, len(dates), len(highs), len(lows), len(codes))
        for index in range(count):
            day = dates[index]
            if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                return None
            high = _finite_number(highs[index], -100, 70)
            low = _finite_number(lows[index], -100, 70)
            day_code = codes[index]
            if high is None or low is None or isinstance(day_code, bool) or not isinstance(day_code, int) or not 0 <= day_code <= 999:
                return None
            daily["time"].append(day)
            daily["temperature_2m_max"].append(high)
            daily["temperature_2m_min"].append(low)
            daily["weather_code"].append(day_code)
    return {"current": current, "daily": daily}


class _WeatherSignals(QObject):
    updated = Signal(object)

    def __init__(self, module: "WeatherModule") -> None:
        super().__init__()
        self._module = module
        self.updated.connect(self._deliver)

    @Slot(object)
    def _deliver(self, value: Any) -> None:
        self._module._on_data_ready(value)


class WeatherModule(IslandModule):
    id = "weather"
    name = "Weather"
    description = "Opt-in Open-Meteo weather forecast (no API key required)."
    priority = 25
    default_enabled = False

    def __init__(self) -> None:
        super().__init__()
        self._signals = _WeatherSignals(self)

        self._timer = QTimer()
        self._timer.timeout.connect(self.refresh)
        self._stopped = True
        self._fetch_pending = False
        self._generation = 0
        self._network_enabled = False
        self._cache_file: Optional[Path] = None
        self._data: Optional[dict[str, Any]] = None

        self._expanded: Optional[QWidget] = None
        self._city_lbl: Optional[QLabel] = None
        self._temp_lbl: Optional[QLabel] = None
        self._cond_lbl: Optional[QLabel] = None
        self._forecast_lbl: Optional[QLabel] = None
        self._net_btn: Optional[QPushButton] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._stopped = False
        self._network_enabled = bool(self.settings().get("network_enabled", False))
        data_dir = ctx.data_dir or ctx.app_dir
        self._cache_file = data_dir / "weather.json"
        self._cache_file.parent.mkdir(parents=True, exist_ok=True)
        if self._cache_file.exists():
            try:
                if self._cache_file.stat().st_size <= 1_000_000:
                    cached = json.loads(self._cache_file.read_text(encoding="utf-8"))
                    self._data = validate_weather_payload(cached)
            except (OSError, ValueError, OverflowError, RecursionError):
                log.debug("Could not read cached weather", exc_info=True)
        self._configure_timer()
        if self.settings().get("network_enabled", False):
            self.refresh()

    def stop(self) -> None:
        self._timer.stop()
        self._stopped = True
        self._generation += 1

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(4, 4, 4, 4)
            root.setSpacing(6)

            top = QHBoxLayout()
            self._city_lbl = QLabel("Weather")
            self._city_lbl.setProperty("muted", True)
            self._net_btn = QPushButton("Online: OFF")
            self._net_btn.setFixedHeight(22)
            self._net_btn.clicked.connect(self._toggle_network)
            self._ref_btn = QPushButton("")
            self._ref_btn.setFixedSize(24, 22)
            self._ref_btn.setToolTip("Refresh weather")
            self._ref_btn.setIcon(
                make_icon(
                    "refresh",
                    str(self.ctx.theme.data.get("text_primary", THEME_COLORS["text_primary"])) if self.ctx else THEME_COLORS["text_primary"],
                    13,
                )
            )
            self._ref_btn.clicked.connect(self.refresh)
            top.addWidget(self._city_lbl, 1)
            top.addWidget(self._net_btn)
            top.addWidget(self._ref_btn)
            root.addLayout(top)

            self._temp_lbl = QLabel("--°")
            f = QFont()
            f.setPointSize(22)
            f.setBold(True)
            self._temp_lbl.setFont(f)
            self._temp_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            self._cond_lbl = QLabel("Offline (enable Open-Meteo opt-in)")
            self._cond_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            self._forecast_lbl = QLabel("")
            self._forecast_lbl.setProperty("muted", True)
            self._forecast_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            root.addWidget(self._temp_lbl)
            root.addWidget(self._cond_lbl)
            root.addWidget(self._forecast_lbl)
            self._expanded = w

        self._render()
        return self._expanded

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            enabled = bool(self.settings().get("network_enabled", False))
            changed = enabled != self._network_enabled
            if changed:
                self._network_enabled = enabled
                self._generation += 1
            self._configure_timer()
            if changed and enabled:
                self.refresh()
            self._render()

    def _configure_timer(self) -> None:
        mins = max(5, int(self.settings().get("refresh_minutes", 30)))
        self._timer.setInterval(mins * 60 * 1000)
        if self.settings().get("network_enabled", False):
            self._timer.start()
        else:
            self._timer.stop()

    def _toggle_network(self) -> None:
        if not self.ctx:
            return
        cur = bool(self.settings().get("network_enabled", False))
        self.ctx.config.set_value(not cur, "module_settings", "weather", "network_enabled")
        self._configure_timer()
        if not cur:
            self.refresh()
        self._render()

    def refresh(self) -> None:
        if self._stopped or not self.settings().get("network_enabled", False):
            self._render()
            return
        if self._fetch_pending:
            return
        self._fetch_pending = True
        generation = self._generation
        lat = float(self.settings().get("latitude", 12.9716))
        lon = float(self.settings().get("longitude", 77.5946))
        unit = str(self.settings().get("unit", "celsius")).lower()
        temp_unit = "fahrenheit" if unit == "fahrenheit" else "celsius"
        threading.Thread(
            target=self._fetch_worker, args=(lat, lon, temp_unit, generation), daemon=True,
            name="EdgeIslandWeather",
        ).start()

    def _fetch_worker(self, lat: float, lon: float, temp_unit: str, generation: int) -> None:
        params = {
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min,weather_code",
            "temperature_unit": temp_unit,
            "timezone": "auto",
            "forecast_days": "3",
        }
        url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(url, timeout=6.0) as resp:
                raw = resp.read(1_000_001)
            if len(raw) > 1_000_000:
                raise ValueError("weather response exceeds the 1 MB limit")
            data = validate_weather_payload(json.loads(raw.decode("utf-8")))
        except Exception as exc:
            log.debug("Open-Meteo fetch failed (%s)", type(exc).__name__)
            data = None
        if data is not None and generation == self._generation and not self._stopped and self._cache_file is not None:
            try:
                atomic_write_text(self._cache_file, json.dumps(data))
            except (OSError, TypeError, ValueError, RecursionError):
                log.debug("Could not save the weather cache", exc_info=True)
        self._signals.updated.emit((generation, data))

    def _on_data_ready(self, data: Any) -> None:
        generation, payload = data if isinstance(data, tuple) and len(data) == 2 else (-1, None)
        self._fetch_pending = False
        if generation != self._generation or self._stopped:
            if not self._stopped and self.settings().get("network_enabled", False):
                self.refresh()
            return
        valid = validate_weather_payload(payload)
        if valid is not None:
            self._data = valid
            self._render()

    def _render(self) -> None:
        if self._expanded is None:
            return
        city = str(self.settings().get("city", "Local"))
        net = bool(self.settings().get("network_enabled", False))
        unit_sym = "°F" if str(self.settings().get("unit", "celsius")).lower() == "fahrenheit" else "°C"

        self._city_lbl.setText(city)
        self._net_btn.setText("Online: ON" if net else "Online: OFF (Opt-in)")

        if not self._data or "current" not in self._data:
            self._temp_lbl.setText("--°")
            self._cond_lbl.setText("Offline · Enable Open-Meteo to fetch" if not net else "Loading weather...")
            self._forecast_lbl.setText("")
            return

        cur = self._data["current"]
        _, desc = _wmo_info(int(cur.get("weather_code", 0)))
        temp = cur.get("temperature_2m", "--")
        feels = cur.get("apparent_temperature", "--")
        hum = cur.get("relative_humidity_2m", "--")
        wind = cur.get("wind_speed_10m", "--")

        self._temp_lbl.setText(f"{temp}{unit_sym}")
        self._cond_lbl.setText(f"{desc} · Feels {feels}{unit_sym} · {hum}% RH · {wind} km/h")

        daily = self._data.get("daily", {})
        dates = daily.get("time", [])
        hi = daily.get("temperature_2m_max", [])
        lo = daily.get("temperature_2m_min", [])
        codes = daily.get("weather_code", [])
        parts = []
        for i in range(min(3, len(dates), len(hi), len(lo), len(codes))):
            d_tag, _ = _wmo_info(int(codes[i]))
            parts.append(f"{dates[i][5:]}: {d_tag} {lo[i]}..{hi[i]}{unit_sym}")
        self._forecast_lbl.setText("   |   ".join(parts))
