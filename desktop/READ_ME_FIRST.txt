# GlassBridge V6 — Spatial Liquid Glass Continuity (Windows 11 + macOS + Android)

A completely rebuilt, zero-Tkinter, HiDPI WebView2 continuity suite connecting Android phones (Realme GT 7, Samsung Galaxy S24 Ultra) to Windows 11 and macOS.

## What's New in V6
- **100% HiDPI WebView2 Multi-Window Architecture (ZERO Tkinter):** Main Spatial Command Center, iPhone-style **Dynamic Island** floating alert pill (hover-to-pause, drag-anywhere, inline Quick Reply, Copy OTP, Dismiss), and macOS-style **Magnifying Edge Dock**—all rendered at crisp native display scaling.
- **Instant Background Clipboard (1-Click ADB Unlock):** Click **Unlock Phone Auto-Copy** in the Clipboard tab once (grants `READ_LOGS` + `READ_CLIPBOARD` via ADB) so phone copies beam straight to your laptop without reopening GlassBridge.
- **Zero-Lag Persistent Audio & Brightness Engine:** Keeps a single hidden CoreAudio/WMI/Gamma worker alive so Laptop Audio, Display Brightness (even on hybrid NVIDIA RTX panels), and Phone Volume sliders respond immediately with zero lag.
- **Rock-Solid System Tray & Clean Quit:** Closing (`✕`) minimizes to the Windows System Tray; clicking **Quit** (or Tray → **Exit Completely**) shuts down all windows, dock, island, UDP input, and server processes cleanly.
- **scrcpy v5.2 Integration:** Updated `INSTALL_ADB_SCRCPY.ps1` with official verified `scrcpy v5.2` SHA-256 hashes.

## Quick Launch
1. Extract `GlassBridge_V6_Complete_Project.zip` to a fresh folder (e.g., `D:\AAA\Tools\GlassBridge_V6`).
2. Right-click `desktop\SETUP_FIREWALL.bat` once → **Run as administrator**.
3. Double-click `desktop\GlassBridge.vbs` (runs silently with no CMD window).
4. For standalone `GlassBridge.exe`, macOS `.app`, and Android `.apk`: upload the extracted root folder to GitHub and run **Actions → Build GlassBridge V6**.
