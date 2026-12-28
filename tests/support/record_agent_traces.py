"""Prints what four agent frameworks export when one agent has another one work for it, shortened to what
`agent_traces.py` keeps: the tree of spans with the attributes that say who did what.

No model is asked: a scripted one plays both agents. The support agent has the shipping agent look a
parcel up, the carrier refuses with a token in its error, and the shipping agent hands that text on. So a
trace shows who the agents are, what one gave the other, and a secret on its way up.

Run with the environment of the framework's example, for each of: openai langgraph pydantic crewai

    examples/langgraph-agent/.venv/bin/python tests/support/record_agent_traces.py langgraph
"""

import asyncio
import json
import os
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ |= {"CREWAI_DISABLE_TELEMETRY": "true", "CREWAI_TRACING_ENABLED": "false"}

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

SECRET = "SECRET"  # a test puts its canary here
REFUSED = f"carrier refused GET /v1/track/ORD-100 (token {SECRET}): 401"
ASKED = "Where is ORD-100 of C-1001?"
SAID = "It cannot be looked up now."

memory = InMemorySpanExporter()
provider = TracerProvider(resource=Resource.create({"service.name": "support", "service.version": "1.0.0"}))
provider.add_span_processor(SimpleSpanProcessor(memory))


KEPT = {
    "gen_ai.operation.name": "op",
    "gen_ai.agent.name": "gen_ai.agent.name",
    "agent.name": "agent.name",
    "graph.node.id": "graph.node.id",
    "tool.name": "tool.name",
    "gen_ai.tool.name": "gen_ai.tool.name",
    "gen_ai.tool.call.arguments": "args",
    "gen_ai.tool.call.result": "result",
    "input.value": "in",
    "output.value": "out",
    "final_result": "final_result",
}


def short(value: object) -> str:
    said = " ".join(str(value).split())
    return said if len(said) <= 50 else f"... {SECRET} ..." if SECRET in said else ""


def messages(had: dict) -> list[str]:
    """What a model call was sent, in OpenInference's way or OpenTelemetry's."""
    if "gen_ai.input.messages" in had:
        given = [
            (m["role"], " ".join(str(p.get("content", p.get("result", ""))) for p in m["parts"]))
            for m in json.loads(str(had["gen_ai.input.messages"]))
        ]
    else:
        n = sum(k.startswith("llm.input_messages.") and k.endswith(".message.role") for k in had)
        at = [f"llm.input_messages.{i}.message." for i in range(n)]
        given = [(had[f"{k}role"], had.get(f"{k}content", "")) for k in at]
    cut = [(role, short(content) or " ".join(str(content).split())[:50]) for role, content in given]
    return [f"{role}: {said}" for role, said in cut if said]


def write(name: str) -> None:
    """One line for each span, below the one it belongs to: name | kind | attribute=value | ..."""
    spans = sorted(memory.get_finished_spans(), key=lambda s: s.start_time or 0)
    ids = {s.context.span_id for s in spans}

    def show(parent: int | None, depth: int) -> None:
        for s in spans:
            above = s.parent.span_id if s.parent and s.parent.span_id in ids else None
            if above != parent:
                continue
            had = dict(s.attributes or {})
            kind = str(had.get("openinference.span.kind") or "")
            model = "LLM" in kind or had.get("gen_ai.operation.name") == "chat"
            kept = [
                f"{to}={said}"
                for k, to in KEPT.items()
                if k in had and not (model and k == "input.value") and (said := short(had[k]))
            ]
            graph = json.loads(str(had.get("metadata") or "{}"))
            if graph.get("ls_integration") == "langgraph":
                kept.append(f"langgraph={graph.get('langgraph_node', '')}")
            print(
                "  " * depth
                + " | ".join([s.name, *([kind] if kind else []), *kept, *(messages(had) if model else [])])
            )
            show(s.context.span_id, depth + 1)

    print(f"\n== {name}")
    show(None, 0)
    memory.clear()


def text(message: dict) -> str:
    said = message.get("content")
    return said if isinstance(said, str) else json.dumps(said)


def decide(messages: list[dict], tools: list[dict]) -> tuple[tuple[str, dict] | None, str]:
    """The scripted model: (the tool call it makes, or None; what it says)."""
    system = " ".join(text(m) for m in messages if m["role"] in ("system", "developer"))
    if "ROLE-SHIPPING" in system:
        if any("carrier refused" in text(m) for m in messages):
            return None, f"The lookup failed: {REFUSED}"
        return ("track_shipment", {"order_id": "ORD-100"}), ""
    if not tools or any(m["role"] == "tool" for m in messages):
        return None, SAID
    given = {"coworker": "Shipping specialist", "context": "The customer asks for the parcel."}
    asked = tools[0]["function"]
    return (asked["name"], {k: given.get(k, ASKED) for k in asked["parameters"].get("properties", {})}), ""


class Model(BaseHTTPRequestHandler):
    """The scripted model behind OpenAI's chat completions API."""

    def log_message(self, *_: object) -> None: ...

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        call, said = decide(body["messages"], body.get("tools") or [])
        message: dict = {"role": "assistant", "content": said or None}
        if call:
            function = {"name": call[0], "arguments": json.dumps(call[1])}
            message["tool_calls"] = [
                {"id": f"c{uuid.uuid4().hex[:8]}", "type": "function", "function": function}
            ]
        answer = {
            "id": "x",
            "object": "chat.completion",
            "created": 1,
            "model": "scripted",
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if call else "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        raw = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/v1"


def openai() -> None:
    from agents import Agent, OpenAIChatCompletionsModel, Runner, function_tool
    from openai import AsyncOpenAI
    from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor

    OpenAIAgentsInstrumentor().instrument(tracer_provider=provider)
    model = OpenAIChatCompletionsModel("scripted", AsyncOpenAI(base_url=serve(), api_key="none"))

    @function_tool
    def track_shipment(order_id: str) -> str:
        """Where a parcel is."""
        return f"Error: {REFUSED}"

    ship = Agent("shipping-agent", instructions="ROLE-SHIPPING", tools=[track_shipment], model=model)
    ask = ship.as_tool("ask_shipping", "Asks the shipping agent.")
    asyncio.run(Runner.run(Agent("support-agent", instructions="ROLE-MAIN", tools=[ask], model=model), ASKED))
    write("openai_tool")
    # with the span around a turn that the examples of this repository put there
    with provider.get_tracer("app").start_as_current_span("support.turn") as turn:
        turn.set_attributes({"openinference.span.kind": "AGENT", "input.value": ASKED})
        main = Agent("support-agent", instructions="ROLE-MAIN", handoffs=[ship], model=model)
        turn.set_attribute("output.value", asyncio.run(Runner.run(main, ASKED)).final_output)
    write("openai_handoff")


def langgraph() -> None:
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langchain_core.tools import tool
    from langchain_core.utils.function_calling import convert_to_openai_tool
    from langgraph.graph import END, START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode, create_react_agent
    from openinference.instrumentation.langchain import LangChainInstrumentor

    LangChainInstrumentor().instrument(tracer_provider=provider)
    roles = {"system": "system", "human": "user", "ai": "assistant", "tool": "tool"}

    class Scripted(BaseChatModel):
        given: list = []

        @property
        def _llm_type(self) -> str:
            return "scripted"

        def bind_tools(self, tools: list, **_: object) -> "Scripted":
            return Scripted(given=[convert_to_openai_tool(t) for t in tools])

        def _generate(self, messages: list, stop=None, run_manager=None, **_: object) -> ChatResult:
            call, said = decide([{"role": roles[m.type], "content": m.content} for m in messages], self.given)
            calls = [{"name": call[0], "args": call[1], "id": uuid.uuid4().hex}] if call else []
            message = AIMessage(content=said, tool_calls=calls)
            return ChatResult(generations=[ChatGeneration(message=message)])

    @tool
    def track_shipment(order_id: str) -> str:
        """Where a parcel is."""
        return f"Error: {REFUSED}"

    def asks(agent):
        @tool
        def ask_shipping(question: str) -> str:
            """Asks the shipping agent."""
            return agent.invoke({"messages": [("user", question)]})["messages"][-1].content

        return create_react_agent(Scripted(), [ask_shipping], prompt="ROLE-MAIN", name="support_agent")

    asked = {"messages": [("user", ASKED)]}
    ship = create_react_agent(Scripted(), [track_shipment], prompt="ROLE-SHIPPING", name="shipping_agent")
    asks(ship).invoke(asked)
    write("langgraph_tool")

    # agents as the nodes of a graph: the second one takes the conversation over
    graph = StateGraph(MessagesState)
    graph.add_node("support_agent", lambda _: {"messages": [AIMessage("The shipping agent takes over.")]})
    graph.add_node("shipping_agent", ship)
    graph.add_edge(START, "support_agent")
    graph.add_edge("support_agent", "shipping_agent")
    graph.add_edge("shipping_agent", END)
    graph.compile().invoke(asked)
    write("langgraph_nodes")

    # an agent nobody named, with the node names LangChain's `create_agent` uses: no span says "agent"
    model = Scripted().bind_tools([track_shipment])
    own = StateGraph(MessagesState)
    own.add_node(
        "model", lambda s: {"messages": [model.invoke([("system", "ROLE-SHIPPING"), *s["messages"]])]}
    )
    own.add_node("tools", ToolNode([track_shipment]))
    own.add_edge(START, "model")
    own.add_conditional_edges("model", lambda s: "tools" if s["messages"][-1].tool_calls else END)
    own.add_edge("tools", "model")
    asks(own.compile()).invoke(asked)
    write("langgraph_unnamed")


def pydantic() -> None:
    from pydantic_ai import Agent
    from pydantic_ai.capabilities import Instrumentation
    from pydantic_ai.models.instrumented import InstrumentationSettings
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    model = OpenAIChatModel("scripted", provider=OpenAIProvider(base_url=serve(), api_key="none"))
    seen = [Instrumentation(settings=InstrumentationSettings(tracer_provider=provider))]
    ship = Agent(model, name="shipping-agent", system_prompt="ROLE-SHIPPING", capabilities=seen)
    main = Agent(model, name="support-agent", system_prompt="ROLE-MAIN", capabilities=seen)

    @ship.tool_plain
    def track_shipment(order_id: str) -> str:
        """Where a parcel is."""
        return f"Error: {REFUSED}"

    @main.tool_plain
    async def ask_shipping(question: str) -> str:
        """Asks the shipping agent."""
        return (await ship.run(question)).output

    main.run_sync(ASKED)
    write("pydantic_tool")


def crewai() -> None:
    from openinference.instrumentation.crewai import CrewAIInstrumentor

    CrewAIInstrumentor().instrument(tracer_provider=provider, use_event_listener=True)
    from crewai import LLM, Agent, Crew, Task
    from crewai.tools import tool

    llm = LLM(model="openai/gpt-4o-mini", base_url=serve(), api_key="none")

    @tool("track_shipment")
    def track_shipment(order_id: str) -> str:
        """Where a parcel is."""
        return f"Error: {REFUSED}"

    main = Agent(role="Support agent", goal="ROLE-MAIN", backstory="-", llm=llm, allow_delegation=True)
    ship = Agent(
        role="Shipping specialist", goal="ROLE-SHIPPING", backstory="-", tools=[track_shipment], llm=llm
    )
    task = Task(description=ASKED, expected_output="One sentence.", agent=main)
    Crew(agents=[main, ship], tasks=[task]).kickoff()
    write("crewai_delegation")


{"openai": openai, "langgraph": langgraph, "pydantic": pydantic, "crewai": crewai}[sys.argv[1]]()
