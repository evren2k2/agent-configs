---
name: cache-keepalive
description: Use when the user agrees to keep this session's prompt cache warm while it waits — on the user coming back, or on a long-running shell or subagent. One recurring job pings the session every 30 min for up to 16 h so the next real turn reads the cache instead of rewriting the whole context; a ping is a one-word reply with no tool calls and nothing is re-scheduled. Stops early only after a checkpoint is written.
---

# SKILL: Cache keep-alive

## Why
Claude Code caches the conversation at a **1-hour TTL**, and a cache read refreshes the timer at no
cost. Past an hour of idle the next turn rewrites the entire context at 2× the input price. A ping
reads it instead: 0.025× on Fable 5.2 / 5.1, 0.05× on Opus 5.5, 0.1× on Opus 5 / 4.8.

Every request re-reads the whole context, so a ping must be **one request** — a reply and no tool
call. The first version of this skill chained one-shot jobs, each ping scheduling the next. Measured
on those pings (2026-11-06 → 12-09, 721 pings with nothing else in the turn): 369 took three
requests and 228 took two, a `date` call and a `CronCreate` on top of the reply. A recurring job
needs neither, and an evenly spaced one fires the same number of minutes late every time, so its
period is exact.

Break-even ping count is (2 − r)/r for read multiplier r: 79 on Fable 5.2 / 5.1, 39 on Opus 5.5,
19 on Opus 5 / 4.8. At two pings an hour a 16 h run is 32 pings: a win on Fable and on Opus 5.5, a
loss on Opus 5 / 4.8 — there use a 9 h deadline or do not arm. How a subscription's usage limits
weight reads vs writes is unmeasured.

While the ping job runs the session is never idle for an hour, so idle compaction does not fire.

## When to ask
Ask the user **once per session**, in plain words, at whichever comes first:
- the start of the session, once you can see it will be long or large-context work;
- launching a long-running shell (`run_in_background`) or subagent you will wait on;
- the end of a working block where you expect the user to come back to this session.

Example: *"Want me to keep this session's cache warm while you're away? I'd ping every 30 min for
up to 16 h (about $X total at this context size, vs about $Y to rewrite the cache cold)."* Work the
two numbers out from the current context size and the model's prices (X = 32 pings × context × read
price; Y = context × 2 × input price); do not quote ones you have not computed. Skip the question
for short or small-context sessions, where a cold resume is cheap. If the user says no, do not ask
again this session.

## Arming
Two jobs, created once. Nothing is re-scheduled after that.

1. **Ping job** — `CronCreate` with `recurring: true` and two minutes half an hour apart, off the
   :00 / :30 marks, e.g. `7,37 * * * *`. Do not use uneven minutes (`0,50`): an unevenly spaced job
   runs a different number of minutes late each time and a gap can pass the hour. Prompt:

   `[cache keep-alive] Reply with the single word "ok". No tool calls, no status, nothing else.`

2. **Deadline job** — `CronCreate` with `recurring: false`, pinned to the minute/hour/day/month
   16 h from now (one `date` call gives you now). Prompt:

   `[cache keep-alive deadline] Follow the cache-keepalive skill's deadline step.`

3. Tell the user it is armed and until when, using the run times `CronCreate` returned.

If a recurring job with a period under 50 min already runs in this session (a monitoring check-in),
it keeps the cache warm by itself: arm only the deadline job, and add the ping job when you delete
that check-in.

## On each ping
Reply `ok`. That is the whole turn: no tool call — not `date`, not `CronList`, not a status check —
because each one re-reads the full context. The job fires again by itself.

The one exception: if you already know this session is finished — the work is done, no background
task or subagent is pending, and the user is not expected back here — go to *Stopping* instead.

## Deadline step
Fires once, 16 h after arming.
- If the user has sent a real message since the keep-alive was armed (or since the last deadline
  step), they are still using the session: create a new deadline job 16 h from now, and check with
  `CronList` that the ping job still exists (a recurring job expires 7 days after it was created;
  re-create it if it is gone).
- Otherwise go to *Stopping*.

## Stopping
Stopping lets the cache go cold, so the work must be resumable from a **fresh** session first:
1. Write a checkpoint with the `checkpoint` skill (`checkpoint.py write --project <p>`; in a
   project with a node tree, update the node's `## State` first and add `--node <id>`, or the
   write is refused) — this is
   the last moment the full context is still cheap to read. Skip only if nothing has happened
   since the last checkpoint.
2. `CronList`, then `CronDelete` the ping job and any pending deadline job.
3. Reply in one line: stopped, why, and where the checkpoint is.

Stop the same way when the user says to stop. Session-only: cron jobs die with the session, so
exiting Claude Code needs no cleanup.
