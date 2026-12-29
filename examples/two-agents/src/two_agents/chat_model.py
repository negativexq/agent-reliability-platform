"""LangChain's side of an OpenAI-compatible model, with the client the other program uses as well."""

import json
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, convert_to_openai_messages
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.utils.function_calling import convert_to_openai_tool
from openai import AsyncOpenAI

from two_agents import common

client = AsyncOpenAI(base_url=common.MODEL_URL, api_key=common.MODEL_KEY, max_retries=0)


class ChatModel(BaseChatModel):
    model: str = common.MODEL

    @property
    def _llm_type(self) -> str:
        return "openai-compatible"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Runnable:
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("this example calls its model with `ainvoke` only")

    async def _agenerate(
        self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any
    ) -> ChatResult:
        if common.REASONING:
            kwargs["reasoning_effort"] = common.REASONING
        sent: Any = convert_to_openai_messages(messages)
        r = await client.chat.completions.create(model=self.model, messages=sent, **kwargs)
        said = r.choices[0].message
        calls = [
            {"id": c.id, "name": c.function.name, "args": json.loads(c.function.arguments or "{}")}
            for c in said.tool_calls or []
            if c.type == "function"
        ]
        usage: Any = None
        if r.usage:
            used = (r.usage.prompt_tokens, r.usage.completion_tokens)
            usage = {"input_tokens": used[0], "output_tokens": used[1], "total_tokens": sum(used)}
        message = AIMessage(content=said.content or "", tool_calls=calls, usage_metadata=usage)
        return ChatResult(generations=[ChatGeneration(message=message)], llm_output={"model_name": r.model})
