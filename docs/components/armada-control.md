# Armada Control dependency — tabs, modals, scroll, theme

This document covers the armada-control dependency (`src/armada-control/`,
byte-identical — see the dependency note in docs/README.md) and the thin
next-deck layer built on it. The dependency's paths are listed for
orientation: it renders `armada-*` classes, publishes `--armada-*` CSS
variables and carries its own i18n; next-deck adds nothing to its tree —
its own dialogs, icons and inline geometry are composed on top of it as-is.

## Tab navigation — carousel, motion, header, panel sizing

The plugin's tab UI is a gamepad-first carousel: previous / current / next
tab pills with bumper-button hints, animated transitions, a sticky header,
and panel focus entry.

### TabNavigation — `src/armada-control/components/TabNavigation.tsx`

- Layout: left bumper hint, previous-tab button, current tab (aria-live),
  next-tab button, right bumper hint, plus a "ghost" decoration for the
  leaving tab during a transition.
- `adjacentTab` (lib/tabNavigation.ts) wraps the index for prev/next.
- Bumpers (LB/RB) switch tabs from anywhere inside the root
  (`onButtonDown`, preventDefault + stopPropagation); header focus moves
  into the panel on entry, panel focus stays out of the header otherwise.
- `onMoveLeft/Right` on the header switch tabs without stealing focus into
  the panel; `onMoveDown` enters the panel.
- Motion is prepared BEFORE React moves the tab slots
  (`prepareMotion(direction, targetId)` then `setTransition`), and runs via
  `useTabCarouselMotion` (below).
- Registers a modal focus scope (lib/modalFocus) so nested modals can
  return focus to the right place.
- The dependency's version also accepts an optional `onBack` handler
  (armada-control's game-library back button); next-deck does not pass it.

### Carousel motion — `src/armada-control/hooks/useTabCarouselMotion.ts`, `src/armada-control/lib/tabCarouselMotion.ts`

Web Animations API, snapshot-based:

- `prepare()` captures every slot's geometry snapshot (surface rect,
  corner radii, icon/label rects, label clip/opacity, background/color)
  before the DOM changes.
- After React re-renders, `useLayoutEffect` reads the new snapshots and
  animates surface/icon/label from old → new (translate + shape keyframes
  via `tabMotionFrames`). The ghost animates to the leaving edge
  (`atBoundary` centres it at the edge rect, zero-width label).
- Coordinates are transformed into the header's local space with a scale
  factor (`localRect`) — Steam renders the QAM at a non-1 CSS scale.
- Duration/easing come from the header's computed animation style;
  `prefers-reduced-motion: reduce` skips animation entirely (also watched
  for changes). A ResizeObserver cancels in-flight animations when the
  layout changes mid-transition; a generation counter makes late
  `finished` promises no-ops.

### Controller hints — `src/armada-control/components/ControllerButtonHint.tsx`

Decky does not export Steam's visible button glyph component, so it is
found at runtime (`findModuleExport` over module exports, matching the
L1/R1 glyph implementation) with a `‹ ›` text fallback.

### SteamNavigation — `src/armada-control/components/SteamNavigation.ts`

Type cast of decky's `Focusable`: Steam provides the focus props
(`navRef` with `TakeFocus`/`BFocusWithin`, `onMoveLeft/Right/Down`,
`scrollIntoViewWhenChildFocused`, `fnScrollIntoViewHandler`,
`focusableIfEmpty`) on the component Decky exports, but its typings do not.

### Sticky header — `src/armada-control/hooks/useStickyHeader.ts`

Keeps the tab header pinned under Decky's native title and plumbs measured
geometry into CSS variables (see Layout & scroll below for the scroll
side):

- Finds the native Decky title (no size token exists — measure it) and the
  first opaque ancestor background colour → `--armada-native-surface`.
- Publishes `--armada-native-title-height`,
  `--armada-native-content-padding` (cancels Decky's content padding so
  the header owns the gap), `--armada-tab-header-layer` (native title
  z-index + 1, so the title shadow stays below the tab surface) and
  `--armada-tab-scroll-inset`.
- Sets the scroller's top `scroll-padding` (bindScrollPadding, saved and
  restored) so native fallback scrolling stays clear of the header.
- Re-measures on resize AND on theme changes: a MutationObserver watches
  ancestor class/style attributes and `<head>` (QAM renders in a different
  window from the plugin's JavaScript context).
- Returns the reveal function used as the scroll-into-view handler:
  focusing the header scrolls to top; focusing panel content reveals it
  below the header (edge-aware via lib/scrollRegion).

### Panel height — `src/armada-control/hooks/usePanelHeight.ts`

Measures the space left below the sticky header (native title + tab nav +
ancestor padding) and publishes `--armada-panel-available-height`, so
LoadingState and friends can centre within the visible panel instead of the
full scroll height. ResizeObserver over the element chain up to the
scroller, plus the title/nav elements.

## Modals — framework, focus return

### Modal framework — `src/armada-control/components/ArmadaModalRoot.tsx`, `modalFocusView.tsx`

next-deck's own dialogs (LogsModal, FolderPickerModal, ConflictModal) and the
pair-remove confirmation are built on the framework as-is; its dialogs
render `armada-control-dialog*` classes, styled by the dependency's
stylesheet.

- `showArmadaModal(view, parent?, props?)` wraps `showModal`: it captures
  the currently focused modal scope (`captureModalFocus`) BEFORE opening,
  injects `closeModal` into the view (Steam injects dismissal into the
  direct child of showModal), and provides the captured scope through a
  `ReturnFocus` context.
- `ArmadaModalRoot` renders a `ModalRoot` with the plugin's styles,
  registers a modal focus scope (element, `TakeFocus`, `BFocusWithin`,
  modal=true, parent=returnFocus target) and wraps the body in
  `SteamNavigation` with `scrollIntoViewWhenChildFocused="force"` and a
  custom handler (`revealModalFocus`, lib/modalScroll) so focused rows are
  scrolled into view correctly. It also renders `<ArmadaStyles />` itself,
  so modal trees carry the stylesheet even outside the plugin's React tree.
- Region helpers: `ArmadaDialogHeader`, `ArmadaDialogBody` (scrollable,
  styled), `ArmadaDialogFooter` (row-flow footer).
- `ArmadaConfirmModal` — title/description/confirm/cancel; `closeBeforeConfirm`
  handles submit dismissal before running the action (used where the
  action itself opens another modal).
- `useModalReturnFocus()` — reads the captured scope inside a modal.

### Focus return — `src/armada-control/lib/modalFocus.ts`

Registry of `ModalFocusTarget`s (element + takeFocus/hasFocus + parent),
scoped per document (`WeakMap<Document, WindowScopes>` with a version
counter).

- `captureModalFocus()` picks the visible scope that has focus, else one
  containing the activeElement, else the single visible scope.
- `registerModalFocusScope(...)` returns a disposer: on dispose it bumps
  the document's version and — for modal scopes — schedules a
  `requestAnimationFrame` return-focus walk up the parent chain (skipping
  invisible targets). The version guard makes the scheduled return a
  no-op if the window stack changed meanwhile. Steam can lose the opener
  when a reset removes its row while a dialog closes, and can deactivate a
  navigation tree without sending a blur event — hence the explicit
  `takeFocus()` walk. QAM lives in a separate window, whose frame resumes
  when Steam reveals it — hence rAF.

### Scroll reveal — `src/armada-control/lib/modalScroll.ts`

`revealModalFocus(boundary, target, fieldSelector)` — for a focused target
inside a modal: finds the Field (or footer) region around it, walks up to
any scrollable ancestor and reveals the region with edge awareness
(start: keep leading content when the first control still fits; end: keep
the label visible). See Layout & scroll below for the primitives.

## next-deck's dialogs

### LogsModal — `src/components/LogsModal.tsx`

next-deck's own dialog on top of the dependency framework
(`ArmadaModalRoot` + `ArmadaDialogHeader/Body/Footer`).

Pull-based delivery (see log-ring.md): open → `setLogStream(true)` + full
pull; each `nextdeck/logs_updated` ping → pull only past the watermark;
close → `setLogStream(false)`. The local list is capped at the ring size
(1000 lines) so a long session stays bounded; a failed pull leaves the
dialog open (pings still arrive). Auto-scrolls to the bottom on new lines.
A `Close` button in the footer mirrors the other dialogs (and gives the
modal a focusable footer row).

### FolderPickerModal — `src/components/FolderPickerModal.tsx`

Cloud folder picker modelled on the decky file picker: icon folder rows, an
"Up one level" row, and a "Select this folder" footer.

- Lists one WebDAV level per `browseRemote(path)` call (depth-1 PROPFIND;
  credentials never reach the frontend).
- Up-navigation: a depth-1 folder (e.g. `/Juegos`) has `/` as its parent;
  only the root itself (no segments) has no up row.
- Path normalisation comes back with every listing (`result.path`), so the
  displayed path always matches what the server resolved.
- Errors render inline with a Retry button (`attempt` counter re-runs the
  effect); empty folders show "(no subfolders)".
- Used by the Folders tab for the pair's remote path; `onPick` saves it
  via `updatePair`.

### ConflictModal — `src/components/ConflictModal.tsx`

The keep-local / keep-cloud dialog for conflicted files (frontend.md has
the behaviour; this is its shape on the framework): header, an intro line
explaining what happened and what each choice does, then one block per
pending conflict — the `pair[/rel]: path` line plus **Keep local** and
**Keep cloud** buttons, the pair wrapped in a nested `SteamNavigation`
scope claiming D-pad left/right to swap focus between them — and a Close
footer. While loading it renders the
dependency's `LoadingState` (compact); RPC errors render as an
`armada-note-error` line. It re-pulls the list on every
`nextdeck/conflicts` event while open, so conflicts detected mid-dialog
appear without reopening.

## Layout & scroll primitives

Shared scroll/sticky machinery used by the tab navigation and modals.

### `src/armada-control/lib/scrollRegion.ts`

- `steamFieldSelector(classMap)` — comma-joined list of every Steam Field
  class name (multiple section styles exist, so one class module may not
  match the rendered section).
- `findDeckyTitle(element, titleClass)` — the native Decky title inside the
  element's tabpanel.
- `findScrollParent(element)` — first ancestor with `overflow-y:
  auto|scroll` up to the document.
- `isEdgeFocusableRegion(container, region, edge)` — whether the first
  (start) / last (end) focusable control in a container lives inside
  `region` (skips hidden/disabled/tabindex<0/inert candidates). Drives
  edge-aware reveal behaviour.
- `revealScrollRegion(scroller, target, visibleTop, edge?)` — scrolls just
  enough to reveal `target` within the scroller viewport (scale-corrected:
  Steam renders at a non-1 CSS scale). Edge rules: at the start, leading
  content is preserved when the first control still fits at the top; at the
  end, the region's label is kept visible. Uses `behavior: "instant"` —
  Steam's smooth scroller cancels its old animation on an immediate
  scroll.
- `bindScrollPadding(element)` — saves the element's native
  `scroll-padding-top/bottom` baselines and returns `set(edge, value)` /
  `restore()`. `set` applies `max(baseline, inset)` (CSS math may be
  normalised by the browser, so the applied value is captured for exact
  restore). Used to keep native fallback scrolling clear of the sticky
  header without clobbering Steam's own padding.

### `src/armada-control/hooks/useStickyHeader.ts`

See the Tab navigation section for the geometry side. Scroll side: the
returned reveal function scrolls to top when the focused target is in the
header, otherwise reveals panel content below the header's bottom edge
(edge-aware via `isEdgeFocusableRegion` + `revealScrollRegion`).

### `src/armada-control/hooks/usePanelHeight.ts`

Publishes `--armada-panel-available-height` (see the Tab navigation
section): the scroller height minus everything above the element (native
title bottom + tab nav height + ancestor padding when the tabs chrome is
present, else the element's own document offset). ResizeObserver over the
element chain up to the scroller plus title/nav; removed on cleanup.

## Theme & styles

### Theme — `src/armada-control/theme.ts`

The design tokens are CSS variables with fallbacks into Steam's
`gpColor-*`/`gpBackground-*` tokens, namespaced `armada-*`.
Every token is `var(--armada-theme-<name>, var(--<gp-token>, <fallback>))` —
overridable via the `--armada-theme-*` variables, design follows Steam
otherwise. Tokens: accent/warning/success/error colours, surface, subtle
highlight (`rgba(255,255,255,.055)` — the Field-hover look), separator,
text, supporting/muted/disabled text + surfaces, spacing scale
(small/medium/large), text sizes, motion duration, tab hint size, loading
indicator sizes, dialog max height. next-deck composes its own geometry
from these tokens — inline styles at the call sites — rather than keeping
a copy or a stylesheet of its own.

### Style injection — dependency only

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
unavailable, sync paused in game; action-needed: pending conflicts) have
no dependency class: they are a
`<span>` inside the note row, colored with `theme.warning` inline.

### Rows — no boxes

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
focus walks a clean vertical axis. Both settings tabs render standard
rows with no group heading — the tab name carries it: the Config tab's
inline interval Field and `ToggleRow`s, the Server tab's
placeholder-in-box fields (label-less `Field` + bare `TextField` — the
Folders add-row pattern), all with standard separators. The only inline
geometry left is functional: the row flex (title/path left, button
right), path ellipsis, and the interval controls' widths.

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
kept in the source as required): tab icons (Sync, Folders, Server, Config)
at 18px and UI icons (Cloud, Folder, FolderOpen, ArrowUp, Plus, Trash) at
20px. Every icon carries the dependency's `armada-icon` class.
`pluginIcon` is the cloud icon shown in the loader.
