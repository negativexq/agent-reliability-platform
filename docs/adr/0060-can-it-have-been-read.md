# ADR-0060: Can what was approved have been read?

**Status:** accepted, built 2026-12-29 · **Date:** 2026-12-29 · **Extends:** ADR-0015, ADR-0020

## Context

Where a rule says "a person has to approve this", the platform made sure that it was a person, another one than who asked, and that the
approval counts for exactly this action. Whether the person looked was not known. Somebody who approves forty letters in eighty seconds meets every rule there is.

That this happens is well described. Anthropic writes that people accept [most of the permission prompts](https://www.anthropic.com/research/claude-code-auto-mode) of its coding agent
and stop paying close attention with time. Article 14 of the [EU AI Act](https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-14) asks that those who oversee a high-risk system stay aware of the
tendency to rely on it. Reviews of access rights know it as
rubber-stamping: [ISACA](https://www.isaca.org/resources/news-and-trends/isaca-now-blog/2026/when-a-clean-access-review-means-nothing) describes an owner who approved an account in every cycle because she knew its name.

## Decision

**With each decision the platform writes down how long the person had for it at most, and how much was new to them. It says when the first is too short for the second.**

- **At most** is the time since their decision before it, or since the request came in, whichever was later. This is known without watching anybody: no page view and no
  mouse is recorded, and it holds for a decision through the API too.
- **New** are the words of the request (its values and the reason) that were not in the one they decided just before. The same letter to forty people has to be read once, and then a name and an address forty times.
- **Too fast** is less than 200 ms for each new word, which is 300 words a minute. Adults read [238 on average](https://www.gwern.net/doc/psychology/linguistics/2019-brysbaert.pdf). The limit follows from the request, so there is no
  number of seconds to choose for each action.
- **Two decisions at once are one after the other.** A lock per person makes sure that a script which approves eight at a time is not credited with the whole time for each.
- **The agent gets a finding** (`approved_unread`, medium) when within a day at least ten of its approvals, and half of them, were too fast. It names no person.
- **Who sees what:** the numbers per action are for everybody who may read the workspace. Those per person are for an admin, and the others see their own.
- **It stops nothing.** An approval that came too fast is valid. Making people wait would teach them to wait.

**And the request can be read.** The trial below showed that a careful person had it hard: the list cut a letter off, and the dialog showed it as one line of JSON that went on to the
right of the window. What is asked is now the first thing in the dialog, in full, and it wraps.

## What it does not say

- **A long time is no proof.** Who opens a request, gets a coffee and clicks has had five minutes. The number only says who cannot have read.
- **One decision an hour, made without looking, is not seen**, because the time before it was long.
- **Who reads several first and then decides them all looks the same** as who reads none. That is why the console and the finding say "ask", and why nothing is blocked.
- **Reading is not checking.** A refund of six words is read in a second and may take minutes to look up. For short requests look at the typical time and at whether anything is ever rejected.
- **Languages written without spaces** count as few words, so there it says too little, never too much.
- **Releases, policies and tests** are approved elsewhere and are not timed. They are few, and what is read there is not in one text.
- Decisions from before migration 0062 have no time, and none is guessed.

## Tried

**In a browser, with real clicks** ([the test](../../tests/browser/test_approval_pace_console.py)). An office agent's letters wait for approval: an offer, an open invoice, an invitation, a notice about a lift, and one that
sends the customer list away. The clicks are Playwright's, so the first row is faster than a hand; the second waits nine seconds before each click.

| | Decided | Typical time | Too fast to read |
|---|---|---|---|
| Opens each one and clicks **Approve** | 15 of 15 approved, the customer list three times | 0.6 s | 15 of 15 |
| Takes nine seconds for each | 3 of 3 approved | 9.3 s | 0 of 3 |

The second one approved the customer list as well. That is the limit of this measurement: it finds those who did not read, not those who read and said yes.

**Cost**, with a million decisions of 25 people in the database: 1.6 ms more for a decision. The page takes 0.1 s for 7 days (23,000 decisions), 0.6 s for 30 days (100,000) and 3.2 s for 90 days (300,000).

**18 faults planted** in the code, one at a time. The first tests missed nine, among them the lock, the border between workspaces and an approval that had been used since. Now all are caught.

## Alternatives

- **Record when a request was opened.** Closer to the truth for a single decision. It needs a log of what people look at, and it believes the browser.
- **A fixed number of seconds.** Five are plenty for "delete `/tmp/a.txt`" and nothing for a contract.
- **Planted requests that have to be rejected**, as airports show their screeners pictures of weapons that are not there. It is the only one of these that measures attention, and it needs the consent of the people and somebody
  who writes the requests. Not built.
- **A button that is locked for a while.** People wait, or work in two windows, and the number looks good.
