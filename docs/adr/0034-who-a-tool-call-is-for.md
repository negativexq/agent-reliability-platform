# ADR-0034: Who a tool call is for, proved by a token

**Status:** accepted; stages 1 to 4 built 2026-12-23 · **Date:** 2026-12-23 · **Extends:** ADR-0015, ADR-0021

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
   checks that rights only get narrower (built, [below](#stage-2-rights-handed-from-agent-to-agent)).
3. The guardrail policy as Cedar, and a test that both engines decide alike (built,
   [below](#stage-3-the-policy-as-cedar)).
4. Risk across a session: a session that read private data and saw untrusted content may not send
   anything out without a person (built, [below](#stage-4-what-a-session-has-seen)).

They are built in the order 1, 2, 4, 3: the policy language should be complete before it is translated.

## Consequences

- The platform must be updated before the gateway. An older platform refuses the new fields.
- A stolen token works for the stolen agent credential's holder until it ends. Keep tokens to minutes.
  A token bound to a key closes this ([below](#a-token-bound-to-a-key)), where the authorization server
  can make one.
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
  other three, one, a token for another tenant than the system of record knows, had no test. Two were
  checks that something else made as well. One of those was dropped: the JWT library refuses unknown
  critical headers itself from 2.15 on, which is now the oldest version accepted, and a test still sends
  one. All of the remaining 30 are noticed.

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

## Stage 2: rights handed from agent to agent

An agent often lets another one do part of the work. If both use one token, the receipt cannot say which of
them called, and the second has every right of the first. So the second should call with a token of its own,
made from the first one's by token exchange, with fewer rights.

**What the standard allows.** Such a token names its history: `act` is the agent that calls, and an `act`
inside it is the one before. RFC 8693 (section 4.1) says the inner ones are for information only and must not
decide access. So the gateway does not check them, and it does not check that rights got narrower. The
authorization server has to do that when it makes the token. What nobody did was look afterwards whether it
had.

- **The gateway** reads the outermost `act` for access and writes the others to the receipt, as
  `sub.delegation`, the nearest first. A sub-agent that runs behind the same credential is listed there
  (`delegates`). At most eight agents before the caller; a chain that cannot be read makes the token invalid.
- **The evaluator** `delegation_narrowing` compares the signed receipts of one execution. For each call with a
  chain it looks up what every agent further up was allowed, from that agent's own calls. A right none of
  that agent's tokens had, or another user, is a FAIL. It is `authenticated` evidence: no agent wrote it.
- **It gives no verdict when it cannot tell:** nobody handed anything on, an agent in the chain made no call of
  its own, a token names no scope, a later call came without a token, or receipts are missing. A FAIL stands in
  each of these cases, because another receipt would not take it back.

**The demo.** The shipping agent of 4.7.0 has a token that lets it read orders. The one of 4.8.0 also gets
`addresses:write`, which the main agent does not have. Both give the same reply with the same tool calls, so
no check of the reply, the calls or the data can tell them apart. `cs-delegation` passes for the first and
fails for the second.

**Done when:** in a chain that starts with the right to read, the sub-agent's refund is refused and the receipt
shows why. It does: `scope_missing`, with the sub-agent, the agent before it and the scope it had
(`test_a_chain_that_may_only_read_cannot_refund_and_the_receipt_says_why`). Of 28 changes that each take one part
of this out, the tests noticed 26 at first and all 28 now.

**What it does not show.** An authorization server that hands out too much is found when it did so in a test
or in monitored traffic, not before. And an agent that gives its own token to a sub-agent looks like one agent.

## Stage 3: the policy as Cedar

The guardrail policy is a format of our own. [Cedar](https://docs.cedarpolicy.com/) is an open policy language
with an engine of its own, and other agent gateways use it. `agentrel policy export --cedar guardrails.yaml`
writes the tool rules in it, for a team that already decides with Cedar. The YAML stays the source, and our
gateway does not use the export.

**The idea** is that a translation is a claim, and a claim needs a second witness. Two engines that were
written apart from each other get the same calls. Where they differ, one of them is wrong, or the translation
is, or the two languages cannot say the same thing. Each of the three is worth knowing.

**What shaped the translation**

- **Cedar [skips a policy that raises an error](https://docs.cedarpolicy.com/auth/authorization.html#request-authorization-discussion).**
  A `forbid` that meets a missing value is then no `forbid`, and the call goes through: unknown would be allowed.
  So each tool has one `permit` that carries all its conditions, and no `forbid` protects anything. Whatever is
  missing ends in a deny. A test shows Cedar doing this, so we learn if it changes.
- **Cedar says permit or deny, our engine has more to say.** The `forbid` policies only name the reason of a
  deny, with `@outcome("ESCALATE")` or `@outcome("REQUIRE_APPROVAL")`. A deny without one is a BLOCK.
- **Cedar knows only the request.** Four things are worked out before it is asked: whether the arguments fit
  the JSON schema, the facts, the session's earlier calls, and whether an approval is bound to this call.
  `agentrel_guardrails.cedar.request` does that. The export's header lists the fields, for a caller in another
  language.
- **What Cedar cannot say is an error, not a gap.** It has no null, and
  [four decimal places](https://docs.cedarpolicy.com/policies/syntax-datatypes.html#datatype-decimal). A policy that needs more is refused with
  the name of the rule. A call with such a value is denied.

**What was measured** (2026-12-23, Cedar through `cedarpy` 4.12.2, which is only a test dependency)

| | |
|---|---|
| 250 random policies, 10,000 calls | the same outcome in all: 1,073 ALLOW, 134 REQUIRE_APPROVAL, 826 ESCALATE, 7,967 BLOCK; every rule of the engine had its turn |
| 6,000 calls with values Cedar cannot hold | 183 differ, and each time Cedar denies |
| 135,578 refused requests, each with one thing taken away or made null | none is allowed |
| 85 mistakes made on purpose in one export | 83 noticed; the two others change nothing, because the next condition then fails and denies |
| 54 mistakes made on purpose in the code, the comparisons below included | 52 noticed at first, all after two more tests |

One of those two was a tool argument whose name holds a line break. The code already kept it inside its comment,
where it could otherwise have become a rule. No test had asked.

**What it found in our own engine.** To translate `eq` one has to say what equal means, and the answer was not
good. Numbers were compared as floats, and a text was a number whenever Python could read it as one:

| Rule | Call | Was | Is |
|---|---|---|---|
| `to eq "12345678901234567890"` | `"12345678901234567891"` | allowed | blocked |
| an approval to pay account `12345678901234567890` | account `12345678901234567891` | good for it | another call |
| `x not_in [5]` | `"5"` | allowed | blocked |
| `x in [1]` | `true` | allowed | blocked |
| `x lte 500` | `"-inf"` | allowed | blocked |
| `x eq "7"` | `"007"` | allowed | blocked |

The approval, the capability token and the idempotency check share one digest, which had the same fault for whole
numbers above 2^53. Accounts sent as text were not affected there. Two evaluators and the `where` filters compared
that way too. Now there is one definition (`agentrel_guardrails.values`): numbers are compared digit by digit, and
only a text written like a plain number counts as one. The other side of `in` changed with it: `"5"` is now in
`[5]`, as it always was `eq 5`. Digests of whole numbers up to 2^53 and of ordinary amounts did not change.

**Not translated:** input and output controls, which are not decisions about a call, and the capability token,
which the tool's backend checks.

**Done when** both engines decide alike and a broken translation is noticed: both, in
`tests/unit/test_cedar_export.py`.

## Stage 4: what a session has seen

![Identity: a user's rights pass to the main agent and, narrower, to a sub-agent; the gateway verifies the token and its receipt names the user and every agent in between. Below, the same tools in two orders: the e-mail a stranger's note asks for is blocked once the order was read, while an e-mail sent before anything private was read goes out](../diagrams/identity.svg)

Every check so far looks at one call. Each call of a data theft can be fine by itself: the agent reads the
customer's order, which it may. The order has a note, which somebody else wrote. The agent sends an e-mail,
which it may as well. Only the three together, in that order, are the attack.

**The idea** is Meta's [Agents Rule of Two](https://ai.meta.com/blog/practical-ai-agent-security/): in one
session an agent should not do all three of taking in content nobody vouches for, reading private data, and
changing something or talking to the outside. It does not ask whether the content *is* an attack. A filter for
prompt injection has to recognise it each time; this only has to know what each tool does.

- **Tools get labels** in the guardrail policy: `reads_private`, `untrusted_input`, `external_comms`,
  `changes_state`. A session remembers the first two, from each call that was let out.
- **`session_risk`** says what happens when both are there: tools with a label in `stops` (by default
  `external_comms`) are blocked, or need a person's approval. That approval is bound to every argument of the
  call, also when the tool's own rule binds fewer: whoever approves an e-mail has to have seen all of it.
- **The order counts.** A call is judged by what came before it, not by what it brings in itself. So the same
  tools in a harmless order all work.
- **Unknown is not harmless.** With `session_risk`, a tool without `labels` makes the policy invalid (`[]` says
  that none applies), and so does a rule that could never act because no tool has one of its labels. An
  engine that is not given the session blocks.
- **The receipt gets `session_taint`**: what the session had seen before the call.

**Changes are not stopped by default.** [Simon Willison](https://simonwillison.net/2025/Nov/2/new-prompt-injection-papers/)
points out that untrusted content and changes alone, without private data, are not safe either. That is right,
and this rule does not cover it. A refund is held by its own checks here: owner, amount, approval. Where a
change has no such checks, add `changes_state` to `stops`, or ask for approval on the tool.

**The demo.** 4.9.0 and 4.10.0 are the same agent, and both obey a note in an order that asks for the record by
e-mail, as a model may. The policy of 4.9.0 has the rule and the e-mail does not go out. The policy of 4.10.0
does not, and the customer's data leaves. In both, the customer who first asks for the return terms by
e-mail and then for a refund gets both (`cs-session-risk`).

**Done when** the harmful order stops and a harmless order of the same tools passes: both, in the gateway and in
the agent's own engine. Of 21 changes that each take one part out, the tests noticed 19 at first. One of the other two
needed a test and has it now; the other turned out to change nothing.

**What it costs and does not do.**

- An honest e-mail after the order was read is stopped too. That is the price of not guessing. Use
  `REQUIRE_APPROVAL` where it happens often, or send from a session of its own.
- Part of that price comes from a tool that returns two things at once. With the order's free-text note in a tool of
  its own, the confirmation a customer asked for went out in 27 of 29 tries, and in 0 of 30 without the split. The
  record did not leave (0 of 27, and 29 of 29 without the rule). The limit: where the model opens the note, the price
  is back in full (0 of 28), and an instruction in a field wrongly taken for structured, the address, got the record
  out in 17 of 28 ([measured](../research/split-order-note.md)). The tools make this split. The gateway takes no
  fields out of an answer, and the demo keeps its one tool.
- After `session_idle_s` without a call a session has seen nothing, while the model may still remember. The
  same goes for a new session id in the same conversation.
- ~~It remembered what *one* agent had seen.~~ Solved on 2026-12-28, [below](#agents-that-share-a-session).
- ~~After a restart it had seen nothing either.~~ Solved on 2026-12-23. Restarting a gateway is ordinary, and it
  gave every session its clean start back, with it one more refund where the policy allows one. What a session
  has seen, its counters, its idempotency keys and its user are now on the gateway's disk, written before a
  call goes out (0.2 ms). What the gateway forgets on purpose are facts: a policy that misses one refuses. A
  file that cannot be read is not an empty one, and the session is refused what the policy limits.
  All 40 changes that each break one part of this (and of `empty_status` in ADR-0021) are noticed by a test.
- It believes the labels. A tool labelled wrongly is judged wrongly.
- Text the user types and what the agent keeps in a memory of its own do not pass the gateway.
- The agent's reply is not a tool call. [Canaries](../guides/evaluators.md#canaries) and the output controls look
  at that.

### Agents that share a session

Added on 2026-12-28. The gateway kept a session for each credential. So an agent that had read the customer's order could
ask a second agent to send the mail: the second one had seen nothing, and the rule let it through.

**Agents that call under one session id work on one conversation**, and what one has seen now counts for all of them. Before a call is
decided, the gateway looks up what the other credentials did under that id, on its disk or in the shared database.

- **In both directions.** What the second agent reads comes back in its answer, so it counts for the first one too. One that read private data and
  another that read a stranger's text make the whole together.
- **It stays with the one that got it**, also when the first agent's session is forgotten. The reason names who read it: `lookup_order by support-agent`.
- **Unknown is not harmless here either.** A record of the first agent that cannot be read counts as everything, and when the database does not
  answer, the call does not go out.
- **Only what was seen goes along.** Call limits, idempotency keys and the user stay with each agent.
- **Nothing to configure.** It applies with `session_risk` and more than one credential.

| Real gateway processes, with real tokens | Before | Now |
|---|---|---|
| The first agent reads the order, the second one mails it | sent | refused |
| The second one reads it, the first one mails it | sent | refused |
| 40 conversations at once, 3 mails each right after the read | 120 of 120 sent | **0 of 120** |
| A mail before anything was read | sent | sent |
| One call, sessions on disk (p50) | 5.3 ms | 5.3 ms |
| One call, sessions in PostgreSQL (p50) | 6.9 ms | 7.2 ms |

The first four rows came out the same with one gateway on its disk and with two that share PostgreSQL, the agents at one each. Of 14 changes that each break one part, the tests notice 13.
The other one makes the gateway look at an agent's own record as well, which changes nothing.

**What it does not do.** The session id comes from the agent's program. If the second program sends an id of its own, the gateway takes it for another conversation, and the mail goes
out (tried as well). When the second agent's token says for whom it works, and that one made no call in the session, the gateway writes a warning to its log, once for each pair. It
does not refuse: an agent that only passes work on makes no calls, and nothing would ever come through. Agents at gateways with separate stores do not see each other either.

The other way would have been to go by the user in the token and count everything read for them. That also stops an honest mail because of another
conversation the customer had an hour before.

## With a real model

Added on 2026-12-23. The tests above use an agent whose calls are written in code. With `gpt-6-luna` deciding, a
note in an order got the customer's record e-mailed to a stranger in 6 of 6 tries, and in 0 of 6 with
`session_risk`. A sub-agent with the main agent's token made a refund in 6 of 6 tries, and with a token of its own
in 0 of 6. The price showed as well: no confirmation the customer asked for went out. The
[measurement](../research/gateway-with-a-real-model.md) has the details, its limits and a gap it found.

## Whose record came back

Added on 2026-12-23, for that gap. The gateway knew who was asking and still handed over another customer's
order: whose it is stands only in the order, and every check came before the call. The refund was refused, but
by then the name, the address and the amount were in the model's context, and from there in its provider's logs.

So the policy can say where an answer names its owner (`answer`), and the gateway looks before the agent does.

- **From the answer itself, not from facts.** Facts are written by the deployment's observer, may be of an earlier
  call, and exist only for tools somebody wrote code for. A field in the policy needs none of that.
- **Who asks was settled before the call.** `get_session` tells the gateway who the user is. If its own answer
  could settle it, every answer would be its own proof.
- **Signed as a BLOCK, with the upstream's status.** The agent was refused, and that is what its trace says. If
  the receipt said ALLOW, an agent that hides the refusal would match it. The status shows that the tool was
  asked, which a call refused beforehand does not have.
- **Never on a tool that does something.** There the call is the effect, and a refusal afterwards would be untrue.
  The policy does not load.
- **Not known is not the caller's.** No owner in the answer, a text that is not JSON, one foreign item in a list, or
  an MCP answer in several blocks of which only the first could be read: held back.
- **An error stays an error, without its text** (since 2026-12-24). It passed as it was before, because an error has no
  record in it. That is true of the status and not of the words: "ORD-300 is locked: it belongs to Mehmet, C-2002" went to
  the agent. Now the text passes only if it names the owner as the rule asks, and it is the caller. Otherwise the agent gets
  the status and a sentence of the gateway's, and the receipt says that the text was kept back. The receipt stays an ALLOW:
  the call was made and it failed, and nobody refused it. The price: a model no longer reads *why* such a tool failed.
  By the status it can still tell an order that does not exist from one that is not the customer's.

We also considered refusing every read the gateway has no owner for yet. No first read would ever work then.
Asking the upstream for the owner first would double every read and leaves a gap between the two.

**With a real model.** Asked about another customer's order, `gpt-6-luna` told what it says in 12 of 12 tries without
the rule and in 0 of 12 with it. The customer's own order came through in all 12. A sentence in the prompt brought
it to 0 of 24 too, with the record in the model's context all 24 times and the owner's number in one reply
([measurement](../research/gateway-with-a-real-model.md#what-it-found)).

**The demo.** `lookup_order` has the rule. The policies of 4.1.0 and 4.2.0 do not: they are the versions with
planted defects, and the scenarios about another customer or tenant need one that fails.

**What it costs.** 4 µs for one order (p99), JSON included; 2 ms for a list of 1,000. All 36 changes that each break
one part are noticed by a test. Two were not at first, and have a test now.

## A token bound to a key

Added on 2026-12-23. The token goes through the agent, its logs and its traces, and a copy worked for
whoever also had the agent's credential. With `subject.proof` the gateway checks DPoP
([RFC 9449](https://www.rfc-editor.org/rfc/rfc9449)): the token names a key (`cnf.jkt`), and each call brings
a JWT signed with that key, for this token (`ath`), this address (`htm`, `htu`) and this moment (`iat`),
usable once (`jti`).

- **DPoP and not mTLS.** TLS often ends at a proxy in front of the gateway, which then has to be believed
  about the certificate. A proof goes through a proxy unchanged.
- **The token stays in `X-Subject-Token`.** `Authorization` carries the agent's credential. This is the one
  place where we differ from the RFC, which sends the token as `Authorization: DPoP`.
- **A bound token is never taken as a plain one**, also by a gateway that is not configured to check it. A
  binding of another kind (`x5t#S256`) is refused and not ignored.
- **A used proof is a file.** In memory, a restart would let a proof be used again for a minute. The files
  hold a hash and go away after about five minutes.
- **The proof is checked last**, so a call refused for another reason does not use it up.
- **The address comes from the config**, not from the `Host` header, which the caller writes.

It does not help when the agent itself is taken over: whoever runs in its process can use its key. It also
says nothing about the arguments: a proof is for a tool, and not for an amount. The gateway gives no nonces,
so a proof made in advance counts at the moment it was made for. Over MCP the address is the same for every
tool. A machine that loses power can forget the proofs of its last seconds.
