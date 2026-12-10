# Scheduler — `backend/scheduler.py`

Periodic sync and wake detection as CLOCK_BOOTTIME timerfds — never a
sleeping task.

## Why not the loop's own timer

The event loop's `call_later` runs on `CLOCK_MONOTONIC`, which **stops while
the system is suspended**. On a device that sleeps between syncs, a monotonic
deadline neither advances nor fires during suspend: the interval stretches by
the sleep duration, and a deadline that passed while asleep is only noticed
once the device is awake and the loop resumes — so the periodic cadence drifts
or effectively stalls across suspends.

`CLOCK_BOOTTIME` is the clock that keeps counting through suspend. A timerfd
armed on it expires on wall-clock (boot) time regardless of sleep, so the
interval means what the user configured, and expirations missed while asleep
accumulate in the kernel. The first readable event after resume triggers a
single catch-up sync; the engine is single-flight, so piled-up expirations
coalesce into one run instead of a burst.

## Design

One repeating timerfd (`_BootTimerfd`, timerfd(2) via ctypes, libc loaded by
soname like the inotify binding), registered with `loop.add_reader`. It is
re-armed only on `restart()` (a config save changes the interval) — there is
no per-tick re-arm, because the timer repeats on its own. The loop does zero
work between ticks.

The timer is armed **periodic** (`it_value` = `it_interval` = the interval)
rather than as a re-armed one-shot: a repeating timer needs no bookkeeping to
re-arm itself after every fire, which keeps the tick path free of state.

## Tick semantics

- A readable timerfd drains the expiration count, then runs `_tick`.
- A tick that lands while a sync is already running is dropped (no pile-up);
  the next expiry covers it.
- Each tick requests every pair that has a local directory set, in config
  order (the engine's worker restores that order anyway). A tick is a full
  request: the pair trees plus their directory symlinks.
- `restart()` (from `save_config`) drains any pending expiry and re-arms with
  the new interval, so a config change never leaves a stale tick behind.

## Interval

`sync_interval_value` × unit seconds (`INTERVAL_UNITS` from config.py:
s=1, m=60, h=3600); validation guarantees 0 (disabled) or ≥ 30 s. A 0
interval disarms the timer (`timerfd_settime` with both fields zero) and
logs "periodic sync: disabled"; a nonzero interval logs "periodic sync:
interval set to N unit" — one of the first-boot log lines.

## Wake detection (`WakeSync`)

`sync_on_wake` (config, default true) adds a second CLOCK_BOOTTIME
timerfd used purely as a resume detector. It fires on a fixed cadence
(`CHECK_S`, 10 s — not a sync interval), and each fire compares the
kernel's accumulated suspend time (`_suspend_delta()`: CLOCK_BOOTTIME
minus CLOCK_MONOTONIC — constant while the system runs, growing by the
sleep duration on every resume) against the previous fire's value.
Growth means the system slept in between: every complete pair is
requested (a full request — trees plus symlinks) and one "device resumed
from suspend" line is logged. No growth means a quiet fire — zero work
beyond the comparison.

The comparison is level-triggered, not edge-triggered: a sleep that
happened while the timer was disarmed (option off) is still caught by
the first fire after re-arm, and a sleep shorter than one period
surfaces on the next fire — at most `CHECK_S` after the resume. The
option disarms the timer (`restart()` runs on every config save, like
the periodic one), so an off toggle costs nothing beyond the held fd.