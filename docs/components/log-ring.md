# Log ring — `backend/logring.py`

Memory-only log ring with pull-based delivery to open viewers. No log file
is ever written.

## Design

`deque` of the last `CAPACITY` (1000) timestamped lines. Every line carries
an implicit sequence number (`_end` = the number after the newest line).
Viewers pull with `get_logs(since)` after a `nextdeck/logs_updated` ping.

## Delivery gating

- Pings are batched (one `call_soon` per burst, `_ping_queued` guard) — a
  big sync spawns hundreds of lines and must not spawn hundreds of events.
- Pings are only sent while a viewer is open (`set_log_stream(enabled)`
  from the LogsModal open/close).
- Lifecycle/error lines are also echoed to `decky.logger` (`host="info" |
  "warning"`) so they stay in the host log.

## `get_logs(since)`

Returns `{end, lines}`: lines with sequence ≥ since, clamped to what the
ring holds. If `since > end` the plugin reloaded (counters restarted) and
the window resets to the whole ring.

## Frontend side

The LogsModal holds a sequence watermark (`endRef`), pulls the full ring on
open, pulls only what is new on each ping, and caps its own list at the
ring size so a long session stays bounded. See armada-control.md.