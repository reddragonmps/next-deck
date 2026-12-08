# Tab navigation — carousel, motion, header, panel sizing

The plugin's tab UI is a gamepad-first carousel: previous / current / next
tab pills with bumper-button hints, animated transitions, a sticky header,
and panel focus entry. The whole system is the armada-control dependency
(`src/armada-control/`, byte-identical — see the dependency note in
docs/README.md); the paths below are the dependency's, listed for
orientation. It renders `armada-*` classes and publishes `--armada-*` CSS
variables; next-deck adds nothing to it.

## TabNavigation — `src/armada-control/components/TabNavigation.tsx`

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

## Carousel motion — `src/armada-control/hooks/useTabCarouselMotion.ts`, `src/armada-control/lib/tabCarouselMotion.ts`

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

## Controller hints — `src/armada-control/components/ControllerButtonHint.tsx`

Decky does not export Steam's visible button glyph component, so it is
found at runtime (`findModuleExport` over module exports, matching the
L1/R1 glyph implementation) with a `‹ ›` text fallback.

## SteamNavigation — `src/armada-control/components/SteamNavigation.ts`

Type cast of decky's `Focusable`: Steam provides the focus props
(`navRef` with `TakeFocus`/`BFocusWithin`, `onMoveLeft/Right/Down`,
`scrollIntoViewWhenChildFocused`, `fnScrollIntoViewHandler`,
`focusableIfEmpty`) on the component Decky exports, but its typings do not.

## Sticky header — `src/armada-control/hooks/useStickyHeader.ts`

Keeps the tab header pinned under Decky's native title and plumbs measured
geometry into CSS variables (see layout-scroll.md for the scroll side):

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

## Panel height — `src/armada-control/hooks/usePanelHeight.ts`

Measures the space left below the sticky header (native title + tab nav +
ancestor padding) and publishes `--armada-panel-available-height`, so
LoadingState and friends can centre within the visible panel instead of the
full scroll height. ResizeObserver over the element chain up to the
scroller, plus the title/nav elements.