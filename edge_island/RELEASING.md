# Releasing Edge Island for Windows

Use a clean checkout of main, 64-bit Python 3.12 and Inno Setup 6.7 on Windows. Set a new stable three-part version in `edge_island/__init__.py` and update the website version and release notes. Run the following commands from the repository root with ISCC.exe on PATH, or pass its full path with `--iscc`.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r edge_island/requirements.txt -r edge_island/requirements-build.txt pytest
.\.venv\Scripts\python.exe -m pytest edge_island/tests -q
.\.venv\Scripts\python.exe edge_island/packaging/build_setup.py
.\.venv\Scripts\python.exe edge_island/packaging/sign_release.py edge_island/dist/installer/EdgeIslandSetup.exe
```

The builder stages a standalone copy under `edge_island/build/windows`. The installer goes into `edge_island/dist/installer`. Keep both directories out of Git. If using Windows Authenticode, sign the app before compiling setup and sign the completed installer **before** creating the update manifest.

## Publisher key

The public verification key ships in `core/release_key.py`. The corresponding private key is protected by Windows DPAPI in `%LOCALAPPDATA%\EdgeIslandPublisher\ed25519.dpapi` on the original publisher account. Preserve that Windows profile and its recovery material. Copying the file alone to another profile will not restore signing access. Never commit it, bundle it or upload it to GitHub.

The one-time `--init` option is only for a new distribution without a public key. Existing clients will reject a replacement key. Manifest signing is separate from Windows code signing.

## Publish a stable release

1. Test the new build and push the release source to main. Create a GitHub release draft with a tag like `v1.0.1` pointing to the tested commit.
2. Attach exactly `EdgeIslandSetup.exe`, `EdgeIsland-update.json` and `SHA256SUMS.txt` from the installer directory. Check the uploaded asset sizes and digests.
3. Run **Verify Edge Island installer** in GitHub Actions with the installer asset ID and SHA-256 from the local build. The Windows runner verifies the asset, sign-in registration, upgrade restart, startup opt-out and uninstall. When a draft is inaccessible to the runner, use a pre-release before promoting the tested build.
4. Publish the verified release as latest. Verify the download and signed metadata via `releases/latest/download/`. Never change the bytes of an existing release. Use a new version for fixes.

The website is static and served by GitHub Pages from `main /docs`. Its download button always follows the latest stable release. Source pushes alone do not install updates.
