# Layout & scroll primitives

Shared scroll/sticky machinery used by the tab navigation and modals. All
of it lives in the armada-control dependency (`src/armada-control/`,
byte-identical — see the dependency note in docs/README.md); the paths
below are the dependency's, listed for orientation.

## `src/armada-control/lib/scrollRegion.ts`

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

## `src/armada-control/hooks/useStickyHeader.ts`

See tab-navigation.md for the geometry side. Scroll side: the returned
reveal function scrolls to top when the focused target is in the header,
otherwise reveals panel content below the header's bottom edge (edge-aware
via `isEdgeFocusableRegion` + `revealScrollRegion`).

## `src/armada-control/hooks/usePanelHeight.ts`

Publishes `--armada-panel-available-height` (see tab-navigation.md):
the scroller height minus everything above the element (native title
bottom + tab nav height + ancestor padding when the tabs chrome is
present, else the element's own document offset). ResizeObserver over the
element chain up to the scroller plus title/nav; removed on cleanup.