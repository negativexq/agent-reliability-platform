# ADR-0070: The agent can ask what became of an earlier call

**Status:** accepted · **Date:** 2026-12-30 · **Changes:** [ADR-0069](0069-a-tool-that-asks-and-a-tool-that-takes-long.md), its limit "The result of long work does not reach the agent" · **Builds on:** ADR-0034, ADR-0041, ADR-0051, ADR-0063

## Context

An agent orders 25 visitor badges. The tool says "started", and the agent tells the user so. Ten minutes later the printer runs out of blank badges, and the order fails. The gateway knows it, because it asks until the work ends, and it signs it. Then the user writes: "Can I send somebody down for them?"

With a real model [0 of 10 users](../research/ask-and-wait-model.md#when-work-has-only-started) heard that the order had failed, where the agent had no tool to look it up. Eight heard that it is still in progress. Three were told to wait for a confirmation that never comes.

It is the same for every call whose outcome is open when the agent is answered: a payment that was only accepted, or a tool that did not answer in time. The gateway finds out and tells the platform. The agent, which is the one that talks to the user, is not told.

## What others do

- **MCP has an answer for it**, the [Tasks extension](https://github.com/modelcontextprotocol/ext-tasks/blob/main/specification/2026-07-28/tasks.md): the agent's client gets a number and asks for the work itself. On the day of this decision the [list of clients](https://modelcontextprotocol.io/extensions/client-matrix) had one that supports it, in part. A server may not give a number to a client that did not say that it can take one.
- **A second tool that takes a number** is what servers do until then ([Microsoft](https://devblogs.microsoft.com/azure-sdk/long-running-mcp-tools-azure-functions/)). The [proposal for Tasks](https://modelcontextprotocol.io/seps/1686-tasks.md) says what goes wrong with that: models make up numbers, forget to ask, or ask once and stop.
- **One fixed tool for all work of this kind** is what an SDK can offer ([OpenRouter](https://openrouter.ai/docs/agent-sdk/call-model/async-tools.md)). It can also put a result before the model as soon as it is there. A gateway cannot: it speaks only when it is called.

## Decision

**The gateway has one tool of its own, `check_earlier_calls`.** It takes no arguments and says what became of the calls of this conversation whose outcome was open. There is no number that a model could forget or make up.

1. **It is there if the policy names it.** The policy says which tools an agent has, and that holds for this one. There is no second setting. Its calls are decided, limited, stopped and signed like all others. Without it nothing changes, and the gateway's log says once per tool that the agent cannot ask.
2. **It covers every open call**, and not only started work: also one that was accepted, one that was not shown to be done, and one that did not answer. A call that the gateway cannot look up is listed too, with the word that a person has to look.
3. **The agent is told where to ask**, in the answer that leaves the outcome open. Not when asking would not help.
4. **It looks before it answers**, if the server's wish allows that. A round can be an hour away. The agent waits 10 seconds at most for it.
5. **A result is an answer like any other.** The policy's `answer` rule is applied to it, and what it brings (private data, text from outside) counts for the session. It is fetched from the tool's server and not kept here. Where the outcome was signed as not done, a result that says "done" is not passed on.
6. **Only the agent and the session that made the call hear of it.**
7. **Once it is known how a call ended, every answer to the agent says that there is something to hear**, until it has asked. The sentence is: "Not about this call: it is known now what became of an earlier one of this conversation, and you have not heard it yet. Call `check_earlier_calls` before you answer."

8. **An agent is not sent to a tool that would refuse it** (added on 2026-12-31). With a `rate_limit` that was used up, every answer still said "call `check_earlier_calls`", the agent did, was refused, and was sent there again. Now the gateway first asks the policy whether it would allow that call at this moment. If not, the agent hears that there is something it has not heard, that it cannot ask right now, and that it must not say that the work is done. The same holds for the sentence that comes with an open outcome (3). It is the policy that is asked, with a copy of what the session has done, so this covers every rule and not only the limit, and nothing is counted or signed.

| What the agent reads | When |
|---|---|
| `done`, with the result | the outcome was signed as done |
| `not done`, with the reason that the server or the record gives | signed as not done |
| `not known yet` | it is still asked for |
| `not known` | there is nobody to ask, and a person has to look |

An empty list says that it is no proof that nothing was done.

**Where it is kept.** Beside what the gateway remembers of a session, so every copy can answer (`shared_dir`, `shared_db`). It has the tool, the time, the outcome, and the arguments as they are in the receipt: without secret ones, and masked. That is new, and only for open calls of an agent that has the tool.

## What else could have been done

- **Give the outcome with the next call, whatever that is.** The result of another tool is no place for it: a model would take the two for one, and it would be neither decided nor signed. So the next answer only says that there is something to hear (7). At first it did not even say that, and [0 of 6 users](../research/late-result-model.md#again-with-the-new-sentence) heard that their badges had failed after they had asked for a meeting room.
- **Say it once.** An answer can get lost, and an agent can pass over it. It is repeated until the agent has asked, and asking once ends it.
- **Say nothing while the agent may not ask.** Then it would tell its user of a meeting room and not that something else is open. It hears that there is something, and not what.
- **Let the tool through without its limit.** Whoever writes a limit means it.
- **Wait longer.** `timeout_s` can be raised, and then the user waits.
- **Pass the number of MCP on to clients that can take it.** That is right once there are such clients. It can be added beside this.
- **Turn it on for everybody.** A tool that nobody asked for would be new in every agent, and tools are what is pinned and tested before a release.

## Tried

Against the MCP server of the SDK, with the badge list of an office (`tests/unit/test_gateway_earlier_calls.py`), and with two gateways on one PostgreSQL.

- **The end:** a result, an error of the tool, a server that gave up, a cancelled one, a server that forgot the work, a picture as the result.
- **Who asks:** another agent under the same session id, the same agent in another conversation, a stopped agent, one that asks in a loop, two that ask while the gateway is looking itself.
- **What breaks:** a restart before and after the end, a gateway killed in the middle of the call, a shared store that is away when the work ends, a session that was idle for longer than it is remembered.

- **What is heard:** through one copy and asked at another, over HTTP, with a refused call and with a failed one, a second call that ends after the agent has asked about the first, a change that comes while the agent is being told, a tool taken out of the policy meanwhile.

**The tests found three real mistakes.** The end of work was written to a session that had been idle for an hour, and the next call threw the session away with it. And work that had come to wait for its user was still told as work that goes on. The third was older: where the first record is behind ([ADR-0067](0067-the-first-record.md)), the agent hears "not done, and nothing else was changed", and a minute later it can turn out to be half done. The platform got the correction, and the agent did not. Now it is on the list and is something to hear.

**A question that came just before the gateway's own round heard "not known yet"** although the work had ended (found on 2026-12-31, by a test that failed in CI now and then). Looking whether somebody was asking already and asking were two steps, and the round began between them. Now the question waits for the round and hears what it found. The work was signed once in either case.

**66 faults were planted in the code, one at a time.** 20 were not caught at first. Tests were added for them, and now all are.

**Cost:** 0.2 ms for a call that stays open (median 2.26 ms without the tool, 2.46 with it), and nothing for all others while there is nothing on the list. With something to hear on it a call takes 0.25 ms more, with 100 calls on it 1 ms. The question itself takes 0.8 ms with one call on the list and 9 ms with 100, without the look at the tool's server.

**With a real model** ([115 conversations](../research/late-result-model.md)). Asked whether the badges can be fetched, 10 of 10 looked first and said that the order had failed. Lunch whose answer was lost was ordered twice in 6 of 6 without the tool and in 0 of 8 with it. But 4 of 8 wrote a colleague a note without looking, and 2 of these notes were false: the gateway had said to look "before you tell the user". It now says "before you say or do anything that depends on this work", and in a second run 14 of 15 looked. Two orders at once were told apart in 8 of 8, an empty list was not taken for "nothing was ordered" in 6 of 6, and lunch that never arrived was ordered once in 5 of 5.

**When the user speaks of something else, nobody hears of it: 0 of 6.** The agent has no reason to look. It did call another tool through the gateway, which knew. That is why there is rule 7. With it [12 of 12](../research/late-result-model.md#when-the-user-speaks-of-something-else) hear it. Nobody took the news for the answer to the other call (8 of 8, where one was good and the other bad), and three things to do were all done once in 6 of 6.

## What it does not do

- **It does not make the agent look.** It says when to, and whether the agent does is up to the model.
- **An agent that may not ask does not hear how the work ended.** A limit per session that is used up stays so. Give the tool a limit per minute, or none: it only reads, and asks a server at most as often as that one wishes. What a model does with the sentence for this case has not been measured.
- **It does not wake the agent up.** If the user does not come back, or the agent calls no tool at all, nobody in the conversation hears of it. The platform has it, and a finding calls a person as before.
- **It is forgotten with the session**, `session_idle_s` (an hour) after the last call or after the end of the work. Raise it if your users come back the next day.
- **A result is there as long as the tool's server keeps it.** After that the agent hears the outcome and that the result cannot be fetched.
- **Another copy can only say what is written down.** The one that made the call does the asking.
- **What is to be heard is said beside the answer**, as a text block of its own over MCP and in the header `X-Agentrel-Note` over HTTP. A client that gives its model only the structured result, or drops the header, does not pass it on.
- **Work that was undone later is still listed as done.** The second look ([ADR-0064](0064-does-it-stay-so.md)) goes to the platform only.
- **All copies need this version.** An older one that shares the sessions writes them without the list, and then it is gone.
- **A call that was signed just before the gateway was killed is not listed**, although its agent got no answer. The receipt has its outcome.
