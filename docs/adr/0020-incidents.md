# ADR-0020: Incidents — findings grouped per agent, with an owner and a timeline

**Status:** accepted · **Date:** 2026-12-03

## Context

R-INC (§32) asks for a focused incident workflow; the backlog adds "grouping findings, with
timeline and owner". Until now a finding (ADR-0017) was the unit of follow-up. One defect in
production usually opens several findings at once: a critical violation per control and a
failure-rate regression on the same monitor, sometimes on several monitors of the same agent.
People then acknowledge and resolve each finding on its own, nobody is named as responsible,
and there is no single record of what happened and when.

## Decision

1. **An incident groups findings of one agent.** It has a per-workspace number (`INC-7`), a
   title, a severity, a status, an optional owner and a summary. A finding belongs to at most
   one incident (unique link). Incidents can also be opened by hand, from findings or with
   none; an incident's findings must all be of its agent.
2. **Grouping is automatic and conservative.** When a new finding opens:
   - if its agent has a live (not resolved) incident, the finding joins the most recently
     opened one;
   - otherwise a *high* or *critical* finding opens a new incident; a *medium* or *low* one
     stays on its own (people can still add it to an incident).

   This is serialised per workspace with a transaction-scoped advisory lock, so two workers
   that open findings of the same agent at once cannot open two incidents. The lock also fixes
   the lock order for every incident and finding change: this lock, then the incident, then
   its findings. The worker takes it before it updates or opens a finding, a person before the
   incident or the findings an incident groups, so a person resolving an incident and a worker
   adding a finding to it queue instead of deadlocking. A finding that is only
   updated (new occurrence of a live finding) does not touch its incident.
3. **Severity follows the worst finding.** A joining finding more severe than the incident
   raises it (timeline event); a person may also change it. It is never lowered automatically.
4. **Status: open → acknowledged → mitigated → resolved.**
   - *acknowledge*: someone is on it; the actor becomes the owner if there is none.
   - *mitigate*: the impact is stopped (a rollback, a flag) but the cause is not fixed.
   - *resolve*: needs a note and, optionally, a root cause. It is refused while attached
     findings are still live, unless the request asks to resolve them with the same note.
   - A new finding joining a *mitigated* incident sets it back to *open* (the impact is back).
     A resolved incident is never reopened: a recurrence opens a new incident, as findings do.
     Incidents that share a finding's source, kind and key are shown on each other's page (added 2026-12-29). It is read,
     not stored: findings that people move count where they are now.

   All transitions need the reviewer role, like findings.
5. **The timeline is append-only evidence.** Every change (opened, finding added or removed,
   status, owner, severity, title, notes) writes an `incident_events` row with actor, time and
   data. The table has the immutability trigger of ADR-0005; corrections are new notes. Audit
   events are written as well.
6. **The owner is a workspace member** (any role), checked on assignment.
7. **Alerts.** Two new alert rule events: `incident.opened` and `incident.resolved`, through the
   same outbox (ADR-0019), with the incident's severity and agent for rule filtering.

## Consequences

- Several defects of one agent at the same time end up in one incident; people split them by
  moving findings to another incident (remove + add). This is the price of not guessing causes.
- Medium and low findings do not page anybody by themselves, which matches the default alert
  rule severity (high).
- No on-call schedules, escalation policies or SLAs: an owner is a person, not a rotation.
- Incidents do not cross agents. A platform-wide outage shows as one incident per agent.
