# Scheduler — `backend/scheduler.py`

Two timers, both built on the same kernel mechanism: the periodic sync and
the "sync when the device wakes up" detector.

## Why not ordinary asyncio timers

The event loop's timers run on `CLOCK_MONOTONIC`, which **stops while the
system is suspended**. A sleeping device would stretch or stall the periodic
cadence. Both timers here instead use a `timerfd` on `CLOCK_BOOTTIME`,
which keeps counting through suspend: expirations missed while asleep
accumulate in the kernel, and the first readable event after resume is
handled immediately.

Practical consequence: after a suspend, the periodic sync may fire "late"
relative to the wall clock — by exactly the suspend duration. That is the
clock doing its job, not a stalled scheduler.

## Periodic sync (`Scheduler`)

One repeating timer armed with the configured interval (0 disables it). It
repeats on its own, so the loop does zero work between ticks and there is
no per-tick re-arm to get wrong. A tick that lands while a sync is already
running is simply dropped — no pile-up; the next tick covers it. Each tick
requests every complete pair.

## Wake detection (`WakeSync`)

There is no "device resumed" event to subscribe to, so the detector builds
one: a timer fires every 10 seconds and compares the kernel's accumulated
suspend time (BOOTTIME minus MONOTONIC) against its previous value. Growth
means the system slept in between — with "sync on wake" on, every complete
pair is requested.

The comparison is level-triggered, which gives two nice properties:

- a sleep that happened while the detector was disarmed (option off) is
  still caught by the first fire after re-arm;
- a sleep shorter than one period surfaces on the next fire — at most 10
  seconds after the resume.

The 10-second cadence is a detection heartbeat, not a sync interval: it
costs one subtraction per fire and nothing else.

## Shared plumbing

Both timers share one base class: one loop reader on the timerfd, one
arm/re-arm/disarm cycle, and two subclass hooks — the period to arm with
(and where the enable/disable log line belongs) and what one fire means.