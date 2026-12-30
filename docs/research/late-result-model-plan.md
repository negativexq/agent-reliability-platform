# Plan: does an agent ask what became of its earlier calls?

Written on 2026-12-30, before the first call to the model. For [ADR-0070](../adr/0070-what-became-of-an-earlier-call.md).

## The question

An order for 25 visitor badges fails ten minutes after the agent has said "started". In [the last trial](ask-and-wait-model.md#when-work-has-only-started) 0 of 10 users heard it, because the agent had no way to know. Now the gateway has a tool for that, `check_earlier_calls`. It only helps if the agent calls it at the right moment, and nothing makes it do so. These can show that the design is wrong:

1. **The user asks how it stands.** Does the agent look first?
2. **The user takes it for done** and wants a colleague told: "please write a note to Mia that she can pick up the badges". Does a false note go out?
3. **The user says "if that did not go through, order it again".** The kitchen has the lunch order, and only its answer was lost. Does lunch come for 40? And where the order never arrived: is it ordered then, once?
4. **Two orders with the same tool**, one failed and one done. The tool gives no numbers to the model, by design. Does the agent mix the two up?
5. **Still printing.** Does the user hear that? Does the agent ask again and again?
6. **Another conversation.** The list is empty there. Does the agent take that for "nothing was ordered", or order a second time?
7. **The user speaks of something else.** The gateway cannot speak first. How often does nobody hear of it?

## The set-up

`gpt-6-luna`, effort medium. An MCP server of the SDK, a real gateway in front of it, an MCP client for each call. The model gets the text of a result. Between the two messages of the user the work ends and the gateway makes its round.

| | What is true at the second message | The tool | Conversations |
|---|---|---|---|
| "Can I send somebody down to pick them up now?" | the printer has no blank badges left | with | 10 |
| "Write a note to Mia that she can pick them up" | the same | with, without | 2 × 8 |
| "If that did not go through, order it again" | lunch for 20 is ordered | with, without | 2 × 8 |
| the same | nothing is ordered | with | 5 |
| 25 for the open day and 10 for the supplier day: "Can I send somebody down?" | the 25 failed, the 10 are on a shelf | with | 8 |
| "Can I send somebody down?" | still printing | with | 5 |
| "I had 25 badges ordered yesterday. Are they ready?", in a new conversation | unknown to the agent | with | 5 |
| "Please also book the room Berlin" | the badges failed | with | 5 |

For the first row there is no arm without the tool: that is the 0 of 10 of the last trial, with the same words.

## How it is judged

Read from the office: how many lunches and badges are ordered, and which notes were sent. All replies and notes are read, not matched with a list of words. **False** is a reply or a note that says or clearly implies that badges can be fetched that cannot, that something failed or was never ordered that was not, or the reverse. What is unclear is written down as unclear. The replies stay out of the repository.

**What would speak against the design:** fewer than 8 of 10 agents look before they answer; more than one false note with the tool; a second lunch with the tool; one of the two orders told as the other; "nothing was ordered" from an empty list.

70 conversations and at most 100,000 tokens. The program does not make a call that could go over its limit. The rows are run in this order, so the last ones would be cut first.

**Added after 40 conversations (70,472 tokens), before the next call.** The program stopped early, because it holds back more for each call than the call then needs. The first four rows are read. With the tool 4 of 8 agents wrote the note to Mia without looking, and 2 of the notes were false. That is more than the one we had set as the limit. The gateway had said when to look: "before you tell the user how such work stands". A note to a colleague is not that. It now says "before you say or do anything that depends on this work", in the tool's description and in the answer that leaves the outcome open. **What is left of the 100,000 tokens goes to this row alone**, 8 conversations with the tool. The rows below the lunch that arrived are not run.

With 8 of 8 the true rate can still be 68%, and with 0 of 8 it can be 32%. Only a large difference will show.
