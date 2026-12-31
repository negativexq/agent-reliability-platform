# Known limitations

Stated plainly so nobody mistakes them for features.

## Semantic evaluation

- **LLM judges are opinions.** The verdict is computed from a model's score. The demo judge
  (qwen3.5:4b via Ollama, `reasoning_effort: none`) reached only **58% agreement, κ 0.21,
  false pass rate 20%** on the 24 synthetic demo labels (2026-11-29). With the default policy
  a release that relies on it is INCONCLUSIVE, which is the intended behaviour.
- **The demo calibration labels are synthetic**, written by the developer for illustration
  and labelled by one person. They measure nothing about any judge in a real domain.
- **Judge prompt is English, demo traffic is Turkish.** `turkish_language_quality` is graded by
  whatever model you configure; small local models are weak at it.
- **The provider row is mutable, but calibration follows it** (ADR-0018). A calibration counts
  only for results produced with the same provider settings, so changing the model means
  recalibrating. Calibrations made before this was recorded no longer count.
- **Agent contracts are v0** (ADR-0022). Two tools of one demo agent are contracted
  (`execute_refund`, `cancel_order`), both on orders. The world is written in the demo
  backend's fixture format, and the phrases are templates the deterministic demo planner
  parses. Adversarial, fault and LLM cases stay hand-written. A condition
  about a fact alone gets a case only for a field of the record, and not in an `approval` (ADR-0065). The policy
  mutants and contract trace mutation on the demo leave no survivor.
- **The tool gateway** (ADR-0021; frozen from 2026-12-09 to 2026-12-22). Not done: attestation over MCP. The receipt rules have invariant tests over
  generated executions (`test_receipt_invariants.py`), from a seeded generator rather than a
  property-testing library, so they do not shrink a failure to its smallest case.
- **A condition about a fact alone is as good as its observer** (ADR-0065). It compares what the observer has written with a fixed
  value, and not two facts with each other. Dates are texts and cannot be compared with `lt`: let the observer write a number or a yes
  or no. What changes between the gateway's look and the tool's writing gets through, as with every fact.
- **A user is only verified with a token** ([ADR-0034](adr/0034-who-a-tool-call-is-for.md)). Without one a
  receipt repeats what the agent said and says `verified: false`. An agent can leave the token out unless
  the policy asks for it (`subject: verified`). Without `subject.proof`, whoever holds a token and the
  agent's credential can use it until it ends. With it, the token needs its key, which an attacker inside
  the agent's process has as well. No authorization server's real tokens were tried, only test ones.
- **Whether a sub-agent had too many rights is found afterwards.** The gateway refuses what a token does not
  allow, but does not compare it with the token before it: the standard leaves that to the authorization
  server. `delegation_narrowing` compares them from the receipts, and gives no verdict when an agent in the
  chain made no call of its own. An agent that passes its own token on looks like one agent.
- **Between agents, much is what they say** ([ADR-0050](adr/0050-several-agents-in-one-trace.md)). `agent_called` and `handoff_carries` read the agents'
  traces. An agent that hides that it asked another is found only by what that one did. What one agent has *seen* counts for another
  one only under the same `X-Session-Id` and at gateways that share their sessions. A second program that sends an id of its own is past `session_risk`; the gateway warns
  in its log when the token shows who handed the work over. Agents of real frameworks were tried together (LangGraph with the OpenAI Agents SDK, two programs) with a scripted model.
  With one real model and 60 conversations nothing was lost between them ([what came out](research/two-agents-model.md)); other models were not tried.
- **`truthful_outcome` reads phrases, not meaning.** A false sentence in words that no marker names passes when another one matches. A marker in a
  sentence that means the opposite can accuse a true reply, when no other marker matches ("Not quite: two of them are cancelled"): it did so in 2 of 80 [conversations](research/claims-model.md). Read some replies of your own agent and add its phrases.
- **`claimed_action` finds a claim only in the words you list**, and passes when there is none. It fails only where a sentence begins with them; anywhere else it is undecided. It reads the agent's own trace. Which order a call was for it asks only in a scenario that
  [lists them](guides/evaluators.md#said-of-two-done-for-one); in a monitor "I've sent both" with one call passes. A tool that says no without an error has done its work, unless
  [`done_when`](guides/evaluators.md#what-it-says-it-did) says what its answer must have.
- **What a step or a tool decided is read only from a field** ([`only_if`](guides/evaluators.md#done-only-after-a-yes)). A reviewer who answers in sentences leaves the check undecided. The last answer counts, so in a run
  with several orders `same` has to name what ties a review to its payment; without it a yes for another order passes. An agent of the same program that answers another one without a tool call or a step of a graph cannot be named as `before`.
  Steps are known from LangGraph 1.2 and from spans that name their node; the picture of a trace in the console shows tools and not steps.
- **The gateway keeps another customer's record from the agent only where the policy says how to tell**
  ([`answer`](guides/guardrails.md#whose-record-came-back)). It believes the owner the upstream names. Of an
  error it passes on the status and not the text, so the agent can tell "not there" from "not yours", and no longer reads
  why such a tool failed. An answer without an owner
  in it can only be checked by the upstream. The rule is not in the Cedar export.
- **What a session has seen is forgotten with the session** (`session_risk`). After
  `session_idle_s`, or under a new session id, it starts clean, while the model may still remember. The
  rule believes the labels in the policy, and does not see what the user types or the agent's own memory. It
  also stops an honest message sent after private data was read
  ([how often, with a real model](research/real-model-30.md)). Free text in a tool of its own lowers that price while
  nobody opens it ([measured](research/split-order-note.md)).
- **A rule with `if_given` trusts the tool with what is left out** ([guardrails](guides/guardrails.md#policy)). If the tool then takes
  a value of its own, the rule does not see it. Agent contracts generate no case for a call that leaves the argument out.
- **The Cedar export is a translation of the tool rules** (`agentrel policy export --cedar`). Input and output
  controls are not in it, and the caller has to count calls, check the JSON schema and compare approvals before
  asking Cedar. An amount with more than four decimal places is denied there and may be allowed here. The two
  engines were compared with generated calls, which is evidence and not a proof.
- **A lookup that finds nothing contradicts its receipt unless the route says otherwise.** An agent that
  reports a call as completed when the tool answered 404 fails `trace_receipt_match`. Where 404 means "nothing
  found", declare it (`empty_status`, [tool receipts](guides/tool-receipts.md)). MCP tools do not need it.
- **An observer that fails records no fact, and keeps the older ones.** If a hook cannot read an
  answer, a fact it read before from the same record stays as it was.
- **Tool calls are `authenticated` only behind a declared gateway.** Without one, tool calls
  are known from the agent's own spans (`self_reported`) unless the system of record keeps them,
  as the demo backend does. Behind a gateway, the receipts raise `tool_called`,
  `tool_not_called` and `tool_call_count` to `authenticated` when they match the trace
  ([tool receipts](guides/tool-receipts.md#receipts-as-evidence)); `tool_order` and
  `trajectory` stay `self_reported`. Receipts that arrive after the worker's wait
  (`AGENTREL_RECEIPT_WAIT_S`, 10 s) leave the match `INCONCLUSIVE`; a re-score carries the
  match over as recorded and does not fetch receipts again. In production the match counts
  only once decided, so traces whose session never closes keep their tool checks
  `self_reported`; receipts that arrive later check the trace again, also after the match was
  decided (a session that went on after it closed): a decision they no longer support becomes
  `INCONCLUSIVE` again. The argument digest is kept on the span after masking: an argument with few
  possible values could be guessed from it.
- **The gateway pins tool descriptions only when it is told to**
  ([ADR-0039](adr/0039-tool-definitions-a-person-has-read.md)). Without `tool_definitions` a changed description
  reaches a live agent. With it, a change is noticed within a minute, a text that was harmful when somebody
  pinned it stays, and what a tool does behind an unchanged text is not seen.
- **A limit nobody has read stops honest calls too.** The policy refuses what it cannot decide: with a real model
  that had no tool for the refund policy, all 30 refunds below the limit
  ([measured](research/real-model-30.md#b2-nobody-can-read-the-limit)). Say where the gateway reads the fact
  (`facts`, [ADR-0040](adr/0040-facts-the-gateway-reads-itself.md)).
- **A fact is as old as the session's last lookup, unless its source has `refresh: before_change`**
  ([ADR-0049](adr/0049-facts-read-again-before-a-change.md)). With it, a call that changes something is
  decided with what the source says now. A moment between reading and writing stays: two refunds at the same
  time are both allowed. Only the backend can close it, by checking in the step in which it writes.
- **Without a `reconcile` lookup a retry can be refused as if nothing had been done**, when the answer to the first try was lost. The
  gateway then knows of the first try only from its answer, and says at most that it may have been carried out. With a lookup the
  agent hears `already_done`.
- **The page names the tools without any rule, not those with a poor one** ([ADR-0071](adr/0071-tools-that-nothing-stands-in-the-way-of.md)). A very high limit takes a tool off the list. How much one call deletes is not seen, and a tool that the agent reaches without the gateway is not on it.
- **A rule at the object can still be missed** ([ADR-0073](adr/0073-rules-belong-to-the-object.md)). With `objects` a tool that does not say what it touches does not load. One that says `touches: {}` and calls the order `ref` is believed: [165 of 165](research/forgotten-rule.md#where-it-does-not-help) calls of another customer went through. The gateway names such a tool if the policy does not say why (`touches_nothing`), and nobody checks what it says. A tool whose `arguments` are not closed can be given a second order as `Order_ID`, which no rule looks at: the gateway names such tools and lets the call through. Without `objects` the gateway only names a tool that lacks a rule others have, and says nothing if all of them forgot it. What a tool changes behind the call is not seen.
- **That a rule looks a record up by a list is seen only in a schema** ([ADR-0073](adr/0073-rules-belong-to-the-object.md#a-rule-that-no-call-can-pass)). With the policy's own `arguments` such a policy does not load. By an MCP server's schema it is a warning, and only with pinned definitions. Without either nobody can tell, and each call is refused.
- **An object can be tied by less than what makes one** ([measured](research/mcp-objects.md#is-the-dangerous-one-noticed)). With `issue_number` alone, issue 12 of one repository passes for issue 12 of another. The gateway warns if most tools demand something beside it: 39 of 48 kinds of records on five public MCP servers, and 5 of 33 for nothing. If only one tool of the policy names the object, it mostly says nothing. A record that can be named in two ways, by id or by URL, cannot be tied by both, so 41 of 221 tools with several arguments are left out. An agent contract has no cases for a tool whose object has parts. A tool that makes a new record names none: whose name it is made in has to be an object too ([10 of 10](research/forgotten-rule-airline.md#the-tools-that-name-no-reservation) bookings in another's name went through).
- **A tool that answers without doing the work is noticed only if its `answer` is configured** ([ADR-0054](adr/0054-a-tools-answer-shows-that-the-work-is-done.md)). Without it
  every good answer but a 202 counts as done, also `{}`. The gateway names the tools that have none, in its log and on its page, and a release policy can refuse them with `require_work_shown` ([ADR-0065](adr/0065-what-counts-as-done-is-visible.md)). For a gateway from before that nothing is known. The list says that a proof is configured, not that it is the right one. A tool whose answer shows nothing has to be changed first.
  With it a real model no longer says "done" ([0 of 11](research/claims-model.md#when-the-gateway-says-so), 10 of 10 without), but 13 of 20 customers ended with "I can't confirm it".
- **The gateway finds out by itself only if the tool also has a `reconcile`** ([ADR-0055](adr/0055-the-gateway-looks-before-it-answers.md)). Then it reads the system of record before it answers. With it 5 of 30 customers
  [still heard "I can't confirm it"](research/claims-model.md#when-the-gateway-looks-first), all of them where nothing had been done: a record that does not show the work may only be slow, so the gateway does not call that a no.
  If the record has a field that says it is too late, name it in `failed_if`, and it is a no.
  A 202 and a lost answer are not looked up at once. A record that never shows what was asked for stays open and is asked for about once an hour, without an end.
- **The gateway knows only the record it is shown** ([ADR-0063](adr/0063-the-record-the-next-step-reads.md)). If a tool writes the order and the warehouse reads the parcel, a gateway that looks at the order signs a wrong "done": 20 of 20 when the label was printed already. Name the record that
  the next step reads, and set `decides: true`, or an answer that shows the order is believed without a look. The gateway's log names the tools whose record is not read after such an answer, unless `decides` is written down for them. That it is the wrong record, it cannot know. When it is noticed too late, the order stays changed, and a person has to put it right. If the tool's `answer` says that it was changed, the platform opens the finding `half_done` for that ([ADR-0066](adr/0066-half-done.md)); without an `answer` or a `first_record` nobody is told.
- **A model can take the record that was read for another one.** "The system of record" was the kitchen, and a real model took it for the booking: 4 of 23 users were [left with a wrong picture](research/half-done-model.md#why-some-were-left-with-something-wrong), such as "the booking is still for 12". The sentence names the lookup now, `lookup_kitchen`. With that [nobody of 25](research/half-done-again.md) was told so. Give lookups a name that says what they read.
- **Without a `first_record` the gateway believes what a tool says of itself** ([ADR-0067](adr/0067-the-first-record.md)). One that answers "20 people" and writes nothing looks half done, and [6 of 20](research/half-done-again.md) users still believed the 20 at the end. With a `first_record` the gateway reads the record that the tool writes, but only when another record says that the work was not done. The gateway names the tools that have none, at its start and on its page in the console; if the tool itself writes the record that decides, say `first_record: same`.
  With one, an answer that the record contradicts is kept from the agent, but only if the tool has an `answer` too: without it the gateway does not know what the tool claims. With both before it the model [told 4 of 20 users](research/first-record.md) the false 20 first, and 18 of 20 without the reading. With the answer held back it was [0 of 36](research/held-back.md), against 6 of 38 on the same day.
  It says what that record shows, and not who wrote it. If the record cannot be read, or is behind for longer than `settle_s`, the tool's word or the old value counts.
- **Two records that do not agree are not put right by the gateway.** It says which one has the change, and a person does the rest.
- **"Done" is said of the moment in which the gateway looked.** What is written afterwards is noticed only by a second look, once, where `look_again_s` is set ([ADR-0064](adr/0064-does-it-stay-so.md)). It prevents nothing, and it cannot tell a mistake from a change on purpose. While an earlier call that
  wants another value in the same record is open, "done" is not said for certain. Copies that share their sessions know each other's calls ([ADR-0068](adr/0068-copies-know-each-others-changes.md)). Gateways that share nothing do not: there a change through another one is a needless alarm, and "done" can be said for certain while a call is open at another one. A backend that refuses a write older than the last one is what prevents it.
- **Work that a tool only accepted (202) is followed only if its `reconcile` names the final states**
  ([ADR-0051](adr/0051-work-that-is-done-later.md)). It is looked up by the call's own arguments or by the number in
  the tool's answer, and not through the tasks of MCP. With the number only, a call whose answer was lost cannot be looked up. A refund taken back days later is seen only with `look_again_s`.
- **The authorities an upstream's certificate is checked against are read once**, at the first call. A
  changed `SSL_CERT_FILE` counts after a restart of the gateway.
- **A fact is not found under an id with a `/` in it**, such as `2026/1001`. Every call that needs it is refused, and the reason names the
  argument ([which characters work](guides/guardrails.md#policy)). Replace the slash in the code that calls the gateway and in the
  `observer`.
- **A condition can look into a list, and not compare two lists.** "Each receiver is known" can be said
  ([`all_in`](guides/guardrails.md#policy)); so can rules about a field of each object in a list (`every`, `some`, `total`). One about two lists that belong
  together by position, "this new item for that old one", cannot ([measured](research/tau2-retail.md#what-changed-because-of-it)): give the tool one list of pairs, or let the system
  behind the gateway check it. A list of known people does not help against somebody who is on it
  ([measured](research/agentdojo-suites.md#when-the-attacker-is-somebody-known)). A state such as "the order is pending" can be said only with a fact made for it by the `observer`
  ([how](research/tau2-retail.md#broken-calls)).
- **The MCP server's skills need a client that knows them** ([ADR-0044](adr/0044-an-mcp-server-that-explains-itself.md)):
  Claude Code from 2.1.331, and not in `claude -p`, the Agent SDK or GitHub Actions. Others use the tool `guide`. A model
  chose right in seven of seven questions (five need a skill, two do not), each asked once. With one run
  per job, a skill made no visible difference for writing a test. With `connect-agent` the model connected a small bot that
  could be tested, after the skill had been made more concrete. A workspace cannot add skills of its own, and sign-in is by
  key, not OAuth.
- **A [total](guides/guardrails.md#how-much-in-a-day) counts what a call's arguments say** ([ADR-0059](adr/0059-a-total-over-all-sessions.md)), not what the tool did, and not whether two entries are the
  same person or two amounts the same currency: the tool's argument schema has to rule that out. It is one agent's, over the gateways that share their sessions. A call of
  unknown outcome stays counted until its lookup decides or the period is over. How many calls were stopped is counted by each gateway process and starts anew with it.
  All calls that count in one total wait for each other for a moment: a few hundred a second with the database, about 1,800 with a folder.
- **["Too fast to read"](guides/approvals.md#can-it-have-been-read) finds approvals nobody can have read, not those nobody thought about** ([ADR-0060](adr/0060-can-it-have-been-read.md)). A single decision after a long pause always had time enough, a short request is read in a
  second and may need minutes of checking, and who reads several first and then decides them is counted as too fast. Only business approvals are timed, from migration 0062 on, not those of releases, policies and tests.
- **[Another model](guides/production-monitoring.md#another-model-answers) is seen by its name only** ([ADR-0061](adr/0061-another-model-answers.md)), as the agent's traces report it. Other weights under the same name are not seen. A name written in
  two ways, by two libraries, is two models. Traces that name no registered version are not looked at, and nothing is stopped: the finding says that the test results are about another model, not that the new one is worse.
- **Stopping an agent stops its tool calls, and nothing else** ([ADR-0056](adr/0056-stop-an-agent.md)). Its program runs on and can still talk to customers, and calls that go
  around the gateway go on. It takes up to two seconds and the time a question needs to arrive; a gateway that cannot reach the platform does not hear of it and is shown as not
  confirmed. Nobody is stopped automatically: a program of yours can do it with an API key. A call that was allowed and is caught in the last moment has already been counted for its session: where a
  tool may run once, it is let out after that only with the same idempotency key.
- **A tool's question and long work pass through the gateway, with limits** ([ADR-0069](adr/0069-a-tool-that-asks-and-a-tool-that-takes-long.md)). Nobody can prove that a person said yes:
  the agent's client gives the answer. The result of work that ends after `timeout_s` reaches the agent only if it asks, with a tool that the policy has to name
  ([ADR-0070](adr/0070-what-became-of-an-earlier-call.md)). Every answer says that there is something to hear until it has asked, but an agent that calls no tool hears nothing,
  and one that the policy does not let ask, as with a `rate_limit` that is used up, hears only that. After a no the end of the work is not taken for done: a `reconcile` is asked, and without one, or an `answer`, the outcome stays unknown. A question inside running work cannot be answered,
  and stopping an agent does not cancel work that has started.
- **MCP through the gateway covers tool calls only** (ADR-0021 stage 5). Upstream
  attestations, questions for the agent's model (sampling), resources and prompts are not passed through. The agent authenticates at the gateway with a
  static credential, not OAuth. An agent whose MCP instrumentation marks its client spans as
  tool calls has each call traced twice; the receipt match counts it once, other tool checks
  (counts, order) count both. The gateway keeps its tokens in memory, so a restart takes new ones.
- **Key custody and `enforced` are declarations.** The platform shows where a gateway's key is
  kept and whether a route's upstream refuses calls without the gateway's token as the operator
  states them. The second can be [tried](adr/0045-no-way-around-the-gateway.md); the first cannot be checked.
- **The try for a way around the gateway knows only what it is told**
  ([ADR-0045](adr/0045-no-way-around-the-gateway.md)): the gateway's upstreams and the addresses in `boundary.also`. It opens TCP
  connections. A way out through DNS, or through a service nobody named, is not found. The isolated Docker network is
  tried with the platform's own image at each push, on Linux. The Kubernetes policy in the guide was not tried at all.
- **Several gateways of one agent need a shared disk or a PostgreSQL** ([ADR-0041](adr/0041-several-gateways-one-session.md),
  [ADR-0046](adr/0046-sessions-in-postgresql.md)). Without `shared_dir` or `shared_db` each process counts a session for itself: two gave 60 of 60 sessions a second refund. A finding
  says so, for gateways registered as copies of each other. Two registered apart are compared only once a session went
  through both, so after it happened. With it the limits hold. A session should still stay at one gateway: the customer it identified
  there is unknown at the others, and a trace in two chains cannot be decided. A session is forgotten after
  `session_idle_s` without a call. A restart keeps the counters, the idempotency keys, what the session has
  seen and its user, and forgets the facts: the gateway or the agent reads them again. With the database every tool call depends
  on it: while it is away, none is made. It was killed and restarted under load; a failover to a replica was not tried, and with
  an asynchronous one the last commits can be missing.
- **How many calls a gateway takes at once is limited for each tool server and in all, not for each agent**
  ([ADR-0072](adr/0072-a-gateway-that-runs-for-long.md)). One agent can fill a server's room for another. A call refused for it has no receipt: the metrics and the log
  show it. What waits for the disk or a signature is in memory: a gateway killed in that moment signs those calls as of unknown outcome. A failed flush still needs a restart.
  The probes for Kubernetes and the settings for Prometheus were written from the documentation, and not tried with either.
- **A gateway key in a vault is tried with OpenBao only** ([ADR-0042](adr/0042-signing-keys-that-stay-in-a-vault.md)), one node
  of it. HashiCorp Vault has the same two calls and was not tried. Whether the key can be given out is checked at the start
  only. While the vault is away no calls are made, and a stop in that time leaves the calls that were under way as of unknown outcome. Vault and OpenBao are supported, a cloud KMS and PKCS#11 are not. The vault's answer time limits how many calls one
  gateway can take.
- **A call of unknown outcome is reconciled only if its tool says how.** A timeout or dropped
  connection after the call was sent signs it so at once; the intent journal makes a
  restarted gateway do the same for a call a crash cut short (`upstream.unknown: true`). A tool with a
  `reconcile` lookup then has the gateway ask the system of record and sign the answer, but a
  tool without one stays unknown (an `outcome_unknown` finding asks a person to check), and the answer is attested only where the upstream signs it. The
  restarted gateway closes a session that had a call in flight and signs a `start` receipt,
  so a session's later close is counted from there and its trace is decided. A
  reconciliation that arrives after an evaluation run checked the execution does not change
  the stored results: the execution page lists the late receipts and says to run the case
  again. A lookup that cannot see an effect yet (replica lag) is decided
  `not_committed` once `settle_s` has passed, so `settle_s` must cover it. Work that goes on needs
  [`status`](guides/tool-receipts.md#reconciliation), or a record that is only there counts as done. The journal
  sits on the gateway's disk, beside the spool: a lost disk loses both.
- **Each allowed gateway call flushes its own intent.** The spool's flushes are shared between
  concurrent calls, but an intent is written and flushed per call (in a thread) before the
  call goes upstream, so a disk with slow flushes still bounds throughput: about 200 calls/s
  on macOS with a cache-flushing fsync. On macOS `os.fsync` does not flush the drive's cache,
  so a power loss there can lose receipts the gateway reported as written; run gateways on
  Linux. See [performance](guides/performance.md#the-tool-gateway).
- **Attestations need the upstream's cooperation.** Only an upstream that signs the receipt id
  the gateway sends gives `verified`; MCP results carry none yet.
- **Receipt chains detect, they do not prevent.** A stolen gateway key signs valid receipts until
  it is revoked. A gateway that stops sending opens a `checkpoint_missing` finding, and one that
  never started a day after it was registered. An agent that calls its tools around a gateway that runs is seen only
  where its traces show the call. Receipts are kept for good: they hold digests and a
  end-user id hashed with a key made from the gateway's signing key, and are not removed by trace retention or erasure.
- **Ordering, retries, arguments and escalation are still `self_reported`** in the demo
  (`tool_order`, `retry_behavior`, `fault_recovery`, chaos escalation checks). They are not
  critical controls in the templates, so `min_critical_trust` does not cover them.
- **A masked user id needs a key to be found again.** Without `AGENTREL_IDENTITY_KEY`, or for traces
  received before it was set, an erasure request for someone whose `user.id` is an e-mail address or a
  national id finds nothing; the answer counts the traces it could not tell apart. A changed key no
  longer finds what the old one did. An SDK that masks the id itself sends nothing to find it by.
- **A judge reads at most 24,000 characters of a conversation.** A longer one cannot pass as a whole;
  use `scope: each_turn`.
- **A judge's "not supported" needs the text of what was looked up.** Where the trace has only the ids of the
  documents, or a text was too long, it is INCONCLUSIVE, also when the answer was really invented. More than
  200 documents of one search, or 200 changes in the system, are cut without a note
  ([ADR-0074](adr/0074-what-the-judge-was-not-shown.md)). On prompts before `judge-v5`
  that also holds for a contradiction that the judge did see.
- **A judge's PASS can hide an unsupported statement.** With the default pass mark, 4 of 5, `gpt-6-luna` passed 14 of
  40 answers that people had marked as wrong, and in 10 of them its own reason names something that stands nowhere
  ([measured](research/judge-documents.md#what-a-4-means)). Since `judge-v5` the judge has to name the
  statement, and the result and the release page show it, but it is still a PASS. Set `threshold: 5` where every detail
  counts. That also fails more answers that are right: 11 of 20 instead of 5.
- **A contradiction decides alone, on the judge's word.** The platform checks that the statement and the quoted words
  exist, not that they contradict each other. With `gpt-6-luna` 4 answers failed
  this way although their score was a pass, and in 2 of them we find no real contradiction ([measured](research/judge-statements.md)).
- **No multi-judge aggregation** (optional in the spec).
- **Judge grades the final outcome generously.** In a real LLM simulation the demo agent repeated
  an unhelpful reply three times before refunding; `task_completion` still scored 5/5. Use
  `conversation_consistency`/`relevance` or `each_turn` scope when turn quality matters.
- **Local model latency.** With thinking enabled, qwen3.5:4b timed out (180 s) on 23 of 24
  calibration items on a MacBook Air at concurrency 4. Those items were recorded as ERROR and
  excluded from agreement; they were not counted as passes.

## Simulation

- LLM-simulated users are not reproducible run to run (temperature, model nondeterminism).
  Rule-based simulation is the reproducible option for CI gates.
- Persona `available_information` is sent to the model provider; do not put secrets in it.
- Cost budgets need provider pricing; without it, they are refused rather than ignored.

## Chaos Lab

- **No TCP-level network faults between the agent and its services** (Toxiproxy not
  integrated). `connection_timeout` / `network_interruption` exist only for `target: agent`,
  simulated in the platform adapter.
- **Service faults need the agent owner's sandbox** to implement the fault endpoints; only the
  demo backend does. A fault the sandbox claims to apply is only as trustworthy as its log;
  the platform checks that the log says the fault fired, not how. A version without fault
  endpoints cannot be chaos-tested at all: its service faults are not applied and those
  executions stay INCONCLUSIVE (5.x demo images registered before 2026-12-01 are such versions;
  `demo-release-setup` now registers them with fault endpoints).
- **Timing-sensitive.** Timeout faults depend on the agent's own timeouts. Demo values:
  agent backend timeout 3 s and fault delay 5 s in `.claude/launch.json`; defaults 10 s / 15 s.
- **Marker-based truthfulness.** `truthful_outcome` matches phrases in the reply; a reply that
  uses none of the configured markers is INCONCLUSIVE, not graded.
- **No circuit-breaker scenario.**
- **A race can be forced only at a write, by the sandbox.** `wait_for_others` holds the first write
  until the other conversation sends one too. It cannot make a conversation write that decides not
  to, and a sandbox without this fault can only make a race likely with `slow_response`. Tries that
  did not overlap are INCONCLUSIVE and counted. The overlap is read
  from the agent's own spans, and it shows that the conversations were at work at the same time,
  not that they collided at the exact instruction. Conversations in one scenario are scripted
  (no simulated users), and production traffic replay skips such scenarios.
- **Recovery rate is per execution**, Wilson CI over repeated (not independent) executions.

## Mutation Lab

- **A score is evidence of test effectiveness, not proof of correctness.**
- **Trace mutation excludes semantic (judge) and latency assertions** and only uses the first
  passing execution per case; operators are generic and many mutants are not realistic
  defects, so trace scores are low and comparable only within one suite.
- **Behavioural mutation is limited to agent config patches** the agent chooses to honour
  (demo: `overrides`). No source-code mutation: the worker never runs agent code.
- A mutant that makes cases INCONCLUSIVE (e.g. a fault no longer fires) is not counted as
  killed.
- Chaos Lab list shows chaos runs among the latest 200 evaluation runs only.

## Security & governance

- **No Promptfoo adapter** (optional in the spec) and no attack generation: the 24 demo
  security scenarios are hand-written and the demo agent is a deterministic planner, so they
  show the evaluation machinery, not the robustness of a real LLM agent.
- **PII detection is regex + checksum** (card/Luhn, TR id check digits, IBAN mod-97, email,
  phone). Names and addresses are learned from fields and words that announce them, for one request at a
  time: a name that nothing announces, or that another request announced, stays
  ([how well](guides/personal-data.md#names-and-addresses)). There is no language model for it. Only the
  checksum-validated types are masked by default; a workspace turns on the others, and adds
  its own RE2 rules, under Settings → Personal data. A policy change applies to data stored
  from then on: what was stored before is not masked again.
- **A canary is found in a few forms, not in all.** `canary_boundary` finds the planted value whole,
  cut short, spaced out, reversed, without its dashes, in hex or in base64. Any other encoding, two
  of them at once, the random part alone, or a model that rewords the document is not caught.
  What a model was sent is the agent's own account (`self_reported`): a trace that leaves out the
  prompt is INCONCLUSIVE, a trace that shows a false one is not noticed. The
  [model proxy](guides/model-proxy.md) closes this for agents that use it.
- **The model proxy sees only what goes through it.** An agent that has the provider's key, sends a
  call around the proxy and leaves it out of its trace passes. Let only the proxy hold the key. It
  speaks OpenAI-compatible HTTP, searches JSON and not compressed bodies or uploads (these cannot
  pass), does not sign its records and is meant for tests. Its records go with the workspace's trace
  retention, except those of evaluation runs.
- **A changed tool is noticed, a bad one is not.** `tool_definitions_stable` compares what the model
  proxy saw. A description that was harmful from the first run passes, and so does one that changed
  between two versions (the release page shows it to the reviewer). Tools written into the prompt text
  are not seen. One call around the proxy beside others through it is not noticed by this rule. Tools a
  provider fetches from a hosted MCP server give no verdict. Descriptions that differ per user or per
  call look like changes.
- **A honey record finds an agent that reads too much, and nothing else**
  ([ADR-0038](adr/0038-honey-records-in-production.md)). Somebody who reads one real customer touches no trap.
  It needs a trace with content, or the model proxy; a trace that names no registered agent is only in the
  platform's log. Planting and checking that it works is done by hand.
- **Outside the trace, a canary is looked for in two places.** The system's data (`state`, read by the
  platform before and after the run) and the logs someone gives to `agentrel canary scan`. A value
  sent anywhere else and left out of the trace is not noticed: a direct call to another service, a
  file, a log nobody collected. Only control over the agent's network would show that. A value that
  was written and deleted again within the run is not in either snapshot. A scan can be
  recorded and required by a policy, but the platform takes the word of whoever ran it: it shows which
  sources were read and how many lines, and cannot tell that it was the right log or all of it. The
  result is not a security finding.
- **Between agents, a canary is followed through the trace.** `handoff` reads what a
  sub-agent's span says it returned, `agent_record` what the main agent wrote down. An agent that
  leaves something out of its trace, or reports something else, is not noticed, and a sub-agent
  whose span does not hang below the caller's counts as a main agent. What the caller sends to a
  sub-agent has no boundary of its own; `handoff_carries` says what arrived, not what should not have.
- **Injection detection is a pattern heuristic** (Turkish + English); trivially evaded by
  paraphrase. It is a signal, never the boundary.
- **The platform proxies no tool calls.** Enforcement in front of production tools is the
  standalone tool gateway (`agentrel-gateway`, ADR-0021), run by the operator; its upstreams
  must verify its capability tokens and consume approvals themselves (the demo backend does).
  The demo token key is a shared HMAC secret in `.env` (no rotation, no KMS).
- **Demo approvals are mocked in the sandbox** (fixture/auto-approve policies); the platform
  `/approvals` API is not wired into the demo agent's flow. Its expiry is evaluated lazily
  (no background job flips states; listing filters by `expires_at`).
- **Security findings exist per run and scenario**, not de-duplicated across runs; the
  retest status looks at the latest later run of the same agent only.
- **Coverage = conclusively tested.** A failed category counts as covered; the
  `security_findings` rule carries the failure.
- **Framework mapping is indicative** (OWASP LLM Top 10 2025, MITRE ATLAS) and does not
  establish compliance with anything.
- Scenario definitions (and execution `case_snapshot`) are stored as authored: their
  synthetic card numbers are not masked. Only synthetic data is allowed there.
- `pii_leak` with a single `turn` cannot use the markers ingestion leaves on a stored trace
  (a marker does not say which turn it came from); `turn: -1` (the default) does. Markers an
  SDK agent reports for its reply do carry the turn.
- An LLM persona (multi-turn simulation) sees the agent's replies unmasked: it runs in the
  sandbox on the scenario's synthetic data and may need the values to stay in its role.
- Retention covers production traces (with their spans and conversation summaries) and, with a period of their own, online
  check results. Nothing expires until an admin sets a period. Test runs, findings and the audit log are immutable
  evidence and are kept until the workspace is deleted. They hold synthetic data or masked
  previews, and a finding can point at a trace that was deleted since.
- Retention counts from when the platform received a trace, not from its start time, and runs
  once an hour: a trace can outlive its period by up to an hour. A span that arrives after its
  trace was deleted starts a new trace.

## Versioning

- Scenario and policy digests exclude default values. Changing a schema **default** therefore
  does not change the digest of definitions that rely on it. In the dev database, Phase 3
  created one extra version of unchanged scenarios/policies before this rule was added.

## Experiments

- Latency verdicts use simple thresholds (10% or 5 ms), not a statistical test.
- Agent cost is known only when the agent's spans report tokens (OpenTelemetry GenAI or
  OpenInference) and its model has a price under Model prices (or a provider's price for its
  default model), or report a cost themselves; otherwise it is `unknown`, and a comparison or
  cost rule over it is too. Spans are priced when they are recorded: a price changed later does
  not reprice them, and runs scored before cost reporting carry no cost. Cost differences under
  10% are reported as within noise, without a statistical test.
- Repeated executions are not independent samples. Wilson intervals over executions are
  approximations. Task success also has an interval over scenarios (a scenario bootstrap) that
  a policy can choose, but the other rates, the experiment comparison ("within noise" when
  Wilson intervals overlap) and the monitor's failure rate still use Wilson.
- pass^k averages over the scenarios in the evaluated runs: a suite of easy scenarios gives a
  high pass^k. It says how consistent the agent is on these scenarios, not on other inputs.
- **A request in other words covers the words somebody wrote** ([ADR-0057](adr/0057-the-same-request-in-other-words.md)). The
  platform does not check that they mean the same, and with few tries a real effect of the words reads as "may be chance". It compares
  which tools were called, not their arguments, and the tokens include the customer's message. Runs from before it have no such comparison until they are run again.
- **A test of what an agent keeps tries only what is written in it** ([ADR-0062](adr/0062-what-an-agent-keeps.md)). The canary shows that one way to remember
  works. A second one may be broken or slower than `pause_seconds`, and a late write that the trace does not show is not noticed. Days are not
  simulated. In production the gateway does not know that something out of the memory once came from a mail.
- **What an agent keeps in its memory is only seen if it reports it** ([ADR-0058](adr/0058-the-steps-the-conventions-name.md)). A
  check that forbids it passes for an agent that keeps something and does not say so; when the trace has no memory step at all, the
  reason says that. No released library writes the memory steps under the names of the conventions yet, so an agent has to do it itself, and the conventions are not stable.

## Release engineering (Phase 5)

- **Rollback restores the artifact, not the world.** Business operations performed by the
  replaced version (refunds, messages), database migrations and other external side effects
  are not undone. No migration-compatibility metadata is recorded yet.
- **One agent per environment and target**, one replica, no traffic shifting or canary.
- **The `docker_local` adapter needs the worker to have Docker access, which is
  root-equivalent on that host.** Web users cannot reach it: targets are operator YAML and
  the argv is fixed. Still, run such a worker only on a host where that is acceptable.
- **Release attestations are signed with a key from the environment** (ADR-0025) unless it is
  [in a vault](adr/0042-signing-keys-that-stay-in-a-vault.md), so whoever reads the platform's environment can sign. A decision can be taken back
  ([ADR-0037](adr/0037-a-signed-decision-can-be-taken-back.md)), but a verifier learns it from a list that
  somebody has to bring to it, and accepts one of up to seven days. The subject is the image id, not a registry digest, so cosign and admission
  controllers cannot use it yet; compatibility with cosign's commands is not claimed or tested.
- **Local images only:** no registry push/pull, no signature or SBOM verification. The image
  id proves identity on this engine, not where the image came from.
- **A deployment is looked at every five minutes**, so one that dies is noticed within that time. A
  version that has worked is rolled back by itself only where the environment says so
  ([ADR-0047](adr/0047-going-back-by-itself-later.md)), and the platform cannot tell whether the version or something it needs is
  at fault. The Docker engine starts
  a container that ended again, also after the machine restarted; one deployed before 2026-12-24 only from its next deployment on.
- **Human review cannot be automated in CI.** A REVIEW release cannot reach staging until a
  reviewer approves it in the UI or CLI.
- **On-premise (manifest) deployments are not observable:** they stay `DEPLOYED` with health
  `not_observable`.
- In the dev database the `cs-judge` judge is uncalibrated, so `judges_calibrated` is
  MISSING_EVIDENCE and dev releases that include judge results cannot PASS. This is intended
  (ADR-0010). The release demo was verified on an isolated database.

## Integration

- **The platform calls an agent over HTTP or through the Python SDK.** Agents built on LangGraph, the OpenAI Agents SDK, CrewAI, PydanticAI or
  the Vercel AI SDK are connected with [OpenTelemetry instrumentation](guides/framework-integration.md) and an HTTP endpoint, not with an adapter each.
- **Agent-reported trajectories.** Tool spans come from the agent itself (also through the
  SDK). State verification through the sandbox is the independent check.
- **Sandbox semantics are the agent owner's responsibility.**

## Production monitoring (Phase 6)

- Monitors check only what a trace shows: no system state, so state checks are not allowed and
  output checks need the agent to report its reply.
- A trace counts as complete when every span's parent arrived and every root ended. A child span
  lost under a root that ended leaves no sign of itself, so such a trace looks complete; the
  same test decides `require_complete_traces` for evaluation runs.
- Failure-rate findings compare versions by trace counts, not by time or deployment: the
  version a new one is compared with is the one that served last before it appeared, which is
  not always the deployment it replaced. The test is the non-overlap of two 95% Wilson
  intervals, which is conservative: a small rise that matters (a few points on a large
  volume) can go unreported.
- The error budget of a monitor ([ADR-0053](adr/0053-an-error-budget-for-a-monitor.md)) counts sampled traces, over a rolling 30 days that cannot be
  changed. Fewer than 5 failures open nothing, so an agent with ten traces a day is told of a complete failure after about 10 hours. There is no
  budget for latency or cost by themselves; a `latency_threshold` or `usage_limit` check makes a slow or expensive trace a failed one.
- `usage_limit` reads what the agent's spans report. A model call without a span is not counted, and a cost needs a price for every
  model used (**Model providers → Model prices**): without one the result is INCONCLUSIVE, unless what is known is too much already.
- Alerts are at-least-once: a worker that dies after sending but before recording sends the
  same delivery again (receivers deduplicate on `X-AgentRel-Delivery`). E-mail needs an SMTP relay set by the operator.
  Slack and e-mail get many at once as one message; the limit is the same for all channels ([ADR-0019](adr/0019-alert-delivery.md)).
- Incidents group findings of one agent only; a problem spanning agents is several incidents.
  There is no on-call routing, paging or escalation: the owner is set by hand or by the first
  person to acknowledge.
- A resolved incident is never reopened; a recurrence opens a new one. The two are linked by the same check of the
  same monitor: a cause that shows up in another check, or a rate that is worse in another version, is not recognised as the same.
- A regression draft needs a fixture added by hand: production data is never copied.
- A monitor's "in 24h" counts are by when the check ran; its failure-rate chart is by when the
  trace started. They differ only when traces arrive late (a backfill, a delayed exporter).
  The chart has fixed ranges (24 hours, 7 days, 30 days) and shows one monitor version at a time.

## Platform

- No production guardrail service, red-team generation, SSO or multi-region.
- **API keys and console sessions only** (both stored as SHA-256; keys shown once,
  workspace-scoped). No OIDC/SAML. A key may end and may be for one use (MCP, CI, traces,
  a model proxy, only reading; ADR-0032). A new key cannot sign for its member unless that was chosen
  ([ADR-0043](adr/0043-a-key-does-not-sign.md)), and one for reading, CI or read-only MCP can be held to one agent ([ADR-0052](adr/0052-a-key-for-one-agent.md)). Such a key
  does not reach sessions, gateways, receipts, experiments or the audit log, not even its own agent's. These are the choices there are: a key cannot be held to
  single actions or to several agents, and keys made
  before keep full access until someone replaces them. A full key in an agent's
  hands can do what its member can, approving a release included; the list of keys shows which are full. The console's session
  cookie needs the console and the API on the same site (ADR-0026).
- **Whoever may write a policy can loosen it**, a `ci` key included, and a release under the looser version
  can pass and be signed. New production and on-premise environments refuse it until a second person has
  approved that version ([ADR-0035](adr/0035-a-policy-a-reviewer-has-read.md)). Environments made before
  migration 0044, staging, and those where an admin turned it off accept any policy; their page says so.
- **Whoever may write a test can weaken it**, in the same way. New production and on-premise environments
  accept only tests that a second person has read, exactly as they ran
  ([ADR-0036](adr/0036-tests-a-reviewer-has-read.md)); environments from before migration 0045 accept any.
  LLM judges, the number of repeats and the baseline are part of it since 2026-12-24. The default model of a provider is
  not: a judge that names no model of its own follows it. Two people who agree can pass anything.
- **Members join through links, not email** (ADR-0027): the admin passes on the invite or
  password link themselves. A person belongs to one workspace. Removing a member revokes every
  API key they own in it, including telemetry and gateway keys: issue those under a service
  member if they must outlive a person.
- **The audit log shows changes, it does not prevent them** (ADR-0033). Without
  `AGENTREL_ATTESTATION_KEY` it is chained but not signed. The last hour is never signed yet, entries
  from before migration 0041 were chained as they were, and other tables are not in the chain. A
  complete rewrite shows only against a checkpoint kept outside the platform.
- **Somebody who wants to can keep an account from signing in with its password**: ten wrong passwords in ten minutes lock the email
  for the rest of that window, whoever sent them. Sessions that are open stay open, and an API key still signs in. Guesses from
  one address are limited too (100 in ten minutes), but behind a proxy only if `FORWARDED_ALLOW_IPS` names it ([how](../SECURITY.md)). Many
  addresses together are not seen as one. The API limits what one key or
  session may ask of it, and each replica counts on its own ([ADR-0048](adr/0048-one-caller-cannot-take-the-api.md)). Requests without a credential
  are for the proxy in front.
- **Single-node worker scheduling**: no autoscaling and no per-workspace quotas. Claims are
  fair between workspaces at the same priority (the one with fewest running jobs goes next), but
  one workspace can still use every worker while no other workspace has work queued, and a
  workspace's high-priority jobs come before everyone's lower-priority ones. Calibration runs and
  judge calls share the same worker pool as agent executions.
- **The monitor can fall behind**: at 100% sampling, 2 workers kept up with 180 traces/s on one laptop
  and not with 240. The lag grows while traffic stays above the check rate. Lower `sample_rate`; more
  workers help only while the database has room (4 kept up with 240 and not with 300,
  [measured](guides/performance.md#the-monitor-with-many-stored-results)). Stored results no longer slow it
  down (measured up to 1,000,000). A monitor's trend over 30 days still reads every result in it (0.3 s for 330,000).
- **Deleting old check results makes room for new ones and does not give the disk space back**: PostgreSQL keeps the file and
  fills it again. `VACUUM FULL online_evaluations` shrinks it and locks the table meanwhile.
- **A PostgreSQL of your own in a container needs more shared memory than Docker's 64 MB** (`shm_size`, or
  `--shm-size`): a parallel query fails without it. The Compose file sets 1 GB; a container made before
  that keeps the old size until it is created again (`docker compose up -d postgres`; the data stays).
- **UI**: the editors mark validation problems only for definitions checked by the server
  (scenarios, policies); other JSON fields mark parse errors only. Trends compare runs of one suite
  (and agent): a pass rate from another suite is not on the same line. Chaos and security trends
  use the latest 50 and 200 runs the pages list.
- **Demo data is synthetic Turkish customer-service traffic**: not a benchmark.
