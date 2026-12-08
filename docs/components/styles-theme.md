# Styles & theme

## Theme — `src/armada-control/theme.ts` (dependency)

The design tokens come from the armada-control dependency (byte-identical —
see the dependency note in docs/README.md): CSS variables with fallbacks
into Steam's `gpColor-*`/`gpBackground-*` tokens, namespaced `armada-*`.
Every token is `var(--armada-theme-<name>, var(--<gp-token>, <fallback>))` —
overridable via the `--armada-theme-*` variables, design follows Steam
otherwise. Tokens: accent/warning/success/error colours, surface, subtle
highlight (`rgba(255,255,255,.055)` — the Field-hover look), separator,
text, supporting/muted/disabled text + surfaces, spacing scale
(small/medium/large), text sizes, motion duration, tab hint size, loading
indicator sizes, dialog max height. next-deck composes its own geometry
from these tokens — inline styles at the call sites — rather than keeping
a copy or a stylesheet of its own.

## Style injection — dependency only

One stylesheet is injected: the dependency's `styles`
(`src/armada-control/styles.ts`) via `<ArmadaStyles />` — the shared
shell: disabled-button look (buttonStyles.ts), the tab carousel
(TabNavigation.styles.ts), section separators and Field description
colours, loading state, tab panels, dialogs (`armada-control-dialog*`),
and armada's own plugin classes. `Content` renders it once;
`ArmadaModalRoot` renders it again inside every modal, since modals
render outside the tree that carries the page styles.

next-deck has no stylesheet of its own — no `nextdeck-*` classes, no
plugin CSS variables. Everything the plugin adds beyond the dependency's
classes is an inline style composed from the dependency's `theme` tokens,
because the runtime CSS stretches Steam's controls and only inline styles
reliably win.

Classes reused from the dependency: `armada-icon` (the plugin's SVG
icons) and `armada-note-error` (failure notes — red = a failure
happened). Amber warning notes (degraded-but-working: watcher
unavailable, sync paused in game) have no dependency class: they are a
`<span>` inside the note row, colored with `theme.warning` inline.

## Rows — no boxes

next-deck has no card/box concept — armada's design language is QAM
sections, rows and fields, and that is what the tabs render. Each
Folders pair is three plain rows (`ControlRow` + an inline flex div):
the title row (pair name + remove button), the local-path row
(pick-folder button) and the cloud-path row (browse-cloud button). The
row wrapper draws no separators of its own — group boundaries are the
dependency's `armada-section-divider` line: between Folders pairs (and
before the add row when pairs exist), and between the Sync tab's
actions and its status notes. Where the row above a divider is
Field-based (it would draw a
thin separator), that row's `bottomSeparator` is set to `none` —
armada's own pattern — so thin and thick lines never double up. The
square icon buttons are the dependency CompactButton with inline
styles, flush right, so the buttons share one right-hand column and
focus walks a clean vertical axis. The Config tab keeps the
dependency's `Subsection` heading (armada-subheader) over standard
rows: the inline interval Field and `ToggleRow`s, all with standard
separators; the Server tab's placeholder-in-box fields (label-less
`Field` + bare `TextField` — the Folders add-row pattern) sit under no
heading — the tab name carries it. The only inline geometry left is
functional: the row flex (title/path left, button right), path
ellipsis, and the interval controls' widths.

Config interval row: an inline Field (`childrenLayout="inline"` +
`childrenContainerWidth="max"` — the documented inline-row pattern) —
the "Sync every" label sits on the same line as the controls: numeric
interval box (fixed 3rem) then the unit dropdown. The dropdown fills
the remaining row width: its trigger exposes no style/class hook
(`DropdownProps` has none), so a compact fixed-width box is not
reachable without fighting the runtime's stretched-button CSS with
scoped `!important` — the row lets the trigger fill instead (same
reason the icon buttons use inline styles: only inline wins).

## Icons — `src/icons.tsx`

Inline SVG stroke icons (Lucide, ISC License — attribution comments are
kept in the source as required): tab icons (Sync, Folders, Config) at
18px and UI icons (Cloud, Folder, FolderOpen, ArrowUp, Plus, Trash) at
20px. Every icon carries the dependency's `armada-icon` class.
`pluginIcon` is the cloud icon shown in the loader.