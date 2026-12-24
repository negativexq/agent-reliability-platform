# ADR-0019: Alert delivery — channels, rules and a delivery outbox

**Status:** accepted · **Date:** 2026-12-02

## Context

Findings (ADR-0017) were visible only in the console and the bell, so a critical violation
in production waited until someone opened the page. Phase 6 asks for alert delivery
(webhooks, e-mail, Slack) and notification rules. Incidents, monitoring dashboards and
periodic deployment health checks stay in the backlog.

Delivery talks to systems outside the platform, so it has to:

- never lose an alert because a receiver was down, and never block the code that raised it;
- never send the same alert twice to one channel;
- keep credentials out of the database and out of API responses;
- not turn the platform into an SSRF tool (threat T1).

## Decision

1. **Channels, rules and deliveries are separate.** A *channel* is a destination: `webhook`
   (any HTTPS receiver), `slack` (an incoming webhook) or `email` (SMTP). A *rule* picks
   which events go to which channel: event types, a minimum severity and, optionally, agents.
   A *delivery* is one event sent to one channel, with its status and attempts.
2. **Outbox in the same transaction.** `emit()` runs inside the transaction that changes the
   finding. It writes one delivery per matching channel and enqueues an `alert.deliver` job
   (ADR-0002). If the finding change rolls back, no alert exists. If a receiver is down, the
   finding still commits. A unique `(channel_id, event_id)` means one event reaches a channel
   once, even when several rules match it or a transaction is retried.
3. **The payload is a snapshot.** It is built when the event happens, versioned
   (`agentrel.alert.v1`) and stored on the delivery. Retries send exactly what was decided,
   and the console shows what went out.
4. **At-least-once, bounded retries.** 429, 5xx, timeouts and connection errors are retried
   with exponential backoff, up to `AGENTREL_ALERT_MAX_ATTEMPTS` (default 6). Other 4xx
   answers and configuration errors (missing secret, SMTP not configured, refused recipient)
   fail at once: retrying cannot fix them. Receivers deduplicate on `X-AgentRel-Delivery`.
   A failed delivery can be retried by an admin from the console. The receiver is called
   outside any database transaction. A worker whose lease ran out while it waited records a
   sent alert but not a failure: the attempt that took the job over decides that.
5. **Secrets are references.** Like model providers, credentials are `secret:NAME`, resolved
   from `AGENTREL_SECRET_NAME` at send time:
   - the HMAC signing secret of a webhook;
   - the Slack incoming-webhook URL, which is itself a credential.

   SMTP credentials are operator settings (`AGENTREL_SMTP_*`), never API input.
6. **Webhooks are signed.** The `X-AgentRel-Signature` header is `sha256=` followed by
   HMAC-SHA256(secret, `timestamp + "." + body`), and the request carries
   `X-AgentRel-Timestamp`. Receivers can check both integrity and freshness.
7. **Outbound hosts are allowlisted.** Webhook and Slack URLs must be on
   `AGENTREL_ALLOWED_ALERT_HOSTS` (default `localhost, 127.0.0.1, hooks.slack.com`). They
   are checked when the channel is saved and again, with DNS resolution, at send time.
   Redirects are not followed.
8. **Events.** The first events are `finding.opened`, `finding.acknowledged` and
   `finding.resolved`. A live finding that gets more occurrences does not alert again; a
   recurrence after resolution is a new finding (ADR-0017), so it alerts. `alert.test` is the
   message of the console's Test button. Releases and deployments can become event sources
   later through the same `emit()`.
9. **Admins manage channels and rules.** They point the platform's data at external systems.
   Every change is audit-logged; reading them and the delivery history needs only read access.

## Consequences

- An alert can arrive twice: a worker can die after sending but before recording it.
  Receivers should deduplicate on the delivery id.
- Each event is one message per channel, up to a limit (see "Many at once" below). A live
  finding does not alert again as it grows.
- E-mail needs an SMTP relay configured by the operator. Without one, e-mail deliveries
  fail with a clear reason instead of queueing forever.
- Incidents (grouping findings), on-call routing and escalation are not part of this ADR.

## Many at once (added 2026-12-24)

One bad release can open forty findings in a minute. Forty messages in a Slack channel are read by nobody, and the one that
matters is among them.

- A Slack or e-mail channel gets at most 10 alerts in 10 minutes (`AGENTREL_ALERT_BURST`, `AGENTREL_ALERT_BURST_MINUTES`; 0 turns it off).
  What comes after that is `grouped`: it goes out as one message, 10 minutes after the first of them. The message has the count per severity
  and the 20 most severe with their titles.
- **Only alerts at least as severe count.** Ten small ones do not hold back a critical one. The eleventh critical one within
  10 minutes waits, and by then somebody has been told ten times.
- **A webhook gets every event, one by one.** A program reads it and does its own grouping.
- Nothing is dropped. Every event keeps its own row in the history, with the message it went out in (`digest_id`).

The limit belongs to the whole installation, not to each channel. That is one setting less to get wrong. Different limits for each
channel can come when somebody needs them.
