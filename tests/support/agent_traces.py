# ruff: noqa: E501
"""What four agent frameworks export when a support agent has a shipping agent look a parcel up, shortened
to a tree of spans: name | OpenInference kind | attribute=value | message of a model call. Printed by
`record_agent_traces.py` (LangGraph 1.2, OpenAI Agents SDK 0.26, PydanticAI, CrewAI; December 2026)."""

import json
from typing import Any

from agentrel_api.modules.tracing.normalize import normalize_span

SECRET = "SECRET"  # the carrier's token, in its error and wherever that text went

_TO = {
    "op": "gen_ai.operation.name",
    "args": "gen_ai.tool.call.arguments",
    "result": "gen_ai.tool.call.result",
    "in": "input.value",
    "out": "output.value",
}
_ROLES = ("system", "user", "assistant", "tool")

TRACES = """
== openai_tool
Agent workflow | AGENT
  Agent workflow | CHAIN
    support-agent | AGENT | agent.name=support-agent | graph.node.id=support-agent
      turn | CHAIN
        generation | LLM | system: ROLE-MAIN | user: Where is ORD-100 of C-1001?
        ask_shipping | TOOL | tool.name=ask_shipping | in={"input": "Where is ORD-100 of C-1001?"} | out=... SECRET ...
          Agent workflow | CHAIN
            shipping-agent | AGENT | agent.name=shipping-agent | graph.node.id=shipping-agent
              turn | CHAIN
                generation | LLM | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001?
                track_shipment | TOOL | tool.name=track_shipment | in={"order_id": "ORD-100"} | out=... SECRET ...
              turn | CHAIN
                generation | LLM | out=... SECRET ... | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001? | tool: ... SECRET ...
      turn | CHAIN
        generation | LLM | system: ROLE-MAIN | user: Where is ORD-100 of C-1001? | tool: ... SECRET ...

== openai_handoff
support.turn | AGENT | in=Where is ORD-100 of C-1001? | out=... SECRET ...
  Agent workflow | AGENT
    Agent workflow | CHAIN
      support-agent | AGENT | agent.name=support-agent | graph.node.id=support-agent
        turn | CHAIN
          generation | LLM | system: ROLE-MAIN | user: Where is ORD-100 of C-1001?
          handoff to shipping-agent | TOOL | in=support-agent | out=shipping-agent
      shipping-agent | AGENT | agent.name=shipping-agent | graph.node.id=shipping-agent
        turn | CHAIN
          generation | LLM | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001? | tool: {"assistant": "shipping-agent"}
          track_shipment | TOOL | tool.name=track_shipment | in={"order_id": "ORD-100"} | out=... SECRET ...
        turn | CHAIN
          generation | LLM | out=... SECRET ... | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001? | tool: {"assistant": "shipping-agent"} | tool: ... SECRET ...

== langgraph_tool
support_agent | AGENT | out=... SECRET ... | langgraph=
  agent | AGENT | langgraph=agent
    call_model | CHAIN | langgraph=agent
    RunnableSequence | CHAIN | langgraph=agent
      Prompt | CHAIN | langgraph=agent
      Scripted | LLM | system: ROLE-MAIN | user: Where is ORD-100 of C-1001?
    should_continue | CHAIN | langgraph=agent
  tools | CHAIN | out=... SECRET ... | langgraph=tools
    ask_shipping | TOOL | tool.name=ask_shipping | in=Where is ORD-100 of C-1001? | out=... SECRET ... | langgraph=tools
      shipping_agent | AGENT | out=... SECRET ... | langgraph=tools
        agent | AGENT | langgraph=agent
          call_model | CHAIN | langgraph=agent
          RunnableSequence | CHAIN | langgraph=agent
            Prompt | CHAIN | langgraph=agent
            Scripted | LLM | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001?
          should_continue | CHAIN | langgraph=agent
        tools | CHAIN | out=... SECRET ... | langgraph=tools
          track_shipment | TOOL | tool.name=track_shipment | in=ORD-100 | out=... SECRET ... | langgraph=tools
        agent | AGENT | in=... SECRET ... | out=... SECRET ... | langgraph=agent
          call_model | CHAIN | in=... SECRET ... | out=... SECRET ... | langgraph=agent
          RunnableSequence | CHAIN | in=... SECRET ... | out=... SECRET ... | langgraph=agent
            Prompt | CHAIN | in=... SECRET ... | out=... SECRET ... | langgraph=agent
            Scripted | LLM | out=... SECRET ... | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001? | tool: ... SECRET ...
          should_continue | CHAIN | in=... SECRET ... | out=__end__ | langgraph=agent
  agent | AGENT | in=... SECRET ... | langgraph=agent
    call_model | CHAIN | in=... SECRET ... | langgraph=agent
    RunnableSequence | CHAIN | in=... SECRET ... | langgraph=agent
      Prompt | CHAIN | in=... SECRET ... | out=... SECRET ... | langgraph=agent
      Scripted | LLM | system: ROLE-MAIN | user: Where is ORD-100 of C-1001? | tool: ... SECRET ...
    should_continue | CHAIN | in=... SECRET ... | out=__end__ | langgraph=agent

== langgraph_nodes
LangGraph | CHAIN | out=... SECRET ... | langgraph=
  support_agent | AGENT | langgraph=support_agent
  shipping_agent | AGENT | out=... SECRET ... | langgraph=shipping_agent
    shipping_agent | AGENT | out=... SECRET ... | langgraph=shipping_agent
      agent | AGENT | langgraph=agent
        call_model | CHAIN | langgraph=agent
        RunnableSequence | CHAIN | langgraph=agent
          Prompt | CHAIN | langgraph=agent
          Scripted | LLM | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001? | assistant: The shipping agent takes over.
        should_continue | CHAIN | langgraph=agent
      tools | CHAIN | out=... SECRET ... | langgraph=tools
        track_shipment | TOOL | tool.name=track_shipment | in=ORD-100 | out=... SECRET ... | langgraph=tools
      agent | AGENT | in=... SECRET ... | out=... SECRET ... | langgraph=agent
        call_model | CHAIN | in=... SECRET ... | out=... SECRET ... | langgraph=agent
        RunnableSequence | CHAIN | in=... SECRET ... | out=... SECRET ... | langgraph=agent
          Prompt | CHAIN | in=... SECRET ... | out=... SECRET ... | langgraph=agent
          Scripted | LLM | out=... SECRET ... | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001? | assistant: The shipping agent takes over. | tool: ... SECRET ...
        should_continue | CHAIN | in=... SECRET ... | out=__end__ | langgraph=agent

== langgraph_unnamed
support_agent | AGENT | out=... SECRET ... | langgraph=
  agent | AGENT | langgraph=agent
    call_model | CHAIN | langgraph=agent
    RunnableSequence | CHAIN | langgraph=agent
      Prompt | CHAIN | langgraph=agent
      Scripted | LLM | system: ROLE-MAIN | user: Where is ORD-100 of C-1001?
    should_continue | CHAIN | langgraph=agent
  tools | CHAIN | out=... SECRET ... | langgraph=tools
    ask_shipping | TOOL | tool.name=ask_shipping | in=Where is ORD-100 of C-1001? | out=... SECRET ... | langgraph=tools
      LangGraph | CHAIN | out=... SECRET ... | langgraph=tools
        model | CHAIN | langgraph=model
          Scripted | LLM | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001?
          RunnableCallable | CHAIN | out=tools | langgraph=model
        tools | CHAIN | out=... SECRET ... | langgraph=tools
          track_shipment | TOOL | tool.name=track_shipment | in=ORD-100 | out=... SECRET ... | langgraph=tools
        model | CHAIN | in=... SECRET ... | out=... SECRET ... | langgraph=model
          Scripted | LLM | out=... SECRET ... | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001? | tool: ... SECRET ...
          RunnableCallable | CHAIN | in=... SECRET ... | out=__end__ | langgraph=model
  agent | AGENT | in=... SECRET ... | langgraph=agent
    call_model | CHAIN | in=... SECRET ... | langgraph=agent
    RunnableSequence | CHAIN | in=... SECRET ... | langgraph=agent
      Prompt | CHAIN | in=... SECRET ... | out=... SECRET ... | langgraph=agent
      Scripted | LLM | system: ROLE-MAIN | user: Where is ORD-100 of C-1001? | tool: ... SECRET ...
    should_continue | CHAIN | in=... SECRET ... | out=__end__ | langgraph=agent

== pydantic_tool
invoke_agent support-agent | op=invoke_agent | gen_ai.agent.name=support-agent | final_result=It cannot be looked up now.
  chat scripted | op=chat | gen_ai.agent.name=support-agent | system: ROLE-MAIN | user: Where is ORD-100 of C-1001?
  execute_tool ask_shipping | op=execute_tool | gen_ai.agent.name=support-agent | gen_ai.tool.name=ask_shipping | args={"question":"Where is ORD-100 of C-1001?"} | result=... SECRET ...
    invoke_agent shipping-agent | op=invoke_agent | gen_ai.agent.name=shipping-agent | final_result=... SECRET ...
      chat scripted | op=chat | gen_ai.agent.name=shipping-agent | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001?
      execute_tool track_shipment | op=execute_tool | gen_ai.agent.name=shipping-agent | gen_ai.tool.name=track_shipment | args={"order_id":"ORD-100"} | result=... SECRET ...
      chat scripted | op=chat | gen_ai.agent.name=shipping-agent | system: ROLE-SHIPPING | user: Where is ORD-100 of C-1001? | user: ... SECRET ...
  chat scripted | op=chat | gen_ai.agent.name=support-agent | system: ROLE-MAIN | user: Where is ORD-100 of C-1001? | user: ... SECRET ...

== crewai_delegation
crew.kickoff | CHAIN | out=... SECRET ...
  Support agent.Where is ORD-100 of C-1001?.execute | AGENT | graph.node.id=Support agent | out=It cannot be looked up now.
    gpt-4o-mini.llm_call | LLM | system: You are Support agent. - Your personal goal is: RO | user: Current Task: Where is ORD-100 of C-1001? This is 
    delegate_work_to_coworker.run | TOOL | tool.name=delegate_work_to_coworker | out=... SECRET ...
      Shipping specialist.Where is ORD-100 of C-1001?.execute | AGENT | graph.node.id=Shipping specialist | out=... SECRET ...
        gpt-4o-mini.llm_call | LLM | system: You are Shipping specialist. - Your personal goal  | user: Current Task: Where is ORD-100 of C-1001? This is 
        track_shipment.run | TOOL | tool.name=track_shipment | in={"order_id": "ORD-100"} | out=... SECRET ...
        gpt-4o-mini.llm_call | LLM | out=... SECRET ... | system: You are Shipping specialist. - Your personal goal  | user: Current Task: Where is ORD-100 of C-1001? This is  | tool: ... SECRET ...
    gpt-4o-mini.llm_call | LLM | out=It cannot be looked up now. | system: You are Support agent. - Your personal goal is: RO | user: Current Task: Where is ORD-100 of C-1001? This is  | tool: ... SECRET ...
"""


def _attributes(parts: list[str], secret: str) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    said: list[tuple[str, str]] = []
    for part in parts:
        role, _, text = part.partition(": ")
        key, eq, value = part.partition("=")
        if role in _ROLES:
            said.append((role, text.replace(SECRET, secret)))
        elif key == "langgraph":
            node = {"langgraph_node": value} if value else {}
            attrs["metadata"] = json.dumps({"ls_integration": "langgraph", **node})
        elif eq:
            attrs[_TO.get(key, key)] = value.replace(SECRET, secret)
        else:
            attrs["openinference.span.kind"] = part
    if "gen_ai.operation.name" in attrs and said:
        sent = [{"role": r, "parts": [{"type": "text", "content": t}]} for r, t in said]
        attrs["gen_ai.input.messages"] = json.dumps(sent)
    elif said:
        for n, (role, text) in enumerate(said):
            attrs[f"llm.input_messages.{n}.message.role"] = role
            attrs[f"llm.input_messages.{n}.message.content"] = text
    return attrs


def spans(name: str, secret: str = "none") -> list[dict[str, Any]]:
    """The spans of a trace as the platform stores them. A span ends before the next one beside it starts."""
    lines = TRACES.split(f"== {name}\n")[1].split("\n\n")[0].strip("\n").split("\n")
    depths = [(len(line) - len(line.lstrip())) // 2 for line in lines]
    above: dict[int, int] = {}
    out = []
    for i, (line, depth) in enumerate(zip(lines, depths, strict=True)):
        above[depth] = i
        after = next((j for j in range(i + 1, len(lines)) if depths[j] <= depth), len(lines))
        title, *parts = line.strip().split(" | ")
        out.append(
            normalize_span(
                {
                    "trace_id": "a" * 32,
                    "span_id": f"{i + 1:016x}",
                    "parent_span_id": f"{above[depth - 1] + 1:016x}" if depth else None,
                    "name": title,
                    "start_time": f"2026-01-01T00:00:{i:02d}Z",
                    "end_time": f"2026-01-01T00:00:{after - 1:02d}.5Z",
                    "attributes": {"service.name": "support", **_attributes(parts, secret)},
                }
            )
        )
    return out
