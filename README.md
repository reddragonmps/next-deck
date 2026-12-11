# Next Deck

<p align="center">
  <img src="assets/logo.png" alt="Next Deck logo" width="128">
</p>

Keep the folders on your handheld in sync with your Nextcloud server —
quietly, in the background, and without ever interrupting a game.

Next Deck is a [decky-loader](https://github.com/SteamDeckHomebrew/decky-loader)
plugin for [ArmadaOS](https://armadaos.dev/). The syncing itself is done by
the official Nextcloud client (`nextcloudcmd`); Next Deck is everything
around it: deciding *when* to sync, *what* really needs syncing, and when
to stay silent.

## What you get

- **Sync whenever it makes sense.** On demand ("Sync Now"), at boot, after
  the device wakes from sleep, on a timer, or instantly when files change.
- **Games come first.** Syncs pause while a game is running and catch up
  the moment you exit.
- **Quiet by default.** Only syncs that changed something raise a
  notification; a run that finds nothing to do says nothing.
- **Conflicts, handled.** Edit the same file on two devices and both
  versions are kept — a dialog lets you choose which one wins.
- **Symlinks too.** With one toggle, folders that are symlinks get synced
  as well (off by default).
- **Small footprint.** Runs unprivileged as your user; the only external
  program it ever starts is `nextcloudcmd` itself.

## Requirements

- ArmadaOS with Decky Loader installed.
- The Nextcloud command-line tool `nextcloudcmd`, which ships with the
  [Nextcloud Desktop Client](https://flathub.org/en/apps/com.nextcloud.desktopclient.nextcloud).
  On ArmadaOS the plugin reaches it through the
  `com.nextcloud.desktopclient.nextcloud` flatpak — install that if you
  haven't.
- A Nextcloud account and server URL.

## Install

Through the Decky UI — no terminal needed:

1. Download `next-deck-v<version>.zip` from the
   [releases page](https://github.com/reddragonmps/next-deck/releases) and
   get it onto the device (e.g. in Desktop Mode). **Do not unzip it** —
   Decky wants the archive.
2. Open the Quick Access Menu (`···`) → **Decky** → **Settings** (gear) →
   **General**, and enable **Developer mode**.
3. Open the new **Developer** section → **Install plugin from ZIP file**
   and pick the downloaded zip.
4. Decky unpacks it and restarts the loader; **Next Deck** now appears in
   the Quick Access Menu plugin list.

Menu names can differ slightly between Decky versions.

## First run

The UI language follows your system locale (English, Spanish). Navigate
with the D-pad and the face/controller buttons; the tab carousel switches
with LB/RB.

### 1. Server tab — connect

1. **User** — your Nextcloud username.
2. **Password** — **use an app password, not your account password.**
   Create one in Nextcloud under **Security**: app passwords can be
   revoked without changing your main password, and a leak exposes only
   that one app. The field is never pre-filled; leaving it empty keeps the
   saved password.
3. **Server URL** — e.g. `https://cloud.example.com`.
4. **Save**.

### 2. Folders tab — pair folders

A "pair" is one local folder matched with one cloud folder.

1. Type a name (e.g. `Docs`) and press **+**.
2. In the new card, pick the **local folder** (native file picker) and the
   **cloud folder** (browse your server right in the dialog, then "Select
   this folder").
3. The trash icon removes a pair after confirmation — your local files are
   never deleted.

### 3. Config tab — how often

**Sync every** sets the periodic interval (0 disables it; minimum 30
seconds), plus toggles for **Sync on boot**, **Sync on device wake**,
**Sync on directory change**, **Follow symlinks** (off by default) and
**Pause sync during gameplay** (on by default). Press **Save**.

### 4. Sync tab — watch it work

**Sync Now** syncs every pair, **Show Logs** opens the live log, and the
tab shows the last-sync timestamp and per-pair progress while syncing.
When a file changed on the server *and* on this device at the same time,
both versions are kept: the tab shows the conflict count, and **Resolve
conflicts** lets you keep the local or the cloud version of each file.

## Security

- **Your password is stored on the device.** The Nextcloud password lives
  in the plugin's config file inside the loader's settings directory
  (`~/homebrew/settings/next-deck/config.json`) with owner-only permissions
  (mode 0600). Anyone with access to your user account can read it — use
  an **app password** (see above) so a leak stays revocable and scoped.
- **Synced data leaves the device.** Paired folders are uploaded to your
  Nextcloud server; you trust your server and its operator with the file
  contents. Use an HTTPS server URL — the plugin verifies the server's
  certificate against the device's CA store and refuses the connection
  when no store can be found.
- **Credentials never touch the command line.** The password is passed to
  `nextcloudcmd` through environment variables (never argv, so it never
  appears in the process list) and never crosses the UI/backend boundary;
  the UI only ever sees whether a password is set.
- The plugin runs unprivileged, as the logged-in user, and spawns no other
  external programs.

## AI disclaimer

This project was developed with the assistance of AI. Its code was written
by AI agents — including Nous Research's Hermes Agent — working under human
direction: a human decided what to build, reviewed the results, and tested
them on real devices, but the code itself was not written by hand. Please
treat it accordingly: read it before trusting it with anything critical,
and open an issue if something looks off.

## Credits

- [Armada team](https://github.com/armada-os) — ArmadaOS and its bundled
  Armada Control plugin; Next Deck's interface follows Armada Control's tab
  navigation and visual theme.
- [inotify-simple](https://github.com/chrisjbillington/inotify_simple) by
  Chris Billington (BSD-2-Clause) — its event model and flag naming
  informed the design of the file-change watcher.
- [decky-loader](https://github.com/SteamDeckHomebrew/decky-loader) — the
  plugin loader Next Deck runs on.

## License

GPL-2.0-or-later — see `LICENSE`. Portions derived from
[decky-plugin-template](https://github.com/SteamDeckHomebrew/decky-plugin-template)
(BSD-3-Clause; its license text is retained at the bottom of `LICENSE`).