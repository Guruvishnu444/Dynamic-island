# Edge Island architecture

All paths below are relative to [edge_island](../edge_island/).

## Startup and data

`main.py` sets DPI awareness before Qt creates any windows. `core/app.py` owns the Qt application, tray, module loader, and island window. A second launch sends `POP_OUT` through a local socket to the running instance.

`core/config.py` merges preferences with defaults and validates them. The app keeps user files under `%LOCALAPPDATA%\EdgeIsland`, separate from the checkout and bundled resources. On first launch it can copy an existing source configuration and bundled themes. `core/persistence.py` handles atomic writes for files such as the configuration.

## Window and pages

`core/island_window.py` coordinates the hidden, idle, compact, and expanded states. The tucked line uses a separate hit area. A reveal timer checks that the pointer is still there before opening. While expanded, an exit timer covers missed leave events from child widgets.

`core/animator.py` drives the window geometry. The panel lays out its contents at the target size before animating so controls stay in place. `core/scroll_physics.py` tracks fractional page positions for touchpad scrolling.

The window keeps shared state and delegates each group of methods to a mixin.

| File | Responsibility |
| --- | --- |
| `core/island_layout.py` | Select the monitor and compute the panel shape and edge hit area. |
| `core/island_input.py` | Handle pointer movement, keyboard shortcuts, drops and the context menu. |
| `core/island_paging.py` | Load pages, route wheel events and advance touchpad motion. |
| `core/island_paint.py` | Paint the panel, edge line and privacy indicators. |
| `core/page_widgets.py` | Draw the navigation dots and show snapshots during page transitions. |

## Modules

`core/module_loader.py` indexes module files, imports enabled modules on demand, and calls their lifecycle methods. Each module receives a `ModuleContext` from `core/module_base.py`. `core/event_bus.py` carries events between components. `core/activity_manager.py` selects the current compact activity and handles expiry.

The window creates page hosts in the configured order and asks a module for its expanded widget when the page is first needed. Only modules that implement `expanded_view` get a page.

## Windows integration

`core/hotkeys.py` registers global shortcuts. `core/winutil.py` handles Win32 window styles and Windows state queries. A hover should reveal the panel without taking focus from the active program. Text entry temporarily allows activation.

The Music worker tries Windows media sessions through `winrt`, then `winsdk`. It can also use a PowerShell helper that calls the Windows Runtime APIs. The last fallback sends media keys. Qt signals carry snapshots from the worker to the UI. `modules/media_art.py` handles thumbnail validation and the in-memory artwork cache.

The Music code is split between the page and its private helpers. Module discovery skips files starting with an underscore, so these helpers do not appear in the module list.

| File | Responsibility |
| --- | --- |
| `modules/media.py` | Start and stop the worker, apply snapshots and update the page. |
| `modules/_media_backend.py` | Read sessions, dispatch commands and retry missing artwork. |
| `modules/_media_powershell.py` | Hold the embedded PowerShell helper. |
| `modules/_media_artwork.py` | Draw cover art and the fallback tile. |
| `modules/_media_widgets.py` | Implement the timeline, buttons, spectrum and scrolling labels. |

## Distribution

`build.py` runs PyInstaller with `EdgeIsland.spec` and copies themes and module sources alongside the executable. `packaging/build_setup.py` builds the installer. The installed app uses `core/updates.py` to verify the release manifest and installer before applying an update. The manifest signature and the Windows publisher certificate serve separate purposes. See [the release guide](../edge_island/RELEASING.md).
