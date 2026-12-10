# Frontend — entry, content, tabs, RPC

## Entry — `src/index.tsx`

`definePlugin` returns `{name, content: <Content />, icon, alwaysRender,
onDismount}`. The loader calls it once at import time — outside any React
render — so the callback stays hook-free; all state lives in `Content`,
which the loader mounts/unmounts itself. The loader renders a plugin's
content only while it is the active plugin (`alwaysRender` keeps the
active plugin's content mounted while the QAM popup is hidden, not across
plugin switches), so the background listeners — game-session tracking
(`lib/gameSessions.ts`), the sync toast (`lib/notifications.ts`) and the
conflict toast (`lib/conflicts.ts`) — are
started in the `definePlugin` callback and stopped in `onDismount`, not in
`Content`.

## Content — `src/Content.tsx`

Owns the plugin's state machine:

- **Load**: `getState()` on mount → `{config, status, home_dir}`; a load
  error renders a retry panel. No polling — after the initial fetch the UI
  is event-driven.
- **Status listener**: `addEventListener("nextdeck/status")` merges status
  snapshots into state. Registered once, removed on unmount.
- **Drafts**: the Config tab's field drafts initialise once from the loaded
  config and live in `Content`, surviving tab switches.
- **Panels**: `TabNavigation` with Sync / Folders / Server / Config; each
  tab panel renders its component or the loading state until state arrives.
  `onChanged` callbacks re-run `load()`.

## Tabs — `src/tabs/`

### Sync.tsx

Sync Now (primary, disabled while syncing) and Show Logs (opens
LogsModal) as full-width action rows (dependency `ButtonRow`); an
`armada-section-divider` line separates the actions from the status
notes —
the last-sync readout as a supporting-text row (`formatLastSync`, "never"
fallback),
syncing progress line (current pair + queued count), a persistent error
note while
`status.state === "error"` (the failure toast alone is transient), the
watcher-unavailable warning (amber, `theme.warning` inline) when
`status.watcher === "unavailable"`, the game-paused note (same amber
style) while `status.gaming`, and — while `status.conflicts` is non-empty
— a further divider, the amber conflict count and a **Resolve conflicts**
action row opening the ConflictModal.

### Folders.tsx

The sync-pair editor. An empty list shows a hint (`folders.emptyList`)
above the add row. Each pair renders as three plain QAM rows
(`ControlRow` + inline flex — the row wrapper draws no separators); an
`armada-section-divider` line separates the pairs from each other and
precedes the add row when pairs exist:

- **Title row**: pair name + remove button (ArmadaConfirmModal first — local
  files are not deleted).
- **Local row**: the local path + pick-folder button. Displayed via
  `displayLocal()`: paths under the user's home render as `~/...` (both
  `/home/<user>` and `/var/home/<user>` spellings are treated as aliases —
  symlinked systems resolve to either); the native file picker
  (`openFilePicker`, folder-only) starts at the pair's path or `home_dir`.
- **Cloud row**: the remote path + browse-cloud button. The path is set via
  the FolderPickerModal only — there is no free-text field.
- **Add row**: new-pair name TextField + plus button (placeholder
  pattern). The new row appears empty and is filled in via the two
  pickers. D-pad left/right switches focus between the name box and the +
  button: the row is wrapped in a `SteamNavigation` scope whose
  `onMoveLeft`/`onMoveRight` claim the press and swap focus. Steam's nav
  swallows the arrows before they reach the DOM, so a DOM keydown listener
  alone never fires.

RPC: `addPair`, `updatePair(idx, patch)`, `removePair(idx)`; errors toast
(the folder picker's "User canceled" rejection is swallowed).

### Config.tsx

Both settings tabs live here — they share the drafts type,
`draftsFromConfig` and one save handler (one config object is saved
atomically from either tab), and both end in the same primary Save
button.

**Server tab**: user, password and server URL as label-less textbox
rows — the placeholder-in-box form (same pattern as the Folders add
row: `ControlRow` + `Field` + bare `TextField` with `placeholder` and
a matching `aria-label`, no caption above the box; the dependency's
`TextEdit` always draws its label, so these rows compose the primitives
directly). No group heading — the tab name already says Server. The
password is never pre-filled (the backend only returns `password_set`)
and an empty field on save keeps the saved one — there is no on-screen
hint for that.

**Config tab**: no group heading — the tab name already says Settings
(same cohesion rule as the Server tab). One "Sync every" inline Field row
combining the numeric interval box (compact fixed width) with the unit
dropdown (s/m/h codes, language-neutral), then sync-on-boot /
watch-changes / follow-symlinks / pause-sync-on-game `ToggleRow`s with
standard separators. Drafts come from `draftsFromConfig`; save
validates the interval client-side (whole number ≥ 0 — 0 disables
periodic sync; the ≥ 30 s minimum is enforced by the backend, whose error
message toasts) then calls `saveConfig`, toasts `config.saved`.

## RPC wrappers — `src/backend.ts`

One `callable` per backend RPC, typed against `src/types.ts`
(`StatePayload`, `ConfigPayload`, `Pair`, `Status`, `LogsPayload`,
`BrowsePayload`, `ConflictListPayload`, `ResolveDecision`,
`ResolvePayload`). The password type exists only on the write side
(`ConfigPayload.password`); reads see `password_set`.

## Conflict UI — `src/lib/conflicts.ts`, `src/components/ConflictModal.tsx`

`startConflictNotifications()` listens for `nextdeck/conflicts` at plugin
scope and toasts the pending count — same lifecycle rule as the sync
toast. The persistent state is `status.conflicts` (every status snapshot
carries it), so the Sync tab's note and button need no listener of their
own.

ConflictModal lists every pending conflict (`getConflicts`) — one line
`pair[/rel]: path` — with two buttons per file: **Keep local** and
**Keep cloud** (`resolveConflicts` with one decision). Each pair sits in
a nested `SteamNavigation` scope whose `onMoveLeft`/`onMoveRight` swap
focus between the two buttons — D-pad left/right navigates Keep local ↔
Keep cloud while up/down keeps moving between conflicts (the Folders
add-row pattern: Steam's nav swallows the arrows before the DOM sees
them). A resolved file leaves the list optimistically; backend `failed`
entries and RPC errors surface as an error line. The dialog re-pulls on
every `nextdeck/conflicts` event, so a conflict detected while it is
open appears without reopening. Empty list → `(no conflicts)`.

## Game session tracking — `src/lib/gameSessions.ts`

`startGameTracking()` registers Steam's app-lifetime notifications
(`window.SteamClient.GameSessions.RegisterForAppLifetimeNotifications` —
the typed `SteamClient` global is declared by `@decky/ui`; the package
root does not re-export the notification types, so the module declares
its own minimal shapes) and keeps one running-net counter, incremented on
every `bRunning` event and clamped at zero. The net, not per-session
keys: non-Steam shortcuts all report `unAppID` 0 and their instance ids
cannot be trusted to pair an exit event with the launch that created it —
keying by `unAppID:nInstanceID` would miscount when the same non-Steam
game was opened twice (exit events landing on keys no launch created).
The net is immune to those mismatches and collisions, which is all the
boolean gate needs. On every running/not-running change it pushes
the boolean via `setGameRunning`, recording the value as pushed only
once the RPC succeeds — a failed push (the backend can still be coming
up at import time) is retried on the next lifetime event instead of
being lost until the state flips again. The plugin entry starts it at import
time (plugin scope, not `Content`) and `onDismount` unregisters it; a
missing `SteamClient` global makes it a no-op — the feature is simply
inactive, there is no fallback signal. The push is the whole game gate:
the game-exit push resumes deferred scopes at once.

## i18n — `src/i18n.ts`, `src/locales/en.ts`, `src/locales/es.ts`

`t(key, variables)` with `{placeholder}` interpolation. Module-level, not
React state: modals render outside the tree that drives re-renders, and
`t()` must work there too.

Locales: English (`en`) and Spanish (`es`). `TranslationKey` is derived
from the `en` object and every locale must satisfy
`Record<TranslationKey, string>`, so a missing or extra translation is a
compile error. The active locale is resolved once at module load from the
webview language (`document.documentElement.lang`, then
`navigator.language`): the first available locale whose code prefixes the
system language wins, English otherwise. When a third language lands, add
its module to `localeStrings` — resolution picks it up automatically.

## Shared UI primitives — the dependency's widgets, used as-is

Every row/button/toggle primitive comes from the armada-control dependency
(`src/armada-control/components/widgets.tsx`, byte-identical — see the
dependency note in docs/README.md); next-deck keeps no widget layer of
its own:

- `ControlRow` — PanelSectionRow wrapper (one settings row).
- `SupportingText` — muted note row.
- `ButtonRow` — primary (wide centered DialogButtonPrimary) or secondary
  (ButtonItem) action row.
- `CompactButton` — min-width-free DialogButton. The Folders tab's square
  icon buttons use it directly with inline styles (the runtime CSS
  stretches DialogButton and only inline reliably wins).
- `ToggleRow` — Field-wrapped toggle (ControlRow + ToggleField). The
  Config tab uses it as-is, with standard row separators.