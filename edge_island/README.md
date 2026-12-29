# Edge Island for Windows

[Project overview](../README.md) · [Download the installer](https://github.com/Guruvishnu444/Dynamic-island/releases/latest/download/EdgeIslandSetup.exe) · [Interactive demo](https://guruvishnu444.github.io/Dynamic-island/#preview) · [MIT License](LICENSE)

## Install and open

1. Download `EdgeIslandSetup.exe` for 64-bit Windows 10 or 11. Setup includes the Python runtime.
2. Quit any running copy of Edge Island, run setup and choose whether to launch at sign-in.
3. Start **Edge Island** from the Start menu. Hover over the line at the top of your screen or press **Ctrl+Alt+I**.

Scroll over the panel header or select a control at the bottom to change pages. Move the pointer away to collapse the panel. The [seven default pages](../README.md#inside-the-island) include media controls, notes, a timer, calendar, system monitor, clipboard and file tray.

<p align="center">
  <img src="../docs/screenshots/now-playing.png" width="385" alt="Now Playing while the Windows player is idle">
  <img src="../docs/screenshots/system-info.png" width="385" alt="System Info with sample CPU, RAM, disk, battery and network readings">
</p>

The screenshots show the Prism theme on `main` with sample data. In v1.1.0, page controls may appear as icons.

## Settings and shortcuts

Select the gear on the panel or right-click the tray icon and choose **Settings**. Use **Shell** to pick a monitor and screen edge, **Appearance** to change the theme and edge line, and **Modules** to choose and reorder pages. Select **Save & Apply** when you finish.

<details>
<summary>View the Appearance settings</summary>

![Appearance settings with a live preview, Prism colors and edge line controls](../docs/screenshots/settings.png)

</details>

| Default shortcut | Action |
| --- | --- |
| `Ctrl+Alt+I` | Open or close the panel |
| `Ctrl+Alt+D` | Pause or resume Edge Island |
| `Ctrl+Alt+N` | Create a sticky note |
| `Ctrl+Alt+P` | Play or pause media |
| `Ctrl+Alt+Left` / `Ctrl+Alt+Right` | Go to the previous or next track |
| `Ctrl+Tab` / `Ctrl+Shift+Tab` | Move forward or back one page |
| `Ctrl+1` through `Ctrl+7` | Jump to a page in the default seven-page layout |
| `Esc` | Close the panel |

The last three rows apply while the panel has focus. If another app uses a global shortcut, change it in **Settings → Shortcuts**.

## Privacy and storage

Open `%LOCALAPPDATA%\EdgeIsland\` in File Explorer to find settings, themes, notes, calendar data, logs and caches. On first run from source, Edge Island uses [config.json](config.json) to seed your settings. Later changes stay in your Windows profile.

- **Clipboard history** stays in memory by default. Enabling persistence saves copied text and images locally without encryption.
- **File Tray** stores paths. Moving or deleting the original file can break its shortcut.
- **Lyrics and Weather** each require permission to make network requests.
- **Updates** run automatically by default for installed copies. Update portable and source copies manually.

## Run from source

Install 64-bit Python 3.12. Open PowerShell in the repository root, one level above this folder.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r edge_island\requirements.txt
.\.venv\Scripts\python.exe edge_island\main.py
```

Use `.\.venv\Scripts\pythonw.exe edge_island\main.py` to launch without a console. Quit the running app from its tray menu before switching between installed and source copies.

## Test and build

Use the same virtual environment and working directory.

```powershell
.\.venv\Scripts\python.exe -m pip install -r edge_island\requirements-dev.txt -r edge_island\requirements-build.txt
.\.venv\Scripts\python.exe -m pytest edge_island\tests -q
.\.venv\Scripts\python.exe edge_island\build.py
```

The portable build goes to `edge_island\dist\EdgeIsland\`. Keep the whole folder together, including `_internal`, `modules`, `themes`, `LICENSE.txt` and `licenses`. Run `EdgeIsland.exe` from that folder.

See [Architecture](../docs/ARCHITECTURE.md) for the code layout and [Releasing Edge Island](RELEASING.md) for installer builds, signing and release checks.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| The panel is missing | Press `Ctrl+Alt+I`. Check the tray menu for a paused state and **Shell** for the selected monitor and full-screen behavior. |
| A media control is unavailable | Start playback in a compatible player. Windows only exposes the controls and artwork the player provides. |
| A module fails to load | Check **Modules** and look for its name in `%LOCALAPPDATA%\EdgeIsland\logs\edge_island.log`. |
| Notifications or Do Not Disturb are unavailable | Windows can restrict these APIs for unpackaged applications. Other tools can still run. |
| Windows blocks the unsigned installer | Keep Windows protections enabled. Use the [source instructions](#run-from-source) if permitted on your device. |
| A build reports a missing package or version mismatch | Run the installation commands above using the same `.venv\Scripts\python.exe` for each step. |

<details>
<summary>Historical resource measurements</summary>

| State | CPU | Private RAM | Working set (RSS) | Date |
| --- | ---: | ---: | ---: | --- |
| Source startup without a media session | 0.006% | 44.1 MB | 85.9 MB | Measured 2026-12-05 |
| Expanded panel | 0.80% | 51.5 MB | 108.5 MB | Date unknown, [first documented 2026-12-05](https://github.com/Guruvishnu444/Dynamic-island/blob/251bb43/edge_island/README.md#benchmarks-windows-11-python-312-125-dpi) |

The startup sample covered 60 seconds. CPU time was divided by elapsed time and logical processor count. Memory values are averages. Results vary with hardware, enabled modules and app version.

</details>

## License

The app and [repository](../LICENSE) use the [MIT License](LICENSE). Builds from this source include the app license in `LICENSE.txt`. The `licenses` folder contains dependency notices, including the [Qt license texts](packaging/licenses/), Python's license and a package list in `ThirdParty.txt`.

AI tools helped build and document Edge Island.
