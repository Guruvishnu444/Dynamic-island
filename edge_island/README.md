# Edge Island

A lightweight, customizable Dynamic Island / edge dock for Windows 11 (and Windows 10) built with Python 3.12, PySide6, WinRT, pycaw, and native Win32 APIs.

## Quick Start

```powershell
# Launch hidden (pythonw.exe)
.\edge_island\run.ps1

# Launch with console logs
.\edge_island\run.ps1 -Console
```

## Features

- **Island Shell**: Frameless, translucent, always-on-top, hidden from taskbar and Alt-Tab (`WS_EX_TOOLWINDOW`), DPI-aware, multi-monitor, configurable dock side (`top`, `bottom`, `left`, `right`), optional notch style, soft glow tinted by album art.
- **Interactions**: Hover to expand, click to pin open, click outside to collapse, right-click menu, scroll over pill for volume, middle-click for play/pause, drag horizontally between module pages, drag-and-drop files/URLs onto the island to add Quick Apps.
- **Global Hotkeys**: Configurable Win32 `RegisterHotKey` shortcuts (`Ctrl+Alt+I` toggle, `Ctrl+Alt+P` play/pause, `Ctrl+Alt+Right/Left` next/prev, `Ctrl+Alt+Up/Down` volume).
- **Live Activity Queue**: Higher-priority transient activities (volume HUD, notifications, clipboard toast, charging, timer) temporarily take over the compact pill and return cleanly.
- **Built-in Modules**:
  - `media`: Event-driven Windows SMTC (`GlobalSystemMediaTransportControls`) with album art, dominant-color glow, seekable progress bar, shuffle/repeat, and multi-session switcher.
  - `volume`: Event-driven master volume/mute HUD and per-app audio mixer (`pycaw`).
  - `quick_apps`: Launchers for apps, folders, URLs, and scripts with icon extraction and UI reordering.
  - `system_stats`: Battery %/ETA + charging HUD, CPU, RAM, disk, network throughput, and optional LibreHardwareMonitor temperatures.
  - `clock`: Idle pill clock + expanded date/time card.
  - `timer`: Countdown presets, custom timer, stopwatch, and Pomodoro cycles.
  - `clipboard`: Event-driven history (All / Images / URLs / Text / Pinned), search, pinning, and Windows password-manager exclusion awareness.
  - Opt-in / Off-by-default: `lyrics` (LRCLIB + disk cache), `visualizer` (WASAPI loopback FFT), `weather` (Open-Meteo, no API key), `notifications` (`UserNotificationListener`), `mascot` (cursor-tracking eyes).
- **Live Hot-Reload & Safe Mode**: Editing `config.json` or `themes/*.json` applies immediately. Invalid `config.json` falls back to safe defaults with a notice.

## Writing a Plugin

Drop any `.py` file (not starting with `_`) into `edge_island/modules/` subclassing `IslandModule`. See `edge_island/modules/_example_plugin.py` for a complete template.

## Building an Executable

```powershell
.\edge_island\build.ps1
```

Outputs a standalone `--noconsole --onedir` bundle to `edge_island/dist/EdgeIsland/EdgeIsland.exe`.

## Windows Unpackaged App Notes

- **Notifications**: On Windows 11, `UserNotificationListener.request_access_async()` succeeds, while `add_notification_changed` raises `ERROR_NOT_FOUND` (`-2147023728`) for unpackaged Win32 executables; Edge Island automatically falls back to lightweight 3-second async toast polling via `get_notifications_async()`.
- **System Temperatures**: Reported only if LibreHardwareMonitor is actively running with its local web server (`127.0.0.1:8085`).
- **Application Control / Smart App Control**: If Windows Application Control blocks unsigned `EdgeIsland.exe` or `pythonw.exe`, `run.ps1` automatically falls back to launching `.venv\Scripts\python.exe` with `-WindowStyle Hidden`.

