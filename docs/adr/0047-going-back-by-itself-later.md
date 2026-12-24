# ADR-0047: Going back by itself, later

**Status:** accepted, built 2026-12-24 · **Date:** 2026-12-24 · **Extends:** ADR-0016

## Context

A deployment that does not work right after it was made is rolled back by itself ([ADR-0016](0016-release-engineering-deployments.md)).
One that worked and breaks a day later was only marked `UNHEALTHY` and reported. That was on purpose: what breaks later is
often a database or a model provider, and the older version needs it too. Going back then helps nobody and changes what serves.

But some versions do break later by their own fault, by a leak or a full disk, and at night nobody answers the alert. Whoever
runs the agent knows which of the two is likelier. The platform does not.

## Decision

An environment can say after how many minutes (`rollback_after_minutes`, 0 to 1440). **0 is the default: never.** An admin sets it, and it
is in the audit log.

A version is then rolled back when all of these hold:

- It has worked, and has failed its health check for that long, at least **three looks in a row**. One look that passes starts
  the time over.
- **Somebody looked.** An engine that does not answer or a targets file that changed says nothing about the version, so it does
  not count.
- **It is still the platform's container.** If somebody at the machine put another one in its place, it is left alone.
- **No other deployment is on its way** to the environment. The platform waits and looks again.

It is tried **once per outage**, and a version that an automatic rollback brought back is **never rolled back by itself again**. If
every version needs what is down, the platform goes one step back and stays there.

The rollback itself is the same one a person starts: the release's latest decision must still be PASS, a withdrawn artifact does not come
back ([ADR-0037](0037-a-signed-decision-can-be-taken-back.md)), and the configuration comes back with the image. The event `deployment.rolled_back`
goes to the channels whose rules ask for it, also for the rollback right after a deploy.

## Consequences

- After an outage of something else, the older version serves until somebody deploys the newer one again. That is the price, and why it
  is off unless asked for.
- A machine that restarts leaves its containers stopped (`--restart no`). With a period set, the platform then starts the older
  version, not the one that ran.
- With a look every five minutes, fewer than ten minutes makes no difference: three looks take that long.

## Alternatives

- **On for everybody.** It would change what serves in production on an update nobody read about.
- **Start the same version again first.** It would help with a leak and a restarted machine. It also hides a version that dies every
  hour. Worth its own setting if somebody needs it.
- **Ask whether other environments are down too**, as a sign of a shared cause. Test and production rarely share a database, so
  it would be wrong exactly when it matters.
- **Go by the failure rate of the monitor.** It says more about the agent than a health check. It also needs hours of traffic, and a
  finding already tells a person. Not done here.
