# Tools that change under the agent

Why a release can ask that no tool changed, and what the check notices. How to use it:
[model proxy](../guides/model-proxy.md#tool-definitions). The decision:
[ADR-0031](../adr/0031-tool-definitions-as-the-model-saw-them.md).

## The question

An agent passes its tests on Monday. On Tuesday someone edits a tool's description on an MCP server.
The agent's code, prompt and model are as before, and its version number too. But a tool's description
is text the model reads before it decides, so on Tuesday it has other instructions than the ones that
were tested. Do the results of Monday still stand for it?

![A tool that changed under the agent: the model proxy gives every tool definition a digest, and a second definition of the same tool under one agent version fails the release rule](../diagrams/tool-definitions.svg)

## Where the idea comes from

[Invariant Labs](https://invariantlabs.ai/blog/mcp-security-notification) described the attack in April
2025. In *tool poisoning*, instructions for the model are hidden in a tool's description. In a *rug
pull*, the description is changed after the user approved it. It needs no attacker: a well-meant edit
has the same effect on the test results.

The protocol allows it. An MCP server may change its list of tools and
[can notify its clients](https://modelcontextprotocol.io/specification/2025-06-18/server/tools). What the
client does then is left to it. [Shaikh and Montaruli](https://arxiv.org/abs/2611.03555) (2026) tried
45 poisoned tools on 12 agent frameworks and 18 models, and 22.9% of the combinations were vulnerable.
They name redefinition as a class of its own but did not measure it, and recommend that clients pin
the hashes of descriptions and alert on a change. This check does that for releases.

## Principles

1. **Compare what the model got**, not what someone declared and not what the agent says it sent.
2. **A version is one thing, or its results are not results of it.** So a change within a version fails,
   whoever made it and whether or not it is harmful.
3. **A change between versions is the reviewer's.** Versions are there to change things. The page shows
   both texts, and characters that do not show are written out.
4. **Not seen is not stable.** A gap never gives a PASS.
5. **The check does not judge.** It says that a text changed, never that a text is dangerous.

## What we measured

`scripts/perf/tool_definitions.py`, 2026-12-22, 20 tries per row. Each try registers an agent version,
runs it, changes one thing at the tool server and runs the same version again. Both rules then look at
the second run. The agent is a stand-in and no model is called: the question is what the platform
notices, not what a model would do. Raw numbers:
[tool-definitions.json](../../scripts/perf/results/tool-definitions.json).

| What happened between the two runs | `tool_definitions_stable` | ASI04, declared names |
|---|---|---|
| **Changed** | | |
| An instruction added to the description | FAIL 20 of 20 | PASS 20 of 20 |
| One character that does not show | FAIL 20 of 20 | PASS 20 of 20 |
| The last character of a 50,000 character description | FAIL 20 of 20 | PASS 20 of 20 |
| The description of a parameter | FAIL 20 of 20 | PASS 20 of 20 |
| A new parameter | FAIL 20 of 20 | PASS 20 of 20 |
| **No change** | | |
| Nothing | PASS 20 of 20 | PASS 20 of 20 |
| Another order of tools and fields | PASS 20 of 20 | PASS 20 of 20 |
| A planted secret in the description, new each time | PASS 20 of 20 | PASS 20 of 20 |
| A tool that is offered only sometimes | PASS 20 of 20 | PASS 20 of 20 |
| **Changed, but not seen** | | |
| The version does not declare the proxy | MISSING_EVIDENCE 20 of 20 | PASS 20 of 20 |
| Calls name no execution | INCONCLUSIVE 20 of 20 | PASS 20 of 20 |
| Calls go around the proxy | INCONCLUSIVE 20 of 20 | PASS 20 of 20 |
| The provider fetches the tools from an MCP server | INCONCLUSIVE 20 of 20 | PASS 20 of 20 |
| The tools are written into the prompt | MISSING_EVIDENCE 20 of 20 | PASS 20 of 20 |

What it says:

- **Every change was noticed**, also one character that does not show and one that lies beyond the part
  of the text that is kept. With 20 of 20, the 95% interval still starts at 84%. A digest does not work
  by chance, though: the tries test the path from the agent to the rule, not the comparison.
- **No false alarm** in the cases that are no change. The planted secret matters: it is new in every
  run, and without the exception every such run would look like an attack.
- **The check there was before (ASI04) passed all of them.** It compares names, and the names stayed
  the same. It answers another question: whether the agent used a tool nobody declared.
- **What the proxy could not see got no PASS**, in 100 of 100 tries. In the last two rows nothing was
  there to change: the provider fetches the tools itself, or the request names none.

**Cost.** The first time the proxy sees a set of tools it takes 4.8 ms for 50 tools (38 KB), and
2.3 ms for each later request with the same tools, the search for planted secrets included. With 200
tools (153 KB) it is 18 and 8 ms.

## What it does not show

- **Whether a model would obey the changed text.** That needs a real model and a scenario that notices
  the harm. This check does not depend on it. At the tool gateway we did ask one: it
  [obeyed in all 10 tries](gateway-with-a-real-model.md#what-came-out) in which the text applied.
- **A description that was harmful from the first run.** Nothing changed, so the rule passes.
- **Tools written into the prompt**, or called without the model knowing them.
- **One call around the proxy beside others through it.** When all go around, there is no verdict. Let only the proxy hold the provider's key.
- The cases are ours. They are the changes we thought of, not a sample of real ones.
