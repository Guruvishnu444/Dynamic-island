# Edge Island

A lightweight Dynamic Island and screen-edge blade for Windows 11 (and Windows 10) built with Python 3.12, PySide6, WinRT / signed PowerShell SMTC fallback, and native Win32 APIs.

## Install on Windows

[Download Edge Island](https://guruvishnu444.github.io/Dynamic-island/) for 64-bit Windows 10 or 11, or [view the release files and checksum](https://github.com/Guruvishnu444/Dynamic-island/releases/latest). Quit Edge Island before running setup. Python is bundled.

The installer has no Windows publisher certificate. If Windows Application Control blocks it, leave your security settings enabled.

- Setup adds a Start menu shortcut. Start at sign-in is selected by default.
- Hover over the thin line at the top center or press `Ctrl+Alt+I`. Right-click the tray icon to open Settings.
- Under Shell, control startup and automatic updates. Installed copies look for a newer stable release after launch and daily. The app verifies the signed manifest and the downloaded installer, then applies it at the next launch. To update sooner, use the tray menu.
- Source and portable copies do not self-update. To uninstall a setup installation, quit from the tray and use Windows Settings → Apps. Local data stays in `%LOCALAPPDATA%\EdgeIsland`.
- [Build and publish a Windows release](RELEASING.md).

## Run from source

```powershell
# Launch hidden (pythonw.exe / CPython)
.\.venv\Scripts\pythonw.exe .\edge_island\main.py

# Launch with console logs
.\.venv\Scripts\python.exe .\edge_island\main.py
```

## Features

- **Always-Visible Edge Blade + Spring Pop-Up**:
  - The rounded `120×4 px` line sits flush against the screen edge. Move the pointer all the way to the edge over the line and pause to open the island. Moving away before the reveal delay ends cancels the hover. Settings → Style lets you adjust the length, thickness, offset, and color. Hiding the line keeps a `14 px` invisible target at the screen edge.
  - Hover reveals with true damped spring physics (`Smooth`, `Snappy` 340/28, `Bouncy`, speed multiplier `0.5–2.0`, Windows 11 EcoQoS throttling disabled only while animating).
  - Supports `primary`, `follow_mouse`, or indexed monitor; `top` / `bottom` / `left` / `right` dock sides; `pill`, `notch`, or `rounded-rect` shapes; scale `0.80–1.30`; and `X/Y` offsets.
- **Scroll & Page Navigation**:
  - Click a tab icon, use the wheel, or swipe on the touchpad. Hover over an icon for its page name and shortcut. Smaller panels use compact indicators. When you reach the end of a list, keep scrolling for 180 ms to switch pages.
  - With the island focused, use `Ctrl+Tab` or `Ctrl+Shift+Tab` to move between pages, `Ctrl+1` through `Ctrl+9` to jump directly, and `Esc` to collapse.
  - Adjust transitions, smoothing, snap strength, and reduced motion in Settings → Pages.
- **Themes & Appearance**:
  - **Prism** is the default theme. The 464 × 220 panel blends between page colors as you switch tabs. Music uses lavender and pink, Notes uses gold and peach, Timer uses cyan and blue, Calendar uses coral and apricot, System Info uses mint and teal, Clipboard uses sky blue and periwinkle, and File Tray uses lime and gold.
  - In Settings → Style, you can change the Music accent or switch to **Midnight Blue** (`default`) for a single accent across pages. The collapsed edge line has a separate color setting.
- **Built-in Modules (Default Page Order)**:
  - Music playback leaves the edge line in place. Open the Music tab for artwork, track details and playback controls.
  - `media`: SMTC chain (`winrt` -> `winsdk` -> signed hidden `powershell.exe` WindowsRuntime `AsTask` JSON-lines helper -> Win32 media keys with one-time notice).
  - `sticky_notes`: Local atomic storage in `%LOCALAPPDATA%\EdgeIsland\notes.json` (`.bak` + corrupt recovery), Text & Checklist modes, NFKD diacritic-insensitive search, monochrome or classic palettes, `Ctrl+Alt+N` quick note, `Ctrl+Shift+V` paste-as-note, pop-out floating sticky windows (hide in fullscreen), single-timer reminders (Snooze/Done + tray alert), Markdown export, JSON backup/restore.
  - `timer`: Countdown presets, custom timer, stopwatch, Pomodoro cycles.
  - `calendar`: Offline month view with saved local events, editable event times, and one-shot reminders through the island and system tray.
  - `system_stats` shows live CPU, RAM and disk gauges, battery and charging status, network throughput, and optional LibreHardwareMonitor temperatures.
  - `clipboard`: In-memory by default (`persist_history = false`), password-manager exclusions respected.
  - `file_tray`: Up to `50` file/folder path refs in `%LOCALAPPDATA%\EdgeIsland\file_tray.json`; drag over edge line to open, drag files out, dim/prune missing files.
  - Opt-in (`enabled = false`): `lyrics` (with `sync_offset_ms` `-2000..+2000`), `weather`, `notifications`, `visualizer`, `mascot`.
- **Live Indicators**: Camera (green) & Mic (orange) privacy dots via `CapabilityAccessManager\ConsentStore`, Windows 11 notification mode for DND when exposed to the app, and opt-in Caps/Num Lock pill (`GetKeyState`). DND is independent from fullscreen handling; `SHQueryUserNotificationState` is used only for fullscreen/presentation auto-hide.
- **Fullscreen Auto-Hide**: `hide` removes the blade and island; `minimal` keeps only the noninteractive edge blade visible. Per-process overrides are supported through `behavior.auto_hide_rules` in `config.json`.
- **Global Hotkeys & Second-Instance IPC**: Configurable Win32 `RegisterHotKey` (`Ctrl+Alt+I` toggle, `Ctrl+Alt+D` hide/show at 0% CPU, `Ctrl+Alt+P/Left/Right` media, `Ctrl+Alt+N` quick note) with 500 ms retry & conflict status; second launch signals running instance to pop open via `QLocalSocket`.

## Runtime Data Location

All mutable user state (`config.json`, imported themes, `logs\`, `notes.json`, `calendar_events.json`, `file_tray.json`, optional `clipboard_history.json`, `lyrics_cache\`, `weather.json`) is stored in `%LOCALAPPDATA%\EdgeIsland\` for both source and frozen runs. An existing source-side `config.json` and bundled themes are copied there once during first launch; runtime changes do not overwrite source files.

## Benchmarks

Recorded process measurements for Edge Island; collection details and dates follow:

| State | CPU (%) | Private RAM (MB) | Working Set RSS (MB) |
| --- | --- | --- | --- |
| Source startup (no media session) | `0.006%` | `44.1 MB` | `85.9 MB` |
| Expanded view | `0.80%` | `51.5 MB` | `108.5 MB` |

The source row is a 60-second process sample from 2026-12-05. CPU is the process CPU-time delta divided by elapsed time and logical processor count; RAM columns are mean private bytes and working-set RSS. The expanded-view and music-playing rows above are earlier measurements and were not re-sampled in this session.

## Tests & Building

```powershell
# Run unit tests
.\.venv\Scripts\python.exe -m pytest edge_island\tests -v --basetemp .pytest-tmp

# Install the pinned build tool before packaging
.\.venv\Scripts\python.exe -m pip install -r edge_island\requirements-build.txt

# Build standalone bundle (edge_island\dist\EdgeIsland\EdgeIsland.exe)
.\.venv\Scripts\python.exe .\edge_island\build.py
```

## Windows Notes

- **Application Control / Smart App Control**: On machines with Windows Smart App Control enabled, unsigned `EdgeIsland.exe` compiled by PyInstaller may be blocked at launch. Run from source with the Python commands above or use a properly signed release. Do not weaken Windows security settings.
- **Notifications**: `UserNotificationListener` may report unavailable/denied for unpackaged Win32 apps depending on Windows policy and gracefully disables itself with a status message.
