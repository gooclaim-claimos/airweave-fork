"""Tests for AnthropicLLM — mock the SDK client, not the network."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from pydantic import BaseModel

from airweave.adapters.llm.anthropic import AnthropicLLM
from airweave.adapters.llm.exceptions import (
    LLMFatalError,
    LLMProviderExhaustedError,
    LLMTransientError,
)
from airweave.adapters.llm.registry import LLMModelSpec, ThinkingConfig
from airweave.adapters.tokenizer.registry import TokenizerEncoding, TokenizerType
from airweave.core.gateway_tenant import set_gateway_tenant
from airweave.domains.search.classic.types import ClassicSearchStrategy

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_spec(effort: str | None = "high") -> LLMModelSpec:
    return LLMModelSpec(
        api_model_name="test-model",
        context_window=8192,
        max_output_tokens=2048,
        required_tokenizer_type=TokenizerType.TIKTOKEN,
        required_tokenizer_encoding=TokenizerEncoding.O200K_HARMONY,
        thinking_config=ThinkingConfig(
            param_name="adaptive_thinking",
            param_value=True,
            effort=effort,
        ),
    )


class _DummyOutput(BaseModel):
    key: str


def _make_block(block_type: str, **kwargs) -> MagicMock:
    """Create a mock Anthropic content block."""
    block = MagicMock()
    block.type = block_type
    for k, v in kwargs.items():
        setattr(block, k, v)
    return block


def _mock_response(
    content_blocks: list[MagicMock],
    input_tokens: int = 100,
    output_tokens: int = 50,
    cache_creation: int = 0,
    cache_read: int = 0,
) -> MagicMock:
    """Build a mock that mimics the Anthropic Messages response."""
    mock_resp = MagicMock()
    mock_resp.content = content_blocks
    mock_resp.usage = MagicMock(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=cache_creation,
        cache_read_input_tokens=cache_read,
    )
    return mock_resp


@pytest.fixture
def anthropic_llm():
    """Instantiate AnthropicLLM with a patched settings object."""
    with patch("airweave.adapters.llm.anthropic.settings") as mock_settings:
        mock_settings.ANTHROPIC_API_KEY = "test-key"
        llm = AnthropicLLM(model_spec=_make_spec(), max_retries=0)
        yield llm


# ═══════════════════════════════════════════════════════════════════════════
# ANTHROPIC_BASE_URL routing (Gooclaim patch — LLM gateway support)
# ═══════════════════════════════════════════════════════════════════════════


def test_defaults_to_real_anthropic_when_base_url_unset(monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    with patch("airweave.adapters.llm.anthropic.settings") as mock_settings:
        mock_settings.ANTHROPIC_API_KEY = "test-key"
        llm = AnthropicLLM(model_spec=_make_spec(), max_retries=0)
    assert str(llm._client.base_url) == "https://api.anthropic.com"


def test_honors_anthropic_base_url_for_gateway_routing(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://litellm.internal:4000/anthropic")
    with patch("airweave.adapters.llm.anthropic.settings") as mock_settings:
        mock_settings.ANTHROPIC_API_KEY = "test-key"
        llm = AnthropicLLM(model_spec=_make_spec(), max_retries=0)
    assert str(llm._client.base_url) == "http://litellm.internal:4000/anthropic/"


def test_present_but_empty_base_url_falls_back_to_real_anthropic(monkeypatch) -> None:
    """A present-but-empty env var must not crash the client.

    Same gotcha the embedder's OPENAI_BASE_URL handling guards against
    (confirmed live 2026-09-10, T194).
    """
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "")
    with patch("airweave.adapters.llm.anthropic.settings") as mock_settings:
        mock_settings.ANTHROPIC_API_KEY = "test-key"
        llm = AnthropicLLM(model_spec=_make_spec(), max_retries=0)
    assert str(llm._client.base_url) == "https://api.anthropic.com"


# ═══════════════════════════════════════════════════════════════════════════
# structured_output tests
# ═══════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_structured_output_asks_for_a_schema_and_never_forces_a_tool(
    anthropic_llm: AnthropicLLM,
) -> None:
    """Claude 5.5 and later answer 400 to a forced tool (seen live, 2026-12-27)."""
    create = AsyncMock(return_value=_mock_response([_make_block("text", text='{"key": "value"}')]))
    anthropic_llm._client.messages.create = create

    result = await anthropic_llm.structured_output("test prompt", _DummyOutput, "sys")

    assert result == _DummyOutput(key="value")
    sent = create.call_args.kwargs
    assert "tool_choice" not in sent and "tools" not in sent
    assert "thinking" not in sent  # "disabled" is a 400 from Claude 5.5 on
    assert sent["output_config"] == {
        "effort": "low",
        "format": {
            "type": "json_schema",
            "schema": {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
                "additionalProperties": False,
            },
        }
    }


@pytest.mark.asyncio
async def test_structured_output_can_think_and_keeps_the_schema(
    anthropic_llm: AnthropicLLM,
) -> None:
    """The answer is the last text block; the effort stands beside the schema."""
    blocks = [
        _make_block("thinking", thinking="hm"),
        _make_block("text", text="Here is the plan."),
        _make_block("text", text='{"key": "value"}'),
    ]
    create = AsyncMock(return_value=_mock_response(blocks))
    anthropic_llm._client.messages.create = create

    result = await anthropic_llm.structured_output("q", _DummyOutput, "sys", thinking=True)

    assert result.key == "value"
    sent = create.call_args.kwargs
    assert sent["thinking"] == {"type": "adaptive"}
    assert sent["output_config"]["effort"] == "high"
    assert sent["output_config"]["format"]["type"] == "json_schema"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("blocks", "says"),
    [
        ([], "returned no text"),
        ([_make_block("text", text='{"key": "cut o')], "invalid JSON"),
        ([_make_block("text", text='{"other": 1}')], "Failed to parse"),
    ],
)
async def test_structured_output_without_a_usable_answer_raises(
    anthropic_llm: AnthropicLLM, blocks: list[MagicMock], says: str
) -> None:
    anthropic_llm._client.messages.create = AsyncMock(return_value=_mock_response(blocks))

    with pytest.raises(LLMProviderExhaustedError, match=says):
        await anthropic_llm.structured_output("q", _DummyOutput, "sys")


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
async def test_a_refused_or_cut_answer_is_named_and_not_asked_for_again(
    anthropic_llm: AnthropicLLM, stop: str
) -> None:
    response = _mock_response([_make_block("text", text="I can't")])
    response.stop_reason = stop
    create = AsyncMock(return_value=response)
    anthropic_llm._client.messages.create = create
    anthropic_llm._max_retries = 3

    with pytest.raises(LLMFatalError, match=stop):
        await anthropic_llm.structured_output("q", _DummyOutput, "sys")
    assert create.call_count == 1


@pytest.mark.asyncio
async def test_a_wrong_plan_is_reported_without_the_users_words(
    anthropic_llm: AnthropicLLM, caplog: pytest.LogCaptureFixture
) -> None:
    condition = {"field": "created_at", "operator": "equals", "value": "Ravi Kumar diabetes"}
    plan = {"query": {"primary": "q", "variations": []}, "retrieval_strategy": "hybrid"}
    plan["filter_groups"] = [{"conditions": [condition]}]
    anthropic_llm._client.messages.create = AsyncMock(
        return_value=_mock_response([_make_block("text", text=json.dumps(plan))])
    )

    with pytest.raises(LLMProviderExhaustedError, match="filter_groups.0.conditions.0") as error:
        await anthropic_llm.structured_output("q", ClassicSearchStrategy, "sys")
    assert "Ravi" not in str(error.value) + caplog.text


def test_the_search_plan_is_a_schema_claude_takes(anthropic_llm: AnthropicLLM) -> None:
    """What the API refuses must not come into the plan's schema: a backup would answer it."""
    refused = {"oneOf", "not", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}
    refused |= {"multipleOf", "maxItems", "uniqueItems", "patternProperties", "prefixItems"}

    def objects(node: Any) -> Iterator[dict[str, Any]]:
        if isinstance(node, dict):
            yield node
            for value in node.values():
                yield from objects(value)
        elif isinstance(node, list):
            for value in node:
                yield from objects(value)

    schema = anthropic_llm._prepare_schema(ClassicSearchStrategy.model_json_schema())
    for node in objects(schema):
        assert not refused & node.keys()
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert node["required"] == list(node["properties"])
    assert schema["$defs"]["FilterGroup"]["properties"]["conditions"]["minItems"] == 1
    assert schema["$defs"]["RetrievalStrategy"]["enum"] == ["semantic", "keyword", "hybrid"]


# ═══════════════════════════════════════════════════════════════════════════
# chat tests
# ═══════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_chat_returns_tool_calls(anthropic_llm: AnthropicLLM) -> None:
    """chat() extracts tool_use blocks into LLMResponse.tool_calls."""
    tool_block = _make_block(
        "tool_use",
        name="search",
        input={"query": "hello"},
        id="tc-1",
    )
    anthropic_llm._client.messages.create = AsyncMock(return_value=_mock_response([tool_block]))

    result = await anthropic_llm.chat(
        messages=[{"role": "user", "content": "hi"}],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "search",
                    "description": "Search",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
        system_prompt="sys",
    )

    assert len(result.tool_calls) == 1
    assert result.tool_calls[0].name == "search"
    assert result.tool_calls[0].arguments == {"query": "hello"}
    assert result.prompt_tokens == 100
    assert result.completion_tokens == 50


@pytest.mark.asyncio
async def test_chat_without_thinking_says_medium_effort_never_disabled(anthropic_llm: AnthropicLLM) -> None:
    """Most Claude models from 5.5 on answer 400 to thinking: {type: disabled}."""
    mock_create = AsyncMock(return_value=_mock_response([_make_block("text", text="hi")]))
    anthropic_llm._client.messages.create = mock_create

    await anthropic_llm.chat(
        messages=[{"role": "user", "content": "hi"}],
        tools=[],
        system_prompt="sys",
        thinking=False,
    )

    call_kwargs = mock_create.call_args.kwargs
    assert "thinking" not in call_kwargs
    assert call_kwargs["output_config"] == {"effort": "medium"}


@pytest.mark.asyncio
async def test_chat_thinking_enabled(anthropic_llm: AnthropicLLM) -> None:
    """When thinking=True, kwargs include thinking: {type: adaptive} and effort."""
    mock_create = AsyncMock(return_value=_mock_response([_make_block("text", text="hi")]))
    anthropic_llm._client.messages.create = mock_create

    await anthropic_llm.chat(
        messages=[{"role": "user", "content": "hi"}],
        tools=[],
        system_prompt="sys",
        thinking=True,
    )

    call_kwargs = mock_create.call_args.kwargs
    assert call_kwargs["thinking"] == {"type": "adaptive"}
    assert call_kwargs["output_config"] == {"effort": "high"}


@pytest.mark.asyncio
async def test_chat_with_thinking_blocks(anthropic_llm: AnthropicLLM) -> None:
    """chat() populates LLMResponse.thinking from thinking content blocks."""
    thinking_block = _make_block("thinking", thinking="Let me reason about this...")
    tool_block = _make_block(
        "tool_use",
        name="search",
        input={"query": "test"},
        id="tc-1",
    )
    anthropic_llm._client.messages.create = AsyncMock(
        return_value=_mock_response([thinking_block, tool_block])
    )

    result = await anthropic_llm.chat(
        messages=[{"role": "user", "content": "hi"}],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "search",
                    "description": "Search",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
        system_prompt="sys",
        thinking=True,
    )

    assert result.thinking == "Let me reason about this..."
    assert len(result.tool_calls) == 1


@pytest.mark.asyncio
async def test_chat_cache_tokens(anthropic_llm: AnthropicLLM) -> None:
    """chat() reports cache_creation and cache_read tokens from usage."""
    anthropic_llm._client.messages.create = AsyncMock(
        return_value=_mock_response(
            [_make_block("text", text="ok")],
            cache_creation=500,
            cache_read=1200,
        )
    )

    result = await anthropic_llm.chat(
        messages=[{"role": "user", "content": "hi"}],
        tools=[],
        system_prompt="sys",
    )

    assert result.cache_creation_input_tokens == 500
    assert result.cache_read_input_tokens == 1200


@pytest.mark.asyncio
async def test_convert_tool_defs(anthropic_llm: AnthropicLLM) -> None:
    """_convert_tool_defs transforms OpenAI-format tools to Anthropic format."""
    openai_tools = [
        {
            "type": "function",
            "function": {
                "name": "my_tool",
                "description": "Does stuff",
                "parameters": {
                    "type": "object",
                    "title": "MyTool",
                    "properties": {"x": {"type": "string", "title": "X"}},
                },
            },
        }
    ]

    result = anthropic_llm._convert_tool_defs(openai_tools)

    assert len(result) == 1
    assert result[0]["name"] == "my_tool"
    assert result[0]["description"] == "Does stuff"
    # title should be stripped by _clean_schema_basic
    assert "title" not in result[0]["input_schema"]
    assert "title" not in result[0]["input_schema"]["properties"]["x"]


# ---------------------------------------------------------------------------
# _parse_response_blocks
# ---------------------------------------------------------------------------


def _block(**kwargs):
    """Create a mock content block with explicit attributes (not MagicMock auto-attrs)."""
    b = MagicMock()
    for k, v in kwargs.items():
        # Use property to avoid MagicMock wrapping string values
        type(b).__dict__  # force init
        object.__setattr__(b, k, v)
    return b


def test_parse_response_blocks_text_and_tool_use():
    """Mixed response with text + tool_use blocks parsed correctly."""
    from airweave.adapters.llm.anthropic import _parse_response_blocks

    text_block = MagicMock()
    text_block.type = "text"
    text_block.text = "I'll search for that."

    tool_block = MagicMock()
    tool_block.type = "tool_use"
    tool_block.id = "tc-1"
    tool_block.name = "search"
    tool_block.input = {"query": "test"}

    thinking_parts, text_parts, tool_calls, sig = _parse_response_blocks([text_block, tool_block])

    assert thinking_parts == []
    assert text_parts == ["I'll search for that."]
    assert len(tool_calls) == 1
    assert tool_calls[0].name == "search"
    assert tool_calls[0].arguments == {"query": "test"}
    assert sig is None


def test_parse_response_blocks_thinking_and_tool_use():
    """Response with thinking + tool_use blocks (no text)."""
    from airweave.adapters.llm.anthropic import _parse_response_blocks

    think_block = MagicMock(spec=["type", "thinking"])
    think_block.type = "thinking"
    think_block.thinking = "Let me reason about this..."

    tool_block = MagicMock()
    tool_block.type = "tool_use"
    tool_block.id = "tc-1"
    tool_block.name = "read"
    tool_block.input = {"entity_ids": ["e1"]}

    thinking_parts, text_parts, tool_calls, sig = _parse_response_blocks([think_block, tool_block])

    assert thinking_parts == ["Let me reason about this..."]
    assert text_parts == []
    assert len(tool_calls) == 1
    assert sig is None


def test_parse_response_blocks_string_tool_input():
    """tool_use block with string input (needs JSON parsing)."""
    from airweave.adapters.llm.anthropic import _parse_response_blocks

    tool_block = MagicMock()
    tool_block.type = "tool_use"
    tool_block.id = "tc-1"
    tool_block.name = "count"
    tool_block.input = '{"filter_groups": []}'

    _, _, tool_calls, _ = _parse_response_blocks([tool_block])

    assert tool_calls[0].arguments == {"filter_groups": []}


def test_parse_response_blocks_extracts_signature():
    """Signature is extracted from thinking blocks when present."""
    from airweave.adapters.llm.anthropic import _parse_response_blocks

    think_block = MagicMock()
    think_block.type = "thinking"
    think_block.thinking = "Let me think..."
    think_block.signature = "sig_abc123"

    tool_block = MagicMock()
    tool_block.type = "tool_use"
    tool_block.id = "tc-1"
    tool_block.name = "search"
    tool_block.input = {"query": "test"}

    thinking_parts, _, _, sig = _parse_response_blocks([think_block, tool_block])

    assert thinking_parts == ["Let me think..."]
    assert sig == "sig_abc123"


# ---------------------------------------------------------------------------
# _build_assistant_blocks — thinking signature handling
# ---------------------------------------------------------------------------


def test_build_assistant_blocks_with_signature():
    """Thinking block is included when signature is present."""
    from airweave.adapters.llm.anthropic import _build_assistant_blocks

    msg = {
        "role": "assistant",
        "content": "text",
        "_thinking": "I should search...",
        "_thinking_signature": "sig_abc123",
        "tool_calls": [],
    }

    blocks = _build_assistant_blocks(msg)

    thinking_blocks = [b for b in blocks if b["type"] == "thinking"]
    assert len(thinking_blocks) == 1
    assert thinking_blocks[0]["thinking"] == "I should search..."
    assert thinking_blocks[0]["signature"] == "sig_abc123"


def test_build_assistant_blocks_without_signature_skips_thinking():
    """Thinking block is skipped when signature is missing (cross-provider fallback)."""
    from airweave.adapters.llm.anthropic import _build_assistant_blocks

    msg: dict[str, Any] = {
        "role": "assistant",
        "content": "text",
        "_thinking": "Together AI reasoning text...",
        "_thinking_signature": None,
        "tool_calls": [],
    }

    blocks = _build_assistant_blocks(msg)

    thinking_blocks = [b for b in blocks if b["type"] == "thinking"]
    assert len(thinking_blocks) == 0
    # Text content should still be present
    text_blocks = [b for b in blocks if b["type"] == "text"]
    assert len(text_blocks) == 1


def test_build_assistant_blocks_no_thinking_at_all():
    """No thinking block when _thinking is None."""
    from airweave.adapters.llm.anthropic import _build_assistant_blocks

    msg: dict[str, Any] = {
        "role": "assistant",
        "content": "just text",
        "_thinking": None,
        "_thinking_signature": None,
        "tool_calls": [],
    }

    blocks = _build_assistant_blocks(msg)

    thinking_blocks = [b for b in blocks if b["type"] == "thinking"]
    assert len(thinking_blocks) == 0


def test_cross_provider_fallback_conversation():
    """Full conversation from Together (no sig) converts cleanly for Anthropic."""
    from airweave.adapters.llm.anthropic import _convert_messages_to_anthropic

    messages = [
        {"role": "user", "content": "find tasks"},
        {
            "role": "assistant",
            "content": None,
            "_thinking": "Together reasoning: I should search for tasks...",
            "_thinking_signature": None,
            "tool_calls": [
                {
                    "id": "tc-1",
                    "type": "function",
                    "function": {"name": "search", "arguments": '{"query": "tasks"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "tc-1", "content": "Found 4 results"},
    ]

    result = _convert_messages_to_anthropic(messages)

    # Assistant message should have tool_use but NO thinking block
    assistant_msg = result[1]
    assert assistant_msg["role"] == "assistant"
    thinking_blocks = [b for b in assistant_msg["content"] if b.get("type") == "thinking"]
    assert len(thinking_blocks) == 0
    tool_blocks = [b for b in assistant_msg["content"] if b.get("type") == "tool_use"]
    assert len(tool_blocks) == 1


def test_anthropic_conversation_preserves_thinking():
    """Conversation from Anthropic (with sig) preserves thinking blocks."""
    from airweave.adapters.llm.anthropic import _convert_messages_to_anthropic

    messages = [
        {"role": "user", "content": "find tasks"},
        {
            "role": "assistant",
            "content": None,
            "_thinking": "Let me search for tasks...",
            "_thinking_signature": "sig_from_claude_abc123",
            "tool_calls": [
                {
                    "id": "tc-1",
                    "type": "function",
                    "function": {"name": "search", "arguments": '{"query": "tasks"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "tc-1", "content": "Found 4 results"},
    ]

    result = _convert_messages_to_anthropic(messages)

    assistant_msg = result[1]
    thinking_blocks = [b for b in assistant_msg["content"] if b.get("type") == "thinking"]
    assert len(thinking_blocks) == 1
    assert thinking_blocks[0]["signature"] == "sig_from_claude_abc123"


# ---------------------------------------------------------------------------
# _convert_messages_to_anthropic
# ---------------------------------------------------------------------------


def test_convert_messages_merges_consecutive_user():
    """Consecutive user messages are merged (Anthropic requirement)."""
    from airweave.adapters.llm.anthropic import _convert_messages_to_anthropic

    messages = [
        {"role": "user", "content": "Hello"},
        {"role": "user", "content": "Can you search?"},
    ]

    result = _convert_messages_to_anthropic(messages)

    assert len(result) == 1
    assert result[0]["role"] == "user"


# ═══════════════════════════════════════════════════════════════════════════
# Gooclaim (T418) — through the gateway: the alias on the wire + the tenant
# ═══════════════════════════════════════════════════════════════════════════


def _wire_llm(monkeypatch, *, base_url: str | None, gateway_model: str | None):
    """A REAL AsyncAnthropic client whose transport records what leaves for the wire."""
    env = (("ANTHROPIC_BASE_URL", base_url), ("ANTHROPIC_GATEWAY_MODEL", gateway_model))
    for name, value in env:
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append({"headers": request.headers, "body": json.loads(request.content)})
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "x",
                "content": [{"type": "text", "text": '{"key": "v"}'}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    with patch("airweave.adapters.llm.anthropic.settings") as mock_settings:
        mock_settings.ANTHROPIC_API_KEY = "test-key"
        llm = AnthropicLLM(model_spec=_make_spec(), max_retries=0)
    llm._client._client._transport = httpx.MockTransport(handler)
    return llm, sent


@pytest.fixture
def _tenant():
    set_gateway_tenant("0e2b24f0-e6e3-4161-be0f-5a8164aa01a5")
    yield "0e2b24f0-e6e3-4161-be0f-5a8164aa01a5"
    set_gateway_tenant(None)


@pytest.mark.asyncio
async def test_through_the_gateway_the_search_call_asks_for_the_task_and_names_the_tenant(
    monkeypatch, _tenant
) -> None:
    llm, sent = _wire_llm(
        monkeypatch, base_url="http://gateway:4000", gateway_model="knowledge.other"
    )
    result = await llm.structured_output(prompt="q", schema=_DummyOutput, system_prompt="s")
    assert result.key == "v"
    assert sent[-1]["body"]["model"] == "knowledge.other"
    assert sent[-1]["headers"]["x-litellm-customer-id"] == _tenant


@pytest.mark.asyncio
async def test_the_agentic_chat_call_asks_for_the_task_too(monkeypatch, _tenant) -> None:
    llm, sent = _wire_llm(
        monkeypatch, base_url="http://gateway:4000", gateway_model="knowledge.other"
    )
    await llm.chat(messages=[{"role": "user", "content": "q"}], tools=[], system_prompt="s")
    assert sent[-1]["body"]["model"] == "knowledge.other"
    assert sent[-1]["headers"]["x-litellm-customer-id"] == _tenant


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "asked"), [("http://gateway:4000", "knowledge.answer"), (None, "test-model")]
)
async def test_with_no_name_given_the_gateway_gets_the_task_and_anthropic_the_model(
    monkeypatch, _tenant, base_url: str | None, asked: str
) -> None:
    llm, sent = _wire_llm(monkeypatch, base_url=base_url, gateway_model=None)
    await llm.structured_output(prompt="q", schema=_DummyOutput, system_prompt="s")
    assert sent[-1]["body"]["model"] == asked


@pytest.mark.asyncio
async def test_the_tenant_is_never_sent_to_anthropic_called_directly(monkeypatch, _tenant) -> None:
    llm, sent = _wire_llm(monkeypatch, base_url=None, gateway_model=None)
    await llm.structured_output(prompt="q", schema=_DummyOutput, system_prompt="s")
    assert "x-litellm-customer-id" not in sent[-1]["headers"]
