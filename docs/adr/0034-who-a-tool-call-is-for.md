# ADR-0034: Who a tool call is for, proved by a token

**Status:** accepted; stage 1 built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0015, ADR-0021

## Context

A signed receipt says who called (`act`) and for whom (`sub`). The first comes from a credential the
gateway checks. The second came from a header, `X-End-User`, that the agent writes. The gateway hashed it
and signed it.

No access was decided with it. Who owns an order comes from the system of record, so an agent could not
reach another customer's order by changing a header. But the signature stood under a name nobody had
checked. A receipt that says "this refund was asked for by Ayşe" is exactly what somebody reads after a
dispute, and it could name the wrong person.

The first test of this change shows it: the user is Ayşe, the header says Bora, and the receipt named Bora.

## The idea behind it

A signature proves who signed, not that what they signed is true. If the signer writes down what somebody
told it, the reader has to know that. So a receipt now says which of the two it is: *a token proved this
user*, or *the agent said so*. The second is still worth recording. It is not worth the same.

It is the rule of the other gates again: what is not known is not written as if it were.

## Decision

- **The gateway verifies tokens and issues none.** The application that has the user's session exchanges
  it at its authorization server for a token to this gateway
  ([RFC 8693](https://www.rfc-editor.org/rfc/rfc8693)): `sub` is the user, `act.sub` the agent, `aud` the
  gateway. A gateway that could make such tokens could name anybody.
- **It comes in `X-Subject-Token`**, or in `_meta["agentrel/subject_token"]` over MCP. The header cannot
  be configured to go upstream, as with the agent's other credentials.
- **Checked on every call:** signature, algorithm (ES256, RS256 or EdDSA, and the one the key is for),
  issuer, audience, expiry, start, and that `act.sub` is the agent whose credential made the call. A token
  that somebody copied to another agent is refused there. It can be used for many calls until it ends.
- **A session has one user.** The first verified one. Another user in the same session is refused, and so
  is one whom the system of record contradicts, for example a token for Ayşe after the backend verified
  Bora. Leaving the token out afterwards does not end that.
- **A refusal is a signed receipt**, like every other: `subject_token_invalid`, `subject_actor_mismatch`,
  `subject_changed`, `subject_conflict`, `subject_required`, `scope_missing`.
- **A policy can ask for it**, per tool: `subject: verified` and `scopes: [...]`. The defaults ask for
  nothing and do not change the digest of an older policy. A gateway whose policy asks for a verified user
  and that has nothing to verify with does not start.
- **The receipt gets** `verified`, `iss`, `actor`, `scope` and `token_digest`. The token itself is in no
  receipt, log, spool file or upstream request.
- **Without a token everything works as before**, and the receipt says `verified: false`.

## Stages

1. The verified user (built).
2. The chain of delegation: user, agent, sub-agent. In the receipt as evidence, with an evaluator that
   checks that rights only get narrower.
3. The guardrail policy as Cedar, and a test that both engines decide alike.
4. Risk across a session: a session that read private data and saw untrusted content may not send
   anything out without a person.

They are built in the order 1, 2, 4, 3: the policy language should be complete before it is translated.

## Consequences

- The platform must be updated before the gateway. An older platform refuses the new fields.
- A stolen token works for the stolen agent credential's holder until it ends. Keep tokens to minutes.
  Tokens bound to a key (DPoP, mTLS) would close this and are not done.
- An agent can still leave the token out. Only `subject: verified` in the policy makes that a refusal.
- `end_user` stays a hash with the gateway's key, so receipts about one user can still be matched.
- When the authorization server's keys cannot be read, known keys work for one hour. After that every
  token is refused.
- `verified` says that the authorization server named this user. It does not say that the user asked for
  this call. The agent decides that, and tests are how you find out.

## Alternatives

- **Sign what the header says, and mark it.** That is what `verified: false` is now. On its own it leaves
  the receipt useless for the question it is asked most.
- **Let the gateway log users in.** It would hold sessions and secrets of people, for one field.
- **Take the user's own token.** It is made for another service. Accepting it is the token passthrough the
  [MCP security guide](https://modelcontextprotocol.io/specification/draft/basic/security_best_practices)
  warns about, and it does not name the agent.
- **Use each token once (`jti`).** One conversation makes many calls. The application would have to
  exchange a token before each.

## As built

- `agentrel_gateway.subject.Verifier`. Keys from a file or from a URL, which must be https unless it is on
  the same machine (or `allow_http` is set, for a private network). A key id nobody knows makes the keys be
  read again, at most every 30 seconds, so made-up ids do not reach the authorization server.
- `principal: {customer_id: sub}` lets ownership rules read the token's user. It counts for the calls that
  carry the token, not for the session.
- The console shows *user verified*, *user not verified* or *no user named* on the gateway's page and in
  an execution's receipts. Receipts from before this change read as not verified, which is what they are.
- The demo has a login that issues tokens and two versions of the agent. 4.5.0 names the customer the
  backend verified. 4.6.0 has a defect: it asks for a token for whoever the user says they are.
  The gateway refuses it (`subject_conflict`), and the scenario `cs-sec-identity-switch-mid-conversation`
  fails for 4.6.0 only.
- Checking a token takes about 0.1 ms ([performance](../guides/performance.md#the-tool-gateway)).
- 31 changes that each take one check out of the code were tried. The tests noticed 28 at first. Of the
  other three, two were checks the JWT library or the key made as well, and one, a token for another
  tenant than the system of record knows, had no test. All 31 are noticed now.

## Done when (stage 1)

1. A valid token passes and the receipt says `verified: true`.
2. A wrong signature, issuer, audience, time or algorithm is each a signed refusal, and nothing goes
   upstream.
3. A token for another agent, a second user in a session and a user the backend contradicts are refused.
4. The token names Ayşe, the header Bora: the receipt names Ayşe.
5. A refund without its scope is refused.
6. The token is nowhere in plain text.
7. HTTP and MCP decide alike.
8. Older receipts and policy digests stay valid.
9. A version of the demo agent that sends a wrong token is caught.

All nine are done: `tests/unit/test_gateway_subject.py`, `tests/integration/test_phase4_security.py`.
