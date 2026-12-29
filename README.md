<h1 align="center">
  <img src="docs/mark.svg" width="64" alt=""><br>
  Edge Island
</h1>

<p align="center">
  Seven desktop tools in a panel that opens at the edge of your Windows screen.
</p>

<p align="center">
  <strong><a href="https://github.com/Guruvishnu444/Dynamic-island/releases/latest/download/EdgeIslandSetup.exe">Download for Windows</a></strong> ·
  <a href="https://guruvishnu444.github.io/Dynamic-island/#preview">Try the interactive demo</a> ·
  <a href="https://github.com/Guruvishnu444/Dynamic-island/releases/latest">Release notes</a> ·
  <a href="edge_island/README.md">App guide</a>
</p>

<p align="center">
  <a href="https://guruvishnu444.github.io/Dynamic-island/#preview">
    <img src="docs/screenshots/now-playing.png" width="580" alt="Now Playing with the orange waveform, playback controls and seven page dots">
  </a>
</p>

Hover over the thin line at the top of your screen to open Edge Island. Scroll over the header to switch tools, then move the pointer away to tuck the panel back into the edge.

## Get started

1. [Download EdgeIslandSetup.exe](https://github.com/Guruvishnu444/Dynamic-island/releases/latest/download/EdgeIslandSetup.exe) for **64-bit Windows 10 or 11**. The installer includes Python.
2. Quit any running copy of Edge Island. Run the installer and choose whether to start at sign-in.
3. Open **Edge Island** from the Start menu. Press **Ctrl+Alt+I** to toggle the panel or select the gear to open **Settings**.

The installer is unsigned. If Windows blocks it, keep your protections enabled and see [Run from source](edge_island/README.md#run-from-source).

## Inside the island

<p align="center">
  <img src="docs/screenshots/sticky-notes.png" width="390" alt="Sticky Notes with a pinned weekend hike and a packing checklist">
  <img src="docs/screenshots/timer.png" width="390" alt="A running Pomodoro work session with 18 minutes and 42 seconds left">
</p>

| Page | What you can do |
| --- | --- |
| **Now Playing** | Pause, skip or seek in a compatible Windows media player. |
| **Sticky Notes** | Press **Ctrl+Alt+N** to jot down a thought, pin a note or make a checklist. |
| **Timer & Pomodoro** | Start a countdown, time a task or alternate work and breaks. |
| **Calendar** | Keep local events and set reminders. |
| **System Info** | Check CPU, memory, disk, battery and network activity. |
| **Clipboard** | Search recent text and images. History stays in memory by default. |
| **File Tray** | Drop files and folders here, then drag them into another app. The tray stores paths. |

These screenshots show the Windows app built from `main` with sample data. The v1.1.0 installer can show page icons in place of the dots.

## Make it yours

Choose a screen edge, change the theme, reorder the pages or assign shortcuts in **Settings**. With the panel focused, use **Ctrl+Tab** to change pages and **Esc** to close it.

[Settings and shortcuts](edge_island/README.md#settings-and-shortcuts) · [Privacy and storage](edge_island/README.md#privacy-and-storage) · [Troubleshooting](edge_island/README.md#troubleshooting)

## Development

Edge Island uses Python 3.12, PySide6 and Windows APIs. The [developer guide](edge_island/README.md#run-from-source) covers local setup, tests and portable builds. See the [architecture overview](docs/ARCHITECTURE.md) for the code layout and the [release guide](edge_island/RELEASING.md) for Windows packaging.

## License

Edge Island is released under the [MIT License](LICENSE). The [Windows app](edge_island/LICENSE) uses the same license. [Bundled libraries](edge_island/packaging/licenses/) and the [DM Sans font](docs/dm-sans-LICENSE.txt) have their own terms.

AI tools helped with development and documentation.
