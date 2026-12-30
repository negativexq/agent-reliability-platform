# ADR-0069: A tool that asks first, and a tool that takes long

**Status:** accepted · **Date:** 2026-12-30 · **Changed by:** [ADR-0070](0070-what-became-of-an-earlier-call.md) · **Changes:** [ADR-0051](0051-work-that-is-done-later.md), its limit "Tasks of MCP are not followed" · **Builds on:** ADR-0021 (stage 5), ADR-0034, ADR-0054, ADR-0063

## Context

An agent is told: "Delete the old project folders." The tool finds 40 of them and does not want to do that without a word from the user. Since the version of 28 July 2026 an MCP tool can say so. It does not answer with a result but with a question ([Multi Round-Trip Requests](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/mrtr)). The agent's client shows it to the user, and sends the same call again with the answer.

There is a second new answer: "I have started, and it takes a while. Ask me with this number" ([Tasks](https://github.com/modelcontextprotocol/ext-tasks/blob/main/specification/2026-07-28/tasks.md), an extension).

The gateway knew neither. It was tried before anything was changed: a tool behind the gateway answered with a question, with a state alone, and with a task.

| The tool answers | The agent heard | The receipt said |
|---|---|---|
| "Shall I delete 40 folders?" | an error of the protocol | outcome unknown |
| "Send it again with this state" | an error of the protocol | outcome unknown |
| "Started, number t1" | an error of the protocol | outcome unknown |

Nobody was told that something was done which was not. But the user never saw the question, and work that was running was lost from sight. A server that keeps to the protocol does not even ask: the gateway did not say that it can pass a question on. So **the gateway took away a safety step that the tool has**, and that is the wrong thing for a gateway to do.

## Decision

### A question

**A question is an answer that says: nothing is done yet.** The call is over. What comes with the user's answer is a new call, and it is decided like one.

1. **The gateway asks for what the agent's client can show.** It tells the server exactly that: a form, an address to open, or neither. A question that the client cannot show does not reach the agent. It hears that the tool wants to ask its user something, that this cannot be done here, and that nothing was done.
2. **The receipt says `asked`**, and not that the outcome is unknown. The words of the question are not in it, because they can name people. What the call would have added to a total is given back.
3. **The answer is decided again.** Minutes can lie between a question and its answer. Facts that are read before a change are read again, an approval has to be there still, and a stopped agent stays stopped.
4. **An answer belongs to one question.** The gateway binds it to the agent, the session, the tool, the arguments and the state of the tool. If any of these is different, the call is refused (`question`). Each yes counts for one call.
5. **A question and its answer are one call for a `rate_limit`.** A question that nobody answers counts too, or an agent could ask a user again and again without end.
6. **A yes to a tool is no approval.** The answer comes from the agent's client, and the gateway cannot see whether a person gave it. Where a person has to decide, the policy asks for an approval as before.

Point 4 is needed because of the gateway itself. A server ties its state to whoever called it. Behind a gateway that is the gateway, for every agent. The server cannot tell two agents apart any more, so the gateway has to.

### Work that takes long

**A task is a call whose answer comes later.** When it comes, it is read like an answer that came at once.

1. The gateway tells the server that it can wait. When it gets a number, it writes the number down before anything else, so that a restart does not lose it.
2. It asks for the state as often as the server wishes, for as long as the tool has time to answer (`timeout_s`). If the work ends within that, the agent gets the result, as if the tool had just been slow.
3. If not, the agent hears that the work has started and is not done. The receipt says the same. The gateway goes on asking, once an hour at least, and signs what became of it.
4. **"Completed" is the tool's word**, as every answer is. `answer` and `reconcile` are read at the end of a task as they are after an answer: a record that decides still decides.

| The task ends | What is signed |
|---|---|
| with a result | what `answer` and `reconcile` say of it. Without them: done, as for an answer at once |
| with a good result, after the user had said no | what the record says, if there is a `reconcile`. If not: nothing, and the agent hears that it is not known |
| with an error of the tool, `failed` or `cancelled` | not done. It can have changed something, so it still counts in a total |
| the server does not know the number any more | nothing. If there is a `reconcile`, the record is asked. If not, it stays open for a person |

**A no goes with the work** (added on 2026-12-31). The user says no, and the tool answers with a number and later with "completed" and `{"status": "kept"}`. That was signed as done, and the agent heard "done", while nothing had been deleted. An answer that came at once was already read with care. The end of a task was not, because nothing kept with the task said that the user had refused. Now the no is written down with the number, on the disk before anything else, and holds over a restart. "Decline" and "cancel" are the same here, and one no among several answers is a no.

- **With a `reconcile` the record is asked**, also one that only says whether the work is there. The tool has not promised anything, so "it is not there" means not done. `settle_s` runs from the end of the work. If the tool did it in spite of the no, the record shows that, and it is signed as done.
- **Without one the outcome stays unknown.** The agent hears that the user did not agree, that the gateway cannot tell from the answer whether anything was done, and gets the answer itself, so that its model can read "kept".
- **For a tool with an `answer`, or with a record that `decides`, nothing changes.** There the config already tells a yes from a no.

## What else could have been done

- **Let the gateway answer the question.** It could ask a person through the console. That is what an approval is, and it exists. A tool's question is for the user who is in the conversation.
- **Trust the state of the tool.** The protocol says that a server has to protect it. It cannot tell two agents behind one gateway apart, as said above.
- **Give the number of a task to the agent**, and let it ask. Then the agent has to come back, and what it does not ask nobody hears. It would be good as an addition, for the result of long work (see below).
- **A setting for each tool: may ask, may take long.** Nothing to decide there. The tool says it, and the agent's client says what it can show. There is one setting, for addresses.

An address in a question comes from the server and is opened by a person. That is how one is led to a false page. It is passed on only if the operator says so for that server (`question_links: true`).


## Tried

Against a real MCP server of the SDK, an office archive with folders, badges and lists. No answer was written by hand where the server could give it.

**The same three answers after the change:**

| The tool answers | The agent gets | The receipt says |
|---|---|---|
| "Shall I delete 40 folders?" | the question, if its client can show it. If not: nothing was done | asked |
| "Send it again with this state" | the state, and its client sends the call again | asked |
| "Started, number w-1" | the result if it comes in time. If not: started, not done | what became of it, also when it ends later |

**What could go wrong with a yes** (`tests/unit/test_gateway_questions.py`). A yes to 30 folders is sent for 40. Another agent sends it, or the same agent in another conversation. It is sent twice. Folders are added while the user is thinking. The agent is stopped in between. The gateway restarts, or the answer reaches another copy. In all of these the tool heard nothing that the user had not agreed to.

**What could go wrong with long work** (`tests/unit/test_gateway_tasks.py`). It fails, is cancelled, or says "completed" while the record shows nothing. The server forgets the number. One look fails. The gateway is killed while it waits: the next process finds the number on the disk and goes on asking.

**The tests found two real mistakes.** A question that was answered was open again after a restart, so one yes could delete twice: the gateway did not write down that a session has nothing left to remember, and read the old file. And a server that says "ask me in a year" had its work forgotten. Now it is asked once an hour at least.

**48 faults were planted in the code, one at a time.** 43 were caught at once. For the other five a test was added or made sharper, and now all are.

**The no and the late end** (`tests/unit/test_gateway_no_and_late.py`): decline and cancel, with and without a record, a restart before the end, a gateway killed before it could answer, a server that forgot the work, a tool that deletes in spite of the no, and a yes, which is still signed as done. The mistake was seen in a test before it was corrected. With the change to [ADR-0070](0070-what-became-of-an-earlier-call.md) of the same day, 31 faults were planted: 23 were caught at once, and the other 8 after tests were added.

**Cost:** 0.02 to 0.04 ms for one call to an MCP tool (median 1.61 ms before, 1.63 after), and nothing that can be measured with 16 at once. The first version cost 0.3 ms, because the MCP client then builds a reader for the answer with every call.

**With a real model** ([78 conversations](../research/ask-and-wait-model.md)). When the user said no and the tool's answer did not show it, 8 of 8 users heard that the folders were deleted, and 1 of 8 with the gateway's sentence. When the question could not be shown, the first sentence was worse than the old error: it did not say whose answer is missing. 2 of 9 agents then deleted the folders one by one, and nobody asked the user to confirm. Both sentences were corrected, and [measured again](../research/ask-and-wait-model.md#again-with-the-corrected-sentences) in 40 conversations: 20 of 20 agents asked their user, and none of 10 users heard "deleted" after a no.

Not tried: with the client of another maker.

## What it does not do

- **It cannot say that a person said yes.** The agent's client gives the answer. One that says yes by itself looks the same. The receipt says "the agent's client says", and no more.
- **The result of long work does not reach the agent by itself** when it ends after `timeout_s`. The receipt has what became of it. Since [ADR-0070](0070-what-became-of-an-earlier-call.md) the agent can ask the gateway, if its policy has the tool for that. Without such a tool [0 of 10 users](../research/ask-and-wait-model.md#when-work-has-only-started) heard that the work had failed.
- **A tool's question protects that tool only.** An agent that has another tool for the same end can use it. The policy has to limit that one.
- **A question inside running work is not passed on.** The agent hears that the work waits for its user and that this cannot be answered here. The protocol tells servers to ask before they start.
- **Stopping an agent does not cancel its running work.** Nothing new goes out. What has started goes on, and its end is signed.
- **A no that the tool answers with a good result is not understood.** Without an `answer` in the config the gateway cannot tell "kept" from "deleted". It does not call that done, tells the agent so, and still counts it in a total. That holds for an answer at once and for work that ends later. Only for the late one a `reconcile` that does not `decide` is asked, and what was not done is then given back.
- **Work that began before this was added has no such note.** If it started after a no and ends after the update, its good end is still signed as done.
- **Questions for the agent's model (`sampling`) are not passed on.** The agent hears that nothing was done.
- **An agent that calls over HTTP, or with an older MCP version, cannot be asked.** It hears that too. A yes that the user then gives in the conversation does not reach the tool: 20 of 20 agents tried, and one of them deleted folder by folder after that.
