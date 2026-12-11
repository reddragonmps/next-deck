# armada-control — the vendored UI library

`src/armada-control/` is not part of this plugin's source. It is a
byte-identical copy of the shared UI library from the sibling
armada-decky repository (`armada-control/src`), vendored so the plugin can
reuse its look and feel.

## What it provides

- **Tab carousel and navigation** (`TabNavigation`, `SteamNavigation`) —
  the Sync/Folders/Config tab strip with controller navigation.
- **Modal framework** (`ArmadaModalRoot`, `modalFocusView`) — the
  controller-friendly dialog base the conflict, folder-picker and log
  dialogs are built on.
- **Styles and theme** (`ArmadaStyles`, `theme.ts`, `visualStyles.ts`,
  `buttonStyles.ts`) — the ArmadaOS-dark look: colors, fonts, spacing.
- **Widgets** (`widgets.tsx`, `LoadingState`, `ControllerButtonHint`) —
  small shared pieces: button rows, supporting text, loading states,
  controller button hints.

## The rules

1. **Never edit anything under `src/armada-control/` here.** The copy is
   refreshed wholesale; local edits would be silently overwritten — or
   worse, diverge unnoticed. Change the original in the armada-decky repo
   and refresh the copy.
2. **Refreshing** runs `pnpm run sync-armada`: it deletes
   `src/armada-control/`, re-copies the files listed in
   `dev/armada-files.txt` from the sibling `../armada-decky` checkout. The
   sibling must exist next to this repo; if it doesn't, the sync fails and
   the build uses whatever is already in `src/armada-control/` (which is
   gitignored — a fresh clone has nothing until the first successful sync).
   Note that `pnpm run build` and `pnpm run test` both run the sync first.
3. **License:** armada-control is GPL-2.0-or-later, like this plugin.
   Vendoring its components makes this plugin a derivative work — the
   license covers both halves.

## What this plugin adds on top

Next Deck's own dialogs (`src/components/`) and icons (`src/icons.tsx`) are
built from the library's modal framework and style tokens, but they are
plugin code — edit those freely.