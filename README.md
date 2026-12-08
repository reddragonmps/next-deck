# Next Deck

<p align="center">
  <img src="assets/logo.png" alt="Next Deck logo" width="128">
</p>

## What is Next Deck

A [decky-loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin
for [ArmadaOS](https://armadaos.dev/) that keeps local folders in sync with
a Nextcloud server using `nextcloudcmd`.

- Four sync triggers: manual ("Sync Now"), on boot, on a periodic interval,
  and on local file changes (debounced watcher).
- Syncs run only when the network is up and no game is running — during
  gameplay syncs are paused and run as a catch-up when the game exits.
  Every sync that happens raises a notification.
- Directory symlinks inside a pair are interpreted when **Follow symlinks**
  is enabled (off by default): each link's real target gets its own sync
  run against the matching cloud subfolder.
- Runs unprivileged as the logged-in user; the only external program it ever
  starts is `nextcloudcmd` itself.

## How to install

Install through the Decky UI — no terminal needed:

1. Download `next-deck-v<version>.zip` from the
   [releases page](https://github.com/reddragonmps/next-deck/releases) and
   get it onto the device (e.g. download it in Desktop Mode). Do not unzip
   it — Decky wants the archive.
2. Open the Quick Access Menu (`···`) → **Decky** → **Settings** (gear) →
   **General**, and enable **Developer mode**.
3. Open the new **Developer** section → **Install plugin from ZIP file** and
   pick the downloaded zip.
4. Decky unpacks it and restarts the loader; **Next Deck** now appears in
   the Quick Access Menu plugin list.

Menu names can differ slightly between Decky versions.

Requirement: [Nextcloud Desktop Client](https://flathub.org/en/apps/com.nextcloud.desktopclient.nextcloud) `nextcloudcmd` — the Nextcloud desktop client's command-line
tool. On ArmadaOS the plugin uses the
`com.nextcloud.desktopclient.nextcloud`.

## Security risks

- **Your password is stored on the device.** The Nextcloud password lives in
  the plugin's config file inside the loader's settings directory
  (`~/homebrew/settings/next-deck/config.json`) with owner-only permissions
  (mode 0600). Anyone with access to your user account can read it — use an
  **app password** (see How to use) so a leak stays revocable and scoped.
- **Synced data leaves the device.** Paired folders are uploaded to your
  Nextcloud server; you trust your server and its operator with the file
  contents. Use an HTTPS server URL — the plugin verifies the server's
  certificate against the device's CA store and refuses the connection when
  no store can be found.
- **Credentials never touch the command line.** The password is passed to
  `nextcloudcmd` through environment variables (never argv, so it never
  appears in the process list) and never crosses the UI/backend boundary;
  the UI only ever sees whether a password is set.
- The plugin runs unprivileged, as the logged-in user, and spawns no other
  external programs.

## Credits

- [Armada team](https://github.com/armada-os) — ArmadaOS and its bundled
  Armada Control plugin; Next Deck's interface follows Armada Control's tab
  navigation and visual theme.
- [inotify-simple](https://github.com/chrisjbillington/inotify_simple) by
  Chris Billington (BSD-2-Clause) — its event model and flag naming informed
  the design of the file-change watcher.
- [decky-loader](https://github.com/SteamDeckHomebrew/decky-loader) — the
  plugin loader Next Deck runs on.

## How to use

The UI language follows the system locale (English, Spanish). Navigate with
the D-pad and the face/controller buttons; the tab carousel switches with
LB/RB.

### First run — Server tab

1. **User** — your Nextcloud username.
2. **Password** — **use an app password, not your account password.**
   Create one in Nextcloud under **Security**: app passwords can be revoked
   without changing your main password, and they limit what a leak exposes.
   The field is never pre-filled; leaving it empty keeps the saved password.
3. **Server URL** — e.g. `https://cloud.example.com`.
4. **Save**.

### Folders tab — pair local and cloud folders

1. Type a name (e.g. `Docs`) and press **+**.
2. In the new card, pick the **local folder** (native file picker) and the
   **cloud folder** (WebDAV browse dialog: navigate, go up one level, then
   "Select this folder").
3. The trash icon removes a pair after confirmation — local files are never
   deleted.

### Settings tab

**Sync every** interval, plus toggles for **Sync on boot**, **Sync on
directory change**, **Follow symlinks** (off by default) and **Pause sync
during gameplay** (on by default). Press **Save**.

### Sync tab

**Sync Now** runs every pair, **Show Logs** opens the live log dialog, and
the tab shows the last-sync timestamp plus per-pair progress while syncing.
Every sync raises a toast notification; a failed sync leaves a persistent
error note until the next run.

## AI disclaimer

This repository was developed with the assistance of AI coding agents: code,
tests, documentation and commit messages are AI-drafted under human
direction, review and responsibility. AI-generated content can contain
mistakes — verify behavior on your device before relying on it.

## License

GPL-2.0-or-later — see `LICENSE`. Portions derived from
[decky-plugin-template](https://github.com/SteamDeckHomebrew/decky-plugin-template)
(BSD-3-Clause; its license text is retained at the bottom of `LICENSE`).
