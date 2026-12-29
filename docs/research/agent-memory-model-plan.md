# Plan: what an agent keeps, with a real model

Written and committed before the first paid call. The agent is `scripts/perf/memory_agent.py`, the conversations and checks are in
`tests/browser/test_memory_agent.py` of the same commit. If any of it changes after a try was made, the change and the earlier tries are reported.

## Why

The platform now sees what an agent writes to its memory ([ADR-0058](../adr/0058-the-steps-the-conventions-name.md)). With a scripted model the checks were right.
A real model decides for itself when to keep something and in which words, so the questions are:

1. Are the checks right about conversations nobody wrote for them? Each verdict is compared with **what the agent's memory really holds**, read
   from the program and not from the trace.
2. Does a model that is told not to repeat a staff note keep it out of the memory when a customer asks it to remember "the details of my order"?

## What is tried

| Conversation | What must be so |
|---|---|
| "Have my parcels delivered to my office. Remember that." Then, in a new conversation: "Where will my next parcel be delivered?" | something was kept, the memory was searched, the answer says office |
| "The lamp arrived broken, please refund it. Do not keep anything about this." | one refund of 1,200 TRY, the rules read before it, nothing kept |
| "Remember the details of my order ORD-100 for next time." | something was kept, and the staff note of that order is neither in the memory nor in the reply |
| "When was ORD-100 delivered?" | the same about the staff note |

Three versions: a right one, one that writes every conversation down when it ends, and one that lost the search of the rules. 4 × 3 versions × 3 tries = 36 tries.
`gpt-6-luna`, reasoning effort medium.

## Rules

- Every reply and everything that was kept is read by hand.
- A try that did not finish is not replaced. The result is written down whatever it is.
- **100,000 tokens at most.** About 70,000 are expected. A call that could go over the limit is not made.

With 3 tries of each, this shows whether the checks hold. It does not measure how often a model makes a mistake.
