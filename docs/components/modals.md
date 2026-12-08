# Modals — framework, focus return, logs, cloud picker

## Modal framework — `src/armada-control/components/ArmadaModalRoot.tsx`, `modalFocusView.tsx`

The modal framework is the armada-control dependency (byte-identical — see
the dependency note in docs/README.md). next-deck's own dialogs (LogsModal,
FolderPickerModal) and the pair-remove confirmation are built on it as-is;
its dialogs render `armada-control-dialog*` classes, styled by the
dependency's stylesheet.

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

## Focus return — `src/armada-control/lib/modalFocus.ts`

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

## Scroll reveal — `src/armada-control/lib/modalScroll.ts`

`revealModalFocus(boundary, target, fieldSelector)` — for a focused target
inside a modal: finds the Field (or footer) region around it, walks up to
any scrollable ancestor and reveals the region with edge awareness
(start: keep leading content when the first control still fits; end: keep
the label visible). See layout-scroll.md for the primitives.

## LogsModal — `src/components/LogsModal.tsx`

next-deck's own dialog on top of the dependency framework
(`ArmadaModalRoot` + `ArmadaDialogHeader/Body/Footer`).

Pull-based delivery (see log-ring.md): open → `setLogStream(true)` + full
pull; each `nextdeck/logs_updated` ping → pull only past the watermark;
close → `setLogStream(false)`. The local list is capped at the ring size
(1000 lines) so a long session stays bounded; a failed pull leaves the
dialog open (pings still arrive). Auto-scrolls to the bottom on new lines.
A `Close` button in the footer mirrors the other dialogs (and gives the
modal a focusable footer row).

## FolderPickerModal — `src/components/FolderPickerModal.tsx`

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