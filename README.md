# RD Web

RD Web lets you use an Ubuntu or macOS desktop from a web browser on another device. The remote computer runs a small HTTPS server, and you open its address in Chrome, Edge, Safari or Firefox. You don't need to install a viewer app.

**Who this is for:** people who want to reach their own Ubuntu or Mac desktop over a local or private network (for example a home LAN or a VPN such as Tailscale), and developers who want to build or change RD Web.

**After reading this you can:**

- tell whether RD Web fits your computer and network,
- build the Ubuntu package or the macOS app from source,
- enroll a computer and connect to it from a browser,
- find your way around the source tree.

> **Status:** early preview. The Ubuntu package is version 0.87.0 (`packaging/ubuntu/control`) and the macOS app is version 0.1 (`packaging/macos/Info.plist`). Expect rough edges.

## What it does

| Feature | What it means |
|---|---|
| Browser viewer | Screen, keyboard and mouse in a browser tab. Video is sent with **WebRTC** (the browser's built-in real-time video channel) as H.264, with a JPEG fallback over a WebSocket when WebRTC isn't available. |
| Protected mode | While you're connected, the computer's own monitor is covered by a **curtain** (a full-screen cover) and its physical keyboard and mouse are blocked, so people in the room can't see or use your session. On Ubuntu, pressing **F12** on the computer's own keyboard releases it in an emergency. |
| Normal mode | The remote screen stays visible and usable on site while you work. |
| Clipboard and files | Copy text, formatted text, images and files between your device and the remote computer, and drag files in. |
| Sound and microphone | Hear the remote computer's sound and send your microphone to it. |
| Display control | Pick a monitor, change the remote resolution, and tune frame rate and bitrate. |
| Sign-in | You sign in with the remote account's own password. The connection is HTTPS with a certificate from a small **local CA** (a certificate authority that RD Web creates on that computer only). |
| Administrator policy | An administrator can limit transfers, require protected mode, set idle and maximum connection times, restrict client networks, and require device certificates. |

## Requirements

| Host | Supported | Why |
|---|---|---|
| Ubuntu | Ubuntu 24.04, amd64, GNOME Shell 46, X11 or Wayland session | The package depends on `gnome-shell (>= 46), (<< 47)` and `python3 (>= 3.12), (<< 3.13)` (`packaging/ubuntu/control`). |
| macOS | macOS 14 or later, Apple Silicon | `LSMinimumSystemVersion` is 14.0 (`packaging/macos/Info.plist`), and `packaging/macos/python.sh` stops on anything that isn't `arm64`. |
| Browser | A current Chrome, Edge, Safari or Firefox | WebRTC with H.264 is used for video. |

RD Web listens on HTTPS port **24804** by default (`packaging/ubuntu/rd-web`, `--port` option). Use it only on networks you trust: anyone who can reach that address can try to sign in.

## How it fits together

```mermaid
flowchart LR
    B["Browser<br/>client/web"] -- "HTTPS + WebSocket" --> S["Web server<br/>bridge.py (aiohttp)"]
    B -. "WebRTC video (H.264)" .-> U
    B -. "WebRTC video (H.264)" .-> M
    S --> U["Ubuntu session<br/>server/ubuntu<br/>GNOME, PipeWire, GStreamer"]
    S --> M["macOS app<br/>server/macos<br/>ScreenCaptureKit, VideoToolbox"]
```

- **Browser (`client/web`)**: one page (`index.html`, `app.js` and friends). The same files are served by both hosts.
- **Web server (`server/ubuntu/web/bridge.py`)**: handles sign-in, the WebSocket session, file transfers and the administrator policy. The macOS app runs the same server through `server/macos/web/mac_bridge.py`.
- **Ubuntu side (`server/ubuntu`)**: talks to GNOME (Mutter, the screen-sharing portal, X11) to capture the screen and inject input, and encodes video with GStreamer (`vaapih264enc` on supported GPUs, otherwise `x264enc`). The GNOME extension in `server/ubuntu/gnome` draws the curtain in protected mode.
- **macOS side (`server/macos`)**: a SwiftUI menu-bar app that captures with ScreenCaptureKit, encodes with VideoToolbox and sends WebRTC through [libdatachannel](https://github.com/paullouisageneau/libdatachannel).

### Error messages

The server never sends display text. It sends short codes such as `error:busy` or `transfer-failed`, and the browser turns them into sentences using the `MESSAGES` table in `client/web/app.js`. To add a language, translate that table; the servers don't change.

## Build

### Ubuntu package (`.deb`)

Run on Ubuntu 24.04 with `dpkg-deb`, `curl`, `unzip` and [uv](https://github.com/astral-sh/uv) installed:

```sh
packaging/ubuntu/build.sh
```

The result is `dist/rd-web_<version>_amd64.deb` plus `dist/SHA256SUMS`. During the build, the script:

1. copies the web, server and tray files into the package,
2. downloads the GNOME extension `allowlockedremotedesktop@kamens.us` from extensions.gnome.org and checks its SHA-256 (or uses `server/ubuntu/.vm/locked.zip` if present),
3. installs the Python dependencies pinned in `packaging/ubuntu/requirements.lock`.

### macOS app

Run on an Apple Silicon Mac with Xcode command-line tools, CMake and Homebrew's `openssl@3`:

```sh
packaging/macos/signing.sh   # once: creates a local signing certificate in your login keychain
packaging/macos/build.sh     # builds dist/RD Web.app
```

`build.sh` downloads a standalone Python 3.13, builds libdatachannel v0.25.0, compiles the Swift sources and signs the app. Signing with the same local certificate every time keeps the Screen Recording and Accessibility permissions across rebuilds.

## Use

### Ubuntu

1. Install the package: `sudo apt install ./dist/rd-web_<version>_amd64.deb`.
2. Sign in as the desktop user you want to share. **RD Web Setup** opens on its own until a user is enrolled, or you can open it from the app menu. Pick the addresses to listen on, and choose whether to use protected mode and lock-screen sharing.
3. Sign out and back in so GNOME loads the extensions.
4. On another device, open the `https://<address>:24804/` address that setup shows, trust the local CA if asked, and sign in with that Ubuntu account's password.

The `rd-web` command does the same from a terminal. For example, `sudo rd-web enable --user alice --address 192.168.1.20 --protection`. Run `rd-web --help` to see all commands.

#### Connecting after a restart

RD Web shares a desktop that is already logged in. It can't show the Ubuntu login screen, so after a restart you normally have to log in at the computer once before you can connect.

To skip that step, turn on **automatic login**: Ubuntu logs your account in at boot, and RD Web locks the screen before it accepts connections. You then unlock the screen remotely with your Ubuntu password.

```mermaid
flowchart LR
    A["Computer starts"] --> B{"Automatic login?"}
    B -- "Off (default)" --> C["Someone logs in<br/>at the computer"] --> F["RD Web accepts<br/>connections"]
    B -- "On" --> D["Ubuntu logs in"] --> E["RD Web locks<br/>the screen"] --> F
```

| Where | How |
|---|---|
| RD Web Setup (first time) | Tick **Allow lock screen sharing**, then **Connect after a restart without logging in here** |
| RD Web Settings (tray icon) | Turn on **Connect after a restart without logging in here**, then **Apply** |
| Terminal | `sudo rd-web configure --auto-login on` (or `off`) |

Before you turn it on:

- **The desktop is open for a few seconds after each boot.** Someone at the computer can see and use it until the lock appears. In one test on Ubuntu 24.04 with X11, this took about 9 seconds (time from the `rd-web-lock.service` start to its `lock confirmed` message in `journalctl --user -u rd-web-lock.service`). Leave it off if people you don't trust can reach the computer.
- **Lock screen sharing must be on.** Without it, you couldn't see the lock screen remotely to unlock it.
- **Apps may ask for your keyring password.** The keyring is where Ubuntu stores saved passwords. It normally opens with the password you type at login, and automatic login skips that.
- **Only one account can log in automatically.** RD Web stops with an error if another account is already set.

The setting is stored in `/etc/gdm3/custom.conf`, the configuration file of GDM (Ubuntu's login screen). Disabling or removing RD Web takes out only the lines RD Web added. Automatic login that you set up yourself stays on.

### macOS

1. Open `RD Web.app`. It lives in the menu bar.
2. Follow its setup steps: grant **Screen Recording** and **Accessibility** in System Settings > Privacy & Security, then choose an access address.
3. Connect from a browser to the address it shows and sign in with your Mac account's password.

## Source layout

| Path | Contents |
|---|---|
| `client/web/` | The browser viewer |
| `server/ubuntu/` | Ubuntu screen capture, input, video and session code |
| `server/ubuntu/web/` | The shared web server (sign-in, sessions, transfers, policy) |
| `server/ubuntu/gnome/` | The curtain GNOME extension and the on-site input gate |
| `server/macos/Sources/` | The macOS menu-bar app (Swift, plus a small C++ WebRTC wrapper) |
| `server/macos/web/` | The macOS adapter for the shared web server |
| `packaging/ubuntu/` | `.deb` build, systemd units, setup dialog, tray app and the `rd-web` command |
| `packaging/macos/` | App bundle build, signing and bundled Python |

## Known limitations

- Only one connection at a time. A second browser is told that another connection is in use.
- Ubuntu support is tied to GNOME 46 on Ubuntu 24.04; other distributions or GNOME versions are not supported.
- The macOS app shows one monitor at a time and is built for Apple Silicon only.
- There are no automated tests in this repository yet.
- There is no installer for distribution yet (no DMG for macOS, no APT repository for Ubuntu).

## License

RD Web is released under the [MIT License](LICENSE).

Third-party components keep their own licenses:

| Component | Where | License |
|---|---|---|
| `allowlockedremotedesktop@kamens.us` GNOME extension | Downloaded into the Ubuntu package at build time | Its own license, shipped as `/usr/share/doc/rd-web/copyright` |
| libdatachannel and its dependencies | Linked into the macOS app | MPL 2.0 and others |
| OpenSSL, Python and Python packages | Bundled in the macOS app | Their own licenses |

The macOS app collects every bundled license into `licenses.txt` (`packaging/macos/licenses.sh`), viewable from its **View Licenses** button.
