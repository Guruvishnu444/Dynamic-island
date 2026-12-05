# Edge Island

A lightweight Dynamic Island and screen-edge blade for Windows 11 (and Windows 10) built with Python 3.12, PySide6, WinRT / signed PowerShell SMTC fallback, and native Win32 APIs.

## Quick Start

```powershell
# Launch hidden (pythonw.exe / CPython)
.\edge_island\run.ps1

# Launch with console logs
.\edge_island\run.ps1 -Console
```

## Features

- **Always-Visible Edge Blade + Spring Pop-Up**:
  - Idle state renders a flat rounded `120×4 px` line (configurable length, thickness, offset, color `auto` / `white` / `black` / hex, or `hide_when_idle`) inside a tiny flush `14 px` edge hit zone (`~0%` CPU, zero polling timers).
  - Hover reveals with true damped spring physics (`Smooth`, `Snappy` 340/28, `Bouncy`, speed multiplier `0.5–2.0`, Windows 11 EcoQoS throttling disabled only while animating).
  - Supports `primary`, `follow_mouse`, or indexed monitor; `top` / `bottom` / `left` / `right` dock sides; `pill`, `notch`, or `rounded-rect` shapes; scale `0.80–1.30`; and `X/Y` offsets.
- **Scroll & Page Navigation**:
  - Mouse wheel steps and touchpad swipes use spring-smoothed page motion with configurable snap strength, page transitions, reduced-motion behavior, `scroll_invert` / `scroll_wrap`, clickable bottom pagination dots + `700 ms` page name badge, and `180 ms` boundary scroll chaining over lists.
- **Themes & Appearance**:
  - **Matte Crimson** (`default`), **Mono Black** (`mono_black`), and **Mono White** (`mono_white`) with live theme reload, editable palette, optional 1 px shell hairline, and accent glow on live states.
- **Built-in Modules (Default Page Order)**:
  - `media`: SMTC chain (`winrt` -> `winsdk` -> signed hidden `powershell.exe` WindowsRuntime `AsTask` JSON-lines helper -> Win32 media keys with one-time notice).
  - `sticky_notes`: Local atomic storage in `%LOCALAPPDATA%\EdgeIsland\notes.json` (`.bak` + corrupt recovery), Text & Checklist modes, NFKD diacritic-insensitive search, monochrome or classic palettes, `Ctrl+Alt+N` quick note, `Ctrl+Shift+V` paste-as-note, pop-out floating sticky windows (hide in fullscreen), single-timer reminders (Snooze/Done + tray alert), Markdown export, JSON backup/restore.
  - `timer`: Countdown presets, custom timer, stopwatch, Pomodoro cycles.
  - `system_stats`: Monochrome bars (`>=75%` bold %, `>=90%` inverted bar), charging & `<=20%` low-battery activities, network throughput, optional LibreHardwareMonitor temps.
  - `clipboard`: In-memory by default (`persist_history = false`), password-manager exclusions respected.
  - `file_tray`: Up to `50` file/folder path refs in `%LOCALAPPDATA%\EdgeIsland\file_tray.json`; drag over edge line to open, drag files out, dim/prune missing files.
  - Opt-in (`enabled = false`): `lyrics` (with `sync_offset_ms` `-2000..+2000`), `weather`, `notifications`, `visualizer`, `mascot`.
- **Live Indicators**: Camera (green) & Mic (orange) privacy dots via `CapabilityAccessManager\ConsentStore`, DND pill via `SHQueryUserNotificationState`, opt-in Caps/Num Lock pill (`GetKeyState`).
- **Fullscreen Auto-Hide**: `hide` removes the blade and island; `minimal` keeps only the noninteractive edge blade visible. Per-process overrides are supported through `behavior.auto_hide_rules` in `config.json`.
- **Global Hotkeys & Second-Instance IPC**: Configurable Win32 `RegisterHotKey` (`Ctrl+Alt+I` toggle, `Ctrl+Alt+D` hide/show at 0% CPU, `Ctrl+Alt+P/Left/Right` media, `Ctrl+Alt+N` quick note) with 500 ms retry & conflict status; second launch signals running instance to pop open via `QLocalSocket`.

## Runtime Data Location

All runtime state (`logs\`, `notes.json`, `file_tray.json`, optional `clipboard_history.json`, `lyrics_cache\`, `weather.json`) is stored in `%LOCALAPPDATA%\EdgeIsland\` for both source and frozen runs. `config.json` and `themes\` stay alongside the app.

## Benchmarks

Recorded process measurements for Edge Island; collection details and dates follow:

| State | CPU (%) | Private RAM (MB) | Working Set RSS (MB) |
| --- | --- | --- | --- |
| Source startup (no media session) | `0.006%` | `44.1 MB` | `85.9 MB` |
| Expanded view | `0.80%` | `51.5 MB` | `108.5 MB` |
| Music playing (compact + tick) | `1.60%` | `51.3 MB` | `107.8 MB` |

The source row is a 60-second process sample from 2026-12-05. CPU is the process CPU-time delta divided by elapsed time and logical processor count; RAM columns are mean private bytes and working-set RSS. The expanded-view and music-playing rows above are earlier measurements and were not re-sampled in this session.

## Tests & Building

```powershell
# Run pure-logic unit tests
.\.venv\Scripts\python.exe -m pytest edge_island\tests -v

# Build standalone bundle (edge_island\dist\EdgeIsland\EdgeIsland.exe)
.\edge_island\build.ps1
```

## Windows Notes

- **Application Control / Smart App Control**: On machines with Windows Smart App Control enabled, unsigned `EdgeIsland.exe` compiled by PyInstaller may be blocked at launch. Use `.\edge_island\run.ps1` (signed CPython launcher in `.venv`), where `winrt` SMTC and global hotkeys run without restriction.
- **Notifications**: `UserNotificationListener` may report unavailable/denied for unpackaged Win32 apps depending on Windows policy and gracefully disables itself with a status message.
