# Log ring — `backend/logring.py`

The memory behind the in-app log viewer. There is no log file: the plugin
keeps the last 1000 timestamped lines in a ring buffer in memory, and the
UI pulls what it needs.

## How it works

- Every line gets an implicit sequence number. The ring is a deque of the
  last 1000 lines; older lines fall off and are gone for good.
- The viewer doesn't get pushed a stream. It pulls: the ring sends a cheap
  "lines updated" ping, and the UI calls `get_logs(since)` with the last
  sequence number it saw. The backend returns whatever it still holds,
  clamped to the ring.
- Pings are batched (one per burst of log lines) and **only sent while a
  viewer is open** — a big sync spawns hundreds of lines, and nobody should
  pay for pings no one listens to.

## Two audiences, one call

`log()` takes an optional `host=` argument. Lines passed with it are also
echoed to the Decky host logger (`decky.logger`), which keeps them in the
loader's journal — the lifecycle and error lines ("plugin loaded", "sync
worker crashed", config warnings) belong there so they survive even with no
viewer ever opened. Lines *without* `host=` are ring-only: visible in the
in-app Logs dialog, invisible anywhere else.

That distinction matters when debugging on the device: a quiet host log is
not evidence that nothing happened — high-volume lines (skip notices,
game-gate transitions, nextcloudcmd's own output) are ring-only by design.

## Line format

`[timestamp] [pair name] message` — the pair prefix is added automatically
when a log call names its pair, so lines from different pairs interleaving
in a busy log stay attributable.