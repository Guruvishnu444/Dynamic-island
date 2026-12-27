# Edge Island

Edge Island puts seven tools in a small panel at the edge of your Windows desktop. Hover over the line at the top of the screen to open it. Move away to close it.

> Screenshot placeholder — the expanded panel on a Windows desktop.

## Install

1. [Download the installer](https://github.com/Guruvishnu444/Dynamic-island/releases/latest) for 64-bit Windows 10 or 11.
2. Quit any running copy. Run `EdgeIslandSetup.exe` and choose whether to start at sign-in. Setup includes Python.
3. Open Edge Island from the Start menu. Right-click its tray icon to open Settings.

Press `Ctrl+Alt+I` to toggle the panel. Scroll over the header or use the controls along the bottom to switch pages. With the panel focused, press `Ctrl+Tab` to change pages or `Esc` to close it.

## Run from source

Install 64-bit Python 3.12 and run these commands in PowerShell from the repository root.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r edge_island\requirements.txt
.\.venv\Scripts\python.exe edge_island\main.py
```

## Features

- **Music** shows the current track and controls a compatible player.
- **Sticky Notes** saves notes and checklists. Press `Ctrl+Alt+N` for a new note.
- **Timer** runs countdowns, a stopwatch, and Pomodoro sessions.
- **Calendar** stores local events and reminders.
- **System Info** shows CPU, memory, disk, battery, and network use.
- **Clipboard** keeps a searchable history in memory by default.
- **File Tray** holds shortcuts to files and folders for drag and drop.

Use Settings to change the dock position, appearance, shortcuts, and page order. The app stores settings and local data in `%LOCALAPPDATA%\EdgeIsland`.

## Build

After setting up the source environment, install the development and build dependencies.

```powershell
.\.venv\Scripts\python.exe -m pip install -r edge_island\requirements-dev.txt -r edge_island\requirements-build.txt
.\.venv\Scripts\python.exe -m pytest edge_island\tests -q --basetemp .pytest-tmp
.\.venv\Scripts\python.exe edge_island\build.py
```

The portable app is in `edge_island\dist\EdgeIsland`. See [Windows releases](RELEASING.md) for installer builds and [Architecture](../docs/ARCHITECTURE.md) for the code layout.

## Known limitations

- Windows may block the installer because it lacks a Windows publisher certificate. Keep Windows protections enabled.
- Only installed copies check for updates. Source and portable copies require manual updates.
- Media controls depend on what the player exposes to Windows. Some players omit artwork or seeking.
- Windows can deny notification access to unpackaged apps.

## Historical measurements

| State | CPU | Private RAM | Working set (RSS) | Date |
| --- | ---: | ---: | ---: | --- |
| Source startup without a media session | 0.006% | 44.1 MB | 85.9 MB | Measured 2026-12-05 |
| Expanded panel | 0.80% | 51.5 MB | 108.5 MB | Measurement date unknown, [first documented 2026-12-05](https://github.com/Guruvishnu444/Dynamic-island/blob/251bb43/edge_island/README.md#benchmarks-windows-11-python-312-125-dpi) |

The startup sample covered 60 seconds. CPU time was divided by elapsed time and logical processor count. Memory values are averages.

AI tools helped build and document Edge Island.
