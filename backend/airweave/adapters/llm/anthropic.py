"""Anthropic LLM implementation.

Supports Claude Sonnet 4.6 and later (adaptive thinking).

Gooclaim: structured output is asked for with ``output_config.format`` (a JSON schema),
never by forcing a tool. 🔴 Claude 5.5 and later answer 400 to a forced ``tool_choice``;
behind the gateway another model then answered every search plan and nothing said so
(2026-12-27).

For tool-calling conversations (chat), translates between the
provider-generic OpenAI-compatible message format and Anthropic's native
tool_use/tool_result content block format.

Gooclaim patch: supports routing through the LLM gateway (LiteLLM) via
ANTHROPIC_BASE_URL, mirroring the embedder's OPENAI_BASE_URL pattern
(domains/embedders/dense/openai.py). Point it at LiteLLM's Anthropic-
compatible passthrough (e.g. http://<gateway>/anthropic) — the response
shape matches Anthropic's native API exactly, so no other code here
needs to change.
"""

import json
import os
import time
from typing import Any, TypeVar

from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient
from pydantic import BaseModel

from airweave.adapters.llm.base import BaseLLM
from airweave.adapters.llm.exceptions import LLMFatalError, LLMTransientError
from airweave.adapters.llm.registry import LLMModelSpec
from airweave.adapters.llm.tool_response import (
    LLMResponse,
    LLMToolCall,
)
from airweave.core.config import settings
from airweave.core.gateway_tenant import tenant_event_hooks

T = TypeVar("T", bound=BaseModel)

#: What the gateway is asked for when ANTHROPIC_GATEWAY_MODEL names nothing else:
#: a task, never a model (T542).
ANSWER_TASK = "knowledge.answer"

#: Answers that hold no whole JSON, and would not the second time either.
_NO_ANSWER = frozenset({"refusal", "max_tokens", "model_context_window_exceeded"})


class AnthropicLLM(BaseLLM):
    """Anthropic LLM provider using JSON-schema output for structured output."""

    def __init__(
        self,
        model_spec: LLMModelSpec,
        max_retries: int | None = None,
    ) -> None:
        """Initialize the Anthropic LLM client with API key validation."""
        super().__init__(model_spec, max_retries=max_retries)

        api_key = settings.ANTHROPIC_API_KEY
        if not api_key:
            raise ValueError(
                "ANTHROPIC_API_KEY not configured. Set it in your environment or .env file."
            )

        # Gooclaim patch: honor ANTHROPIC_BASE_URL for LLM-gateway routing.
        # Must resolve to a real URL, never None — passing base_url=None
        # would make the SDK fall back to re-reading the raw environment
        # itself, and a present-but-empty ANTHROPIC_BASE_URL would then
        # silently win over this line the same way OPENAI_BASE_URL did
        # for the embedder (see that file's own comment + T194, confirmed
        # live 2026-09-10). Resolve to the real default explicitly instead.
        base_url = os.getenv("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"
        # Gooclaim (T418): through the gateway, every search call names its tenant
        # (x-litellm-customer-id — core/gateway_tenant.py); not sent when there is
        # no gateway in between.
        http_client = (
            DefaultAsyncHttpxClient(event_hooks=tenant_event_hooks())
            if os.getenv("ANTHROPIC_BASE_URL")
            else None
        )
        try:
            self._client = AsyncAnthropic(
                api_key=api_key,
                base_url=base_url,
                timeout=self.DEFAULT_TIMEOUT,
                http_client=http_client,
            )
        except Exception as e:
            raise RuntimeError(f"Failed to initialize Anthropic client: {e}") from e

        # Gooclaim (T418, T542): the name the GATEWAY is sent — the task `knowledge.answer`;
        # the gooclaim-datasources key maps it to the real model (Console → AI Control
        # Center) and refuses a name the key is not granted. OCR does the same with
        # `knowledge.read` (OCR_GATEWAY_MODEL). Embeddings keep the real model each collection
        # was indexed with (vectors from two models cannot be compared). The spec still decides
        # context window, output cap and thinking; only the `model` field on the wire changes.
        through_gateway = bool(os.getenv("ANTHROPIC_BASE_URL"))
        self._api_model = os.getenv("ANTHROPIC_GATEWAY_MODEL") or (
            ANSWER_TASK if through_gateway else model_spec.api_model_name
        )

        self._effort = model_spec.thinking_config.effort  # e.g., "high"

        thinking_mode = f"adaptive (effort={self._effort})" if self._effort else "on-demand"

        self._logger.debug(
            f"[AnthropicLLM] Initialized model={self._api_model} ({model_spec.api_model_name}), "
            f"context={model_spec.context_window}, "
            f"max_output={model_spec.max_output_tokens}, "
            f"thinking={thinking_mode}"
        )

    def _prepare_schema(self, schema_json: dict[str, Any]) -> dict[str, Any]:
        # Every key required: Claude can skip an optional one, and an enum stays an enum
        # (the SDK's own transform_schema moves it into the description).
        return self._normalize_strict_schema(schema_json, keep_min_items=True)

    def _thinking_kwargs(self, thinking: bool, otherwise: str) -> dict[str, Any]:
        """The thinking parameters of a call; `output_config` holds the effort.

        🔴 Never "disabled": most Claude models from 5.5 on answer 400 to it, and the gateway
        drops it, so the model thought at its default effort (high). Less thinking is asked
        for as Anthropic says: the field left out, and `otherwise` as the effort.
        """
        if not thinking:
            return {"output_config": {"effort": otherwise}} if self._effort else {}
        kwargs: dict[str, Any] = {"thinking": {"type": "adaptive"}}
        if self._effort:
            kwargs["output_config"] = {"effort": self._effort}
        return kwargs

    async def _call_api(
        self,
        prompt: str,
        schema: type[T],
        schema_json: dict[str, Any],
        system_prompt: str,
        thinking: bool = False,
    ) -> T:
        kwargs = self._thinking_kwargs(thinking, otherwise="low")
        kwargs["output_config"] = {
            **kwargs.get("output_config", {}),
            "format": {"type": "json_schema", "schema": schema_json},
        }

        api_start = time.monotonic()
        response = await self._client.messages.create(
            model=self._api_model,
            max_tokens=self._model_spec.max_output_tokens,
            system=system_prompt,
            messages=[{"role": "user", "content": prompt}],
            **kwargs,
        )
        api_time = time.monotonic() - api_start

        if response.usage:
            self._logger.debug(
                f"[AnthropicLLM] API call in {api_time:.2f}s, "
                f"tokens: in={response.usage.input_tokens}, "
                f"out={response.usage.output_tokens}"
            )

        if response.stop_reason in _NO_ANSWER:
            raise LLMFatalError(
                f"Anthropic gave no whole answer (stop_reason={response.stop_reason})",
                provider=self._name,
            )

        # The answer is the last text block: a model may think, or say something, before it.
        texts = [block.text for block in response.content if block.type == "text"]
        if not texts:
            raise LLMTransientError(
                f"Anthropic returned no text (stop_reason={response.stop_reason})",
                provider=self._name,
            )
        return self._parse_json_response(texts[-1], schema)

    async def _call_api_chat(
        self,
        messages: list[dict],
        tools: list[dict],
        system_prompt: str,
        thinking: bool = False,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Anthropic tool calling with optional extended thinking."""
        # Convert tool defs and messages to Anthropic format
        anthropic_tools = self._convert_tool_defs(tools)
        anthropic_messages = _convert_messages_to_anthropic(messages)

        # Enable prompt caching
        cached_system = [
            {
                "type": "text",
                "text": system_prompt,
                "cache_control": {"type": "ephemeral"},
            }
        ]
        if anthropic_tools:
            anthropic_tools[-1]["cache_control"] = {"type": "ephemeral"}

        # Build API kwargs
        kwargs: dict[str, Any] = {
            "model": self._api_model,
            "max_tokens": max_tokens or self._model_spec.max_output_tokens,
            "system": cached_system,
            "messages": anthropic_messages,
            "tools": anthropic_tools,
        }

        # Several steps with tools: at "low" a model stops after fewer searches.
        kwargs.update(self._thinking_kwargs(thinking, otherwise="medium"))

        api_start = time.monotonic()
        response = await self._client.messages.create(**kwargs)
        api_time = time.monotonic() - api_start

        # Parse response content blocks
        thinking_parts, text_parts, tool_calls, thinking_signature = _parse_response_blocks(
            response.content
        )

        thinking_text = "\n".join(thinking_parts) if thinking_parts else None
        text = "\n".join(text_parts) if text_parts else None

        prompt_tokens = 0
        completion_tokens = 0
        cache_creation = 0
        cache_read = 0
        if response.usage:
            prompt_tokens = response.usage.input_tokens
            completion_tokens = response.usage.output_tokens
            cache_creation = getattr(response.usage, "cache_creation_input_tokens", 0) or 0
            cache_read = getattr(response.usage, "cache_read_input_tokens", 0) or 0
            self._logger.debug(
                f"[AnthropicLLM] Tool call in {api_time:.2f}s, "
                f"tokens: in={prompt_tokens}, out={completion_tokens}, "
                f"cache_create={cache_creation}, cache_read={cache_read}"
            )

        return LLMResponse(
            text=text,
            thinking=thinking_text,
            tool_calls=tool_calls,
            thinking_signature=thinking_signature,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cache_creation_input_tokens=cache_creation,
            cache_read_input_tokens=cache_read,
        )

    def _convert_tool_defs(self, tools: list[dict]) -> list[dict]:
        """Convert OpenAI-format tool definitions to Anthropic format."""
        anthropic_tools = []
        for tool in tools:
            func = tool["function"]
            schema = self._clean_schema_basic(func["parameters"])
            anthropic_tools.append(
                {
                    "name": func["name"],
                    "description": func.get("description", ""),
                    "input_schema": schema,
                }
            )
        return anthropic_tools

    async def close(self) -> None:
        """Close the Anthropic async client and release resources."""
        if self._client:
            await self._client.close()
            self._logger.debug("[AnthropicLLM] Client closed")


# ── Module-level helpers (reduce method complexity) ───────────────────


def _parse_response_blocks(
    content: list,
) -> tuple[list[str], list[str], list[LLMToolCall], str | None]:
    """Extract thinking parts, text parts, tool calls, and thinking signature.

    Returns the signature from the *last* thinking block so it can be sent
    back in multi-turn conversations (Anthropic requires it).
    """
    thinking_parts: list[str] = []
    text_parts: list[str] = []
    tool_calls: list[LLMToolCall] = []
    thinking_signature: str | None = None

    for block in content:
        if block.type == "thinking":
            thinking_parts.append(block.thinking)
            sig = getattr(block, "signature", None)
            if sig:
                thinking_signature = sig
        elif block.type == "text":
            text_parts.append(block.text)
        elif block.type == "tool_use":
            tool_input = block.input
            if isinstance(tool_input, str):
                tool_input = json.loads(tool_input)
            tool_calls.append(
                LLMToolCall(
                    id=block.id,
                    name=block.name,
                    arguments=tool_input,
                )
            )

    return thinking_parts, text_parts, tool_calls, thinking_signature


def _convert_messages_to_anthropic(messages: list[dict]) -> list[dict]:
    """Convert generic message format to Anthropic's content block format.

    Also merges consecutive user messages since Anthropic rejects consecutive
    same-role messages.
    """
    result: list[dict] = []

    i = 0
    while i < len(messages):
        msg = messages[i]
        role = msg.get("role", "")

        if role == "user":
            content = msg.get("content", "")
            if result and result[-1]["role"] == "user":
                _merge_user_content(result[-1], content)
            else:
                result.append({"role": "user", "content": content})

        elif role == "assistant":
            blocks = _build_assistant_blocks(msg)
            if blocks:
                result.append({"role": "assistant", "content": blocks})

        elif role == "tool":
            blocks, i = _batch_tool_results(messages, i)
            if result and result[-1]["role"] == "user":
                _merge_user_content(result[-1], blocks)
            else:
                result.append({"role": "user", "content": blocks})

        i += 1

    return result


def _merge_user_content(existing_msg: dict, new_content: str | list[dict]) -> None:
    """Merge new content into an existing user message."""
    prev = existing_msg["content"]

    if isinstance(prev, str):
        prev = [{"type": "text", "text": prev}]
    if isinstance(new_content, str):
        new_content = [{"type": "text", "text": new_content}]

    existing_msg["content"] = prev + new_content


def _build_assistant_blocks(msg: dict) -> list[dict]:
    """Build Anthropic content blocks from a generic assistant message."""
    content_blocks: list[dict] = []

    # Native thinking block — only include if we have the Anthropic signature.
    # Without a signature Anthropic rejects the request (HTTP 400).  This
    # happens on cross-provider fallback (e.g. Together → Anthropic) where
    # the reasoning text came from a non-Anthropic model.
    thinking = msg.get("_thinking")
    thinking_signature = msg.get("_thinking_signature")
    if thinking and thinking_signature:
        content_blocks.append(
            {"type": "thinking", "thinking": thinking, "signature": thinking_signature}
        )

    # Text content
    text = msg.get("content")
    if isinstance(text, str) and text:
        content_blocks.append({"type": "text", "text": text})
    elif isinstance(text, list):
        content_blocks.extend(text)

    for tc in msg.get("tool_calls", []):
        func = tc.get("function", {})
        arguments = func.get("arguments", {})
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {}
        content_blocks.append(
            {
                "type": "tool_use",
                "id": tc["id"],
                "name": func["name"],
                "input": arguments,
            }
        )

    return content_blocks


def _batch_tool_results(messages: list[dict], start_idx: int) -> tuple[list[dict], int]:
    """Batch consecutive tool result messages into one user message."""
    i = start_idx
    blocks = [
        {
            "type": "tool_result",
            "tool_use_id": messages[i].get("tool_call_id", ""),
            "content": messages[i].get("content", ""),
        }
    ]

    while i + 1 < len(messages) and messages[i + 1].get("role") == "tool":
        i += 1
        blocks.append(
            {
                "type": "tool_result",
                "tool_use_id": messages[i].get("tool_call_id", ""),
                "content": messages[i].get("content", ""),
            }
        )

    return blocks, i
