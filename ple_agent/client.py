"""Multi-provider streaming OpenAI-compatible client for PLE models.

Supports all 11 Google-sponsored models (Gemini 4 Neon/Carbon/Hydrogen/Argon,
Claude Opus 5.5, Gemini 3.8 Flash, GLM 5.2, gpt-oss 120B, Gemma 4 26B, Llama 4
Maverick) as well as Responses API fallback.

Adapted from streaming accumulation and provider-compatibility patterns in
google-research/ple `sample_submissions/custom-openai/serve.py` (Apache-2.0).
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
import types
from typing import Any

import openai
import taskbridge

from ple_agent.config import Config

RETRY_WAITS = (5, 15, 30, 60, 120)
MIN_OUTPUT = 1024
UNREAD_KEEP = 600
CONTEXT_MARGIN = 1024

RESPONSES_MODELS = ("gpt-6",)
RESPONSES_ONLY = re.compile(
    r"/v1/responses|not supported.{0,80} in /v1/chat/completions"
)
CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
WINDOW_RE = re.compile(
    r"maximum context length (?:is |of )?(\d+)"
    r"|context (?:window|length|size)(?: limit)?(?: is| of)? (\d+)"
    r"|tokens? > (\d+) maximum|maximum number of tokens allowed \((\d+)\)"
    r"|maximum prompt length is (\d+)",
    re.I,
)
PROMPT_RE = re.compile(
    r"(\d+) input tokens|(\d+) in the messages|prompt is too long: (\d+)"
    r"|input token count \((\d+)\)|request contains (\d+) tokens",
    re.I,
)
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support|not"
    r" (allowed|permitted)|extra (inputs|fields)|unexpected",
    re.I,
)
IMAGE_UNSUPPORTED = re.compile(
    r"image_url|image input|does not support.{0,30}image|vision|multimodal"
    r"|media_type|cannot process image|invalid image",
    re.I,
)
_IMAGE_ESTIMATE_PLACEHOLDER = "x" * 6400  # ~1,600 tokens per image block
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}
BAD_REQUEST = frozenset({
    "invalid_request_error",
    "context_length_exceeded",
    "invalid_value",
    "invalid_prompt",
})


class OutOfTime(Exception):
  """Raised when waiting to retry a failed model call would exceed budget."""


class CutOff(asyncio.TimeoutError):
  """Raised when a streamed reply hits its step or task deadline."""


class StreamBadRequest(openai.OpenAIError):
  """Raised when an SSE stream reports a non-retryable 400-equivalent error."""


class StreamCut(openai.OpenAIError):
  """Raised when an SSE stream terminates before reporting a finish reason."""


def _build_stream_retry_errors() -> tuple[type[BaseException], ...]:
  errs: list[type[BaseException]] = [openai.APIError, StreamCut, OSError]
  for mod_name in ("httpx", "httpx2"):
    try:
      mod = importlib.import_module(mod_name)
    except ImportError:
      continue
    http_err = getattr(mod, "HTTPError", None)
    if (
        isinstance(http_err, type)
        and issubclass(http_err, BaseException)
        and http_err not in errs
    ):
      errs.append(http_err)
  return tuple(errs)


_STREAM_RETRY_ERRORS: tuple[type[BaseException], ...] = _build_stream_retry_errors()


def clip_text(text: str, limit: int) -> str:
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} characters cut ...]\n"
      f"{text[-(limit - head):]}"
  )


_HARMONY_FINAL_RE = re.compile(
    r"<\|channel\|>\s*final\s*<\|message\|>", re.I
)
_HARMONY_STOP_RE = re.compile(
    r"<\|(?:end|return|call|start|channel|message|constrain)\|>"
)


def visible_text(text: str) -> str:
  cleaned = re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S)
  if "<|channel|>" in cleaned:
    matches = list(_HARMONY_FINAL_RE.finditer(cleaned))
    if not matches:
      return ""
    cleaned = _HARMONY_STOP_RE.split(cleaned[matches[-1].end():], maxsplit=1)[0]
  else:
    cleaned = _HARMONY_STOP_RE.sub("", cleaned)
  return cleaned.strip()


def has_harmony_leak(text: str) -> bool:
  return bool(text and "<|channel|>" in text and not visible_text(text))


def parse_tool_arguments(call: dict[str, Any]) -> dict[str, Any] | str:
  """Parses JSON tool arguments and canonicalizes `call["arguments"]` in place."""
  def reject(constant: str) -> None:
    raise ValueError(f"{constant} is not valid JSON")

  try:
    args = json.loads(call["arguments"] or "{}", parse_constant=reject)
    if not isinstance(args, dict):
      raise ValueError("arguments must be a JSON object")
    call["arguments"] = (
        json.dumps(args, ensure_ascii=False)
        .encode("utf-8", "replace")
        .decode("utf-8")
    )
    return args
  except ValueError as exc:
    call["arguments"] = "{}"
    return f"error: invalid JSON object arguments ({exc}); retry the tool call"


def _extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
  fields = getattr(part, "model_extra", None) or {}
  return {k: v for k, v in fields.items() if k not in known and v is not None}


def _thinking_blocks(
    blocks: list[dict[str, Any]], new: list[Any]
) -> list[dict[str, Any]]:
  out = [dict(b) for b in blocks]
  for b in new:
    if not isinstance(b, dict):
      continue
    last = out[-1] if out else None
    if (
        last is None
        or last.get("signature")
        or last.get("data")
        or b.get("data")
        or last.get("type") != b.get("type")
    ):
      out.append(dict(b))
      continue
    last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
    if b.get("signature"):
      last["signature"] = b["signature"]
  return out


def _merged(old: Any, new: Any, key: str = "") -> Any:
  if key == "thinking_blocks" and isinstance(new, list):
    return _thinking_blocks(old if isinstance(old, list) else [], new)
  if isinstance(old, dict) and isinstance(new, dict):
    return {**old, **{k: _merged(old.get(k), v, k) for k, v in new.items()}}
  if isinstance(old, list) and isinstance(new, list):
    return old + new
  return new


def _signed_block(block: Any) -> bool:
  return isinstance(block, dict) and bool(
      block.get("signature") or block.get("data")
  )


def _drop_unsigned_thinking(message: dict[str, Any]) -> dict[str, Any]:
  if isinstance(message.get("thinking_blocks"), list):
    message["thinking_blocks"] = [
        b for b in message["thinking_blocks"] if _signed_block(b)
    ]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(fields.get("thinking_blocks"), list):
    message["provider_specific_fields"] = {
        **fields,
        "thinking_blocks": [
            b for b in fields["thinking_blocks"] if _signed_block(b)
        ],
    }
  return message


def strip_images_from_messages(
    messages: list[dict[str, Any]],
    reason: str = (
        "[image omitted: model endpoint does not support image_url input;"
        " inspect via bash/python3]"
    ),
) -> int:
  """Replaces `image_url` blocks inside multimodal list content with text placeholders."""
  replaced = 0
  for m in messages:
    content = m.get("content")
    if not isinstance(content, list):
      continue
    new_blocks: list[Any] = []
    changed = False
    for blk in content:
      if isinstance(blk, dict) and blk.get("type") == "image_url":
        new_blocks.append({"type": "text", "text": reason})
        replaced += 1
        changed = True
      else:
        new_blocks.append(blk)
    if changed:
      m["content"] = new_blocks
  return replaced


def normalize_message_roles(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Merges consecutive `user` messages without mutating inputs (strict API alternation)."""
  if not messages:
    return []
  out: list[dict[str, Any]] = []
  for msg in messages:
    if out and out[-1].get("role") == "user" and msg.get("role") == "user":
      prev_c = out[-1].get("content")
      cur_c = msg.get("content")
      if isinstance(prev_c, str) and isinstance(cur_c, str):
        merged_c: Any = "\n\n".join(s for s in (prev_c, cur_c) if s)
      else:
        blocks: list[Any] = []
        for side in (prev_c, cur_c):
          if isinstance(side, list):
            blocks.extend(side)
          elif isinstance(side, str) and side:
            blocks.append({"type": "text", "text": side})
          elif side is not None and side != "":
            blocks.append({"type": "text", "text": str(side)})
        merged_c = blocks
      out[-1] = {**out[-1], "content": merged_c}
    else:
      out.append(msg)
  return out


def mark_claude_cache(
    messages: list[dict[str, Any]], is_claude: bool
) -> list[dict[str, Any]]:
  """Marks system prompt, static instruction/preflight, and newest message for Claude caching."""
  if not is_claude or not messages:
    return messages
  out = list(messages)
  # Up to 3 breakpoints ({0, 1, len-1}, within Anthropic's 4-breakpoint cap; Paper 2 Hermes system_and_3).
  bp_indices = {0, len(out) - 1}
  if len(out) > 2:
    bp_indices.add(1)
  for idx in bp_indices:
    m = out[idx]
    content = m.get("content")
    if isinstance(content, str) and content:
      out[idx] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    elif isinstance(content, list) and content:
      blocks = list(content)
      last = blocks[-1]
      if isinstance(last, dict):
        blocks[-1] = {**last, "cache_control": {"type": "ephemeral"}}
        out[idx] = {**m, "content": blocks}
      else:
        out[idx] = {**m, "cache_control": {"type": "ephemeral"}}
    else:
      out[idx] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


def stream_error(error: Any) -> openai.OpenAIError:
  def field(name: str) -> Any:
    return error.get(name) if isinstance(error, dict) else getattr(error, name, None)

  message = str(field("message") or "")
  named = {field("type"), field("code")} & BAD_REQUEST
  if named or CONTEXT_FULL.search(message):
    return StreamBadRequest(message)
  return StreamCut(f"stream error: {message}")


def response_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  items: list[dict[str, Any]] = []
  for m in normalize_message_roles(messages):
    if m["role"] == "tool":
      items.append({
          "type": "function_call_output",
          "call_id": m["tool_call_id"],
          "output": m["content"],
      })
    elif m["role"] != "assistant":
      content = m["content"]
      if isinstance(content, list):
        mapped: list[dict[str, Any]] = []
        for blk in content:
          if not isinstance(blk, dict):
            mapped.append({"type": "input_text", "text": str(blk)})
          elif blk.get("type") == "text":
            mapped.append({"type": "input_text", "text": str(blk.get("text", ""))})
          elif blk.get("type") == "image_url":
            iu = blk.get("image_url")
            url = iu.get("url", "") if isinstance(iu, dict) else str(iu or "")
            mapped.append({"type": "input_image", "image_url": url})
          else:
            mapped.append(blk)
        items.append({"role": m["role"], "content": mapped})
      else:
        items.append({"role": m["role"], "content": content})
    elif "output_items" in m:
      calls = iter(m.get("tool_calls") or [])
      for item in m["output_items"]:
        call = next(calls, None) if item.get("type") == "function_call" else None
        if call:
          item = {
              **item,
              "call_id": call["id"],
              "name": call["function"]["name"],
              "arguments": call["function"]["arguments"],
          }
        items.append(item)
    else:
      if m.get("content"):
        items.append({"role": "assistant", "content": m["content"]})
      for c in m.get("tool_calls") or []:
        items.append({
            "type": "function_call",
            "call_id": c["id"],
            "name": c["function"]["name"],
            "arguments": c["function"]["arguments"],
        })
  return items


def _chat_usage(usage: Any) -> Any:
  if usage is None:
    return None
  details = getattr(usage, "input_tokens_details", None)
  return types.SimpleNamespace(
      prompt_tokens=usage.input_tokens or 0,
      completion_tokens=usage.output_tokens or 0,
      prompt_tokens_details=types.SimpleNamespace(
          cached_tokens=getattr(details, "cached_tokens", 0) or 0
      ),
  )


class Reply:
  """Accumulates streamed chat completion deltas, tool calls, and provider extras."""

  def __init__(self) -> None:
    self.text = ""
    self.reasoning = ""
    self.calls: dict[int, dict[str, Any]] = {}
    self.usage: Any = None
    self.finish: str | None = None
    self.extra: dict[str, Any] = {}
    self._by_index: dict[int, int] = {}
    self._by_id: dict[str, int] = {}
    self._last: int | None = None

  def add_call(self, part: Any) -> None:
    index = getattr(part, "index", None)
    call_id = getattr(part, "id", None) or ""
    function = getattr(part, "function", None)
    name = (getattr(function, "name", None) or "") if function else ""
    key = self._by_index.get(index) if index is not None else None
    if key is not None and call_id and self.calls[key]["id"] not in ("", call_id):
      key = None
    if key is not None and not call_id and name and self._another_call(self.calls[key], name):
      key = None
    if key is None and call_id:
      key = self._by_id.get(call_id)
    if (
        key is None
        and index is None
        and not call_id
        and self._last is not None
        and not (name and self._another_call(self.calls[self._last], name))
    ):
      key = self._last
    if key is None:
      key = len(self.calls)
      self.calls[key] = {
          "id": "",
          "name": "",
          "arguments": "",
          "extra": {},
          "function_extra": {},
      }
    if index is not None:
      self._by_index[index] = key
    if call_id:
      self._by_id[call_id] = key
    call = self.calls[key]
    call["id"] = call["id"] or call_id
    call["name"] = call["name"] or name
    call["arguments"] += (
        (getattr(function, "arguments", None) or "") if function else ""
    )
    call["extra"] = _merged(call["extra"], _extra_fields(part, CALL_FIELDS))
    if function:
      call["function_extra"] = _merged(
          call["function_extra"], _extra_fields(function, FUNCTION_FIELDS)
      )
    self._last = key

  @staticmethod
  def _another_call(call: dict[str, Any], name: str) -> bool:
    if not call["name"]:
      return False
    if name != call["name"]:
      return True
    try:
      return isinstance(json.loads(call["arguments"]), dict)
    except ValueError:
      return False

  def message(self) -> dict[str, Any]:
    msg: dict[str, Any] = {
        **self.extra,
        "role": "assistant",
        "content": self.text or None,
    }
    if self.calls:
      msg["tool_calls"] = [
          {
              **c["extra"],
              "id": c["id"],
              "type": "function",
              "function": {
                  **c["function_extra"],
                  "name": c["name"],
                  "arguments": c["arguments"],
              },
          }
          for c in self.calls.values()
      ]
    if self.reasoning:
      msg["reasoning_content"] = self.reasoning
    return _drop_unsigned_thinking(msg)


class ModelClient:
  """Stateful streaming client handling retries, 400 recovery, and context compaction."""

  def __init__(self, session: taskbridge.Session, config: Config) -> None:
    self.session = session
    self.config = config
    self.sdk = openai.AsyncOpenAI(
        base_url=config.model_base_url or None,
        api_key=config.model_api_key,
        max_retries=0,
        timeout=1800,
    )
    self.output_ceiling = config.max_output_tokens
    self.max_output = self.output_ceiling
    self.context_window: int | None = None
    self.prompt_tokens = 0
    self._conv_tokens: dict[int, int] = {}
    self.token_limit = "max_completion_tokens"
    self.allow_effort = True
    self.allow_images = True
    self.responses = config.model_name.lower().startswith(RESPONSES_MODELS)
    self.total_calls = 0
    self.total_input_tokens = 0
    self.total_output_tokens = 0
    self.total_cache_read_tokens = 0
    self._chars_per_token: float = 4.0
    self._last_conv_input: dict[int, int] = {}

  async def aclose(self) -> None:
    await self.sdk.close()

  def prompt_tokens_for(
      self, messages: list[dict[str, Any]] | None = None
  ) -> int:
    """Returns tracked prompt tokens for a specific conversation `messages`."""
    if messages is None:
      return self.prompt_tokens
    cached = self._conv_tokens.get(id(messages))
    if cached is not None:
      return cached
    return self.calibrated_estimate_tokens(messages)

  def set_prompt_tokens(
      self, messages: list[dict[str, Any]] | None, tokens: int
  ) -> None:
    self.prompt_tokens = tokens
    if messages is not None:
      self._conv_tokens[id(messages)] = tokens

  def room(self, messages: list[dict[str, Any]] | None = None) -> int | None:
    if not self.context_window:
      return None
    return self.context_window - self.prompt_tokens_for(messages) - CONTEXT_MARGIN

  def output_limit(self, messages: list[dict[str, Any]] | None = None) -> int:
    r = self.room(messages)
    if r is None:
      return self.output_ceiling
    return max(MIN_OUTPUT, min(self.output_ceiling, r))

  def compact_threshold(self) -> int:
    if not self.context_window:
      return self.config.compact_at_tokens
    room = min(self.output_ceiling, self.context_window // 2)
    return max(
        self.context_window // 4,
        min(self.config.compact_at_tokens, self.context_window - room - CONTEXT_MARGIN),
    )

  def calibrated_estimate_tokens(self, messages: list[dict[str, Any]]) -> int:
    total_chars = self._count_message_chars(messages)
    cpt = max(2.0, min(5.5, float(getattr(self, "_chars_per_token", 4.0))))
    return max(1, int(total_chars / cpt))

  @staticmethod
  def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    return ModelClient._count_message_chars(messages) // 4

  @staticmethod
  def _count_message_chars(messages: list[dict[str, Any]]) -> int:
    total_chars = 0
    for m in messages:
      clean: dict[str, Any] = {}
      for k, v in m.items():
        if k == "output_items":
          continue
        if k == "content" and isinstance(v, list):
          est_blocks = []
          for blk in v:
            if isinstance(blk, dict) and blk.get("type") == "image_url":
              est_blocks.append({"type": "text", "text": _IMAGE_ESTIMATE_PLACEHOLDER})
            else:
              est_blocks.append(blk)
          clean[k] = est_blocks
        else:
          clean[k] = v
      total_chars += len(json.dumps(clean))
    return total_chars

  def _learn_context(
      self, error: str, messages: list[dict[str, Any]] | None = None
  ) -> bool:
    win = WINDOW_RE.search(error)
    prm = PROMPT_RE.search(error)
    if win:
      self.context_window = int(next(g for g in win.groups() if g))
    if prm:
      self.set_prompt_tokens(messages, int(next(g for g in prm.groups() if g)))
    return bool(prm and self.context_window)

  def _use_responses(self, error: str) -> bool:
    if self.responses or not RESPONSES_ONLY.search(error):
      return False
    self.responses = True
    return True

  def _use_max_tokens(self, error: str) -> bool:
    if (
        self.token_limit != "max_completion_tokens"
        or "max_completion_tokens" not in error
        or not UNSUPPORTED.search(error)
    ):
      return False
    self.token_limit = "max_tokens"
    return True

  def _drop_effort(self, error: str, sent_effort: bool = True) -> bool:
    if (
        not sent_effort
        or not self.allow_effort
        or not re.search(r"reasoning[._]effort", error)
    ):
      return False
    self.allow_effort = False
    return True

  def _strip_images(self, error: str, messages: list[dict[str, Any]]) -> bool:
    has_images = any(
        isinstance(m.get("content"), list)
        and any(isinstance(b, dict) and b.get("type") == "image_url" for b in m["content"])
        for m in messages
    )
    if not has_images or not IMAGE_UNSUPPORTED.search(error):
      return False
    replaced = strip_images_from_messages(messages)
    if not replaced:
      return False
    self.allow_images = False
    self.set_prompt_tokens(messages, self.estimate_tokens(messages))
    return True

  def _shrink_output(self, error: str) -> bool:
    if UNSUPPORTED.search(error):
      return False
    lim = re.search(r"(\d+)\s*\(exclusive\)", error)
    stated = re.search(
        r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed )?"
        r"(?:number of )?(?:output|completion) tokens (?:is |of )?(\d+)",
        error,
        re.I,
    )
    if lim:
      new = int(lim.group(1)) - 1
    elif stated:
      new = int(next(g for g in stated.groups() if g))
    elif re.search(
        r"max_?(completion_)?tokens|maxOutputTokens|output tokens", error, re.I
    ):
      new = self.max_output // 2
    else:
      return False
    if new >= self.max_output or new < MIN_OUTPUT:
      return False
    self.output_ceiling = new
    return True

  async def record_usage(
      self, reply: Reply, messages: list[dict[str, Any]] | None
  ) -> None:
    self.total_calls += 1
    if reply.usage is None:
      if messages is not None:
        self.set_prompt_tokens(messages, self.estimate_tokens(messages))
      return
    inp = int(reply.usage.prompt_tokens or 0)
    out = int(reply.usage.completion_tokens or 0)
    details = getattr(reply.usage, "prompt_tokens_details", None)
    cached = int(getattr(details, "cached_tokens", 0) or 0)
    if messages is not None:
      prev_in = self._last_conv_input.get(id(messages), 0)
      self._last_conv_input[id(messages)] = inp
      if inp >= 1000:
        obs_chars = self._count_message_chars(messages)
        if obs_chars > 0:
          obs_cpt = max(2.0, min(5.5, obs_chars / float(inp)))
          self._chars_per_token = 0.75 * self._chars_per_token + 0.25 * obs_cpt
      if prev_in >= 20000 and inp >= 20000 and (cached / float(inp)) < 0.45:
        await self.session.log(
            f"cache-hit drop detected: cached={cached}/{inp} ({100.0 * cached / inp:.1f}%)"
        )
      self.set_prompt_tokens(messages, inp)
    self.total_input_tokens += inp
    self.total_output_tokens += out
    self.total_cache_read_tokens += cached
    await self.session.usage(self.config.model_name, inp, out, cached)

  def _effort_kwargs(self, role: str) -> dict[str, Any]:
    if not self.allow_effort:
      return {}
    level = self.config.effort_for_role(role)
    return {"reasoning_effort": level} if level else {}

  async def stream_once(
      self,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]],
      tool_choice: str,
      reserve_sec: float,
      role: str = "solver",
      head: str | None = None,
  ) -> Reply:
    """Streams one completion bounded by `session.time_left() - reserve_sec`."""
    if self.session.cancelled.is_set():
      raise taskbridge.Cancelled()
    left = self.session.time_left()
    if left is not None and left <= reserve_sec:
      raise CutOff()
    if not self.allow_images:
      strip_images_from_messages(messages)
    self.max_output = self.output_limit(messages)
    reply = Reply()

    async def read() -> None:
      if self.responses:
        await self._stream_responses(reply, messages, tools, tool_choice, role)
        return
      kwargs: dict[str, Any] = {
          "model": self.config.model_name,
          "messages": mark_claude_cache(
              normalize_message_roles(messages), self.config.is_claude
          ),
          "stream": True,
          "stream_options": {"include_usage": True},
          **self._effort_kwargs(role),
          self.token_limit: self.max_output,
      }
      if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = tool_choice
      stream = await self.sdk.chat.completions.create(**kwargs)
      async for chunk in stream:
        reply.usage = chunk.usage or reply.usage
        if not chunk.choices:
          continue
        delta = chunk.choices[0].delta
        reply.finish = chunk.choices[0].finish_reason or reply.finish
        reply.text += delta.content or ""
        reply.reasoning += (
            getattr(delta, "reasoning_content", None)
            or getattr(delta, "reasoning", None)
            or ""
        )
        reply.extra = _merged(reply.extra, _extra_fields(delta, DELTA_FIELDS))
        for part in delta.tool_calls or []:
          reply.add_call(part)

    timeout = None if left is None else max(1.0, left - reserve_sec)
    read_task = asyncio.create_task(read())
    cancel_task = asyncio.create_task(self.session.cancelled.wait())
    try:
      done, _ = await asyncio.wait(
          {read_task, cancel_task},
          timeout=timeout,
          return_when=asyncio.FIRST_COMPLETED,
      )
      if cancel_task in done and self.session.cancelled.is_set():
        read_task.cancel()
        await asyncio.gather(read_task, return_exceptions=True)
        if head is not None:
          partial = visible_text(head + reply.text)
          if partial:
            self.session.final_message = partial
        raise taskbridge.Cancelled()
      if read_task not in done:
        read_task.cancel()
        await asyncio.gather(read_task, return_exceptions=True)
        if head is not None:
          partial = visible_text(head + reply.text)
          if partial:
            self.session.final_message = partial
        raise CutOff() from None
      # Re-raise any exception from read_task
      read_task.result()
    except asyncio.CancelledError:
      read_task.cancel()
      await asyncio.gather(read_task, return_exceptions=True)
      if head is not None:
        partial = visible_text(head + reply.text)
        if partial:
          self.session.final_message = partial
      raise
    except openai.APIError as exc:
      said = {
          "message": getattr(exc, "message", None) or str(exc),
          "type": getattr(exc, "type", None),
          "code": getattr(exc, "code", None),
      }
      if isinstance(exc, openai.APIStatusError) or isinstance(
          stream_error(said), StreamCut
      ):
        raise
      raise StreamBadRequest(said["message"]) from exc
    finally:
      cancel_task.cancel()
      await asyncio.gather(cancel_task, return_exceptions=True)

    for idx, call in reply.calls.items():
      call["id"] = call["id"] or f"call_{idx}_{len(messages)}"
      call["name"] = call["name"].split("<|")[0].strip()
    return reply

  async def _stream_responses(
      self,
      reply: Reply,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]],
      tool_choice: str,
      role: str,
  ) -> None:
    effort = self._effort_kwargs(role).get("reasoning_effort")
    kwargs: dict[str, Any] = {
        "model": self.config.model_name,
        "input": response_input(messages),
        "stream": True,
        "store": False,
        "include": ["reasoning.encrypted_content"],
        "max_output_tokens": self.max_output,
    }
    if tools:
      kwargs["tools"] = [
          {"type": "function", **t["function"], "strict": False} for t in tools
      ]
      kwargs["tool_choice"] = tool_choice
    if effort:
      kwargs["reasoning"] = {"effort": effort}
    stream = await self.sdk.responses.create(**kwargs)
    async for event in stream:
      kind = getattr(event, "type", "")
      if kind == "response.output_text.delta":
        reply.text += event.delta or ""
      elif kind in ("error", "response.failed"):
        raise stream_error(
            getattr(getattr(event, "response", None), "error", None) or event
        )
      elif kind in ("response.completed", "response.incomplete"):
        done = event.response
        items = [i.model_dump(exclude_none=True) for i in done.output or []]
        reply.extra = {"output_items": items}
        reply.text = "".join(
            part.get("text", "")
            for item in items
            if item.get("type") == "message"
            for part in item.get("content") or []
            if part.get("type") == "output_text"
        )
        for item in items:
          if item.get("type") == "function_call":
            reply.calls[len(reply.calls)] = {
                "id": item.get("call_id") or "",
                "name": item.get("name") or "",
                "arguments": item.get("arguments") or "",
                "extra": {},
                "function_extra": {},
            }
        reply.usage = _chat_usage(done.usage)
        reason = getattr(done.incomplete_details, "reason", None)
        if kind == "response.completed":
          reply.finish = "tool_calls" if reply.calls else "stop"
        else:
          reply.finish = reason if reason == "content_filter" else "length"

  async def complete(
      self,
      messages: list[dict[str, Any]],
      tools: list[dict[str, Any]],
      tool_choice: str = "auto",
      reserve_sec: float = 180.0,
      role: str = "solver",
      head: str | None = None,
      compact_fn: Any = None,
  ) -> Reply:
    """Completes one streaming call with full 400 recovery and transient backoff."""
    waits = iter(RETRY_WAITS)
    while True:
      if self.session.cancelled.is_set():
        raise taskbridge.Cancelled()
      sent_effort = bool(self._effort_kwargs(role))
      try:
        reply = await self.stream_once(
            messages, tools, tool_choice, reserve_sec, role=role, head=head
        )
        if reply.finish is None:
          raise StreamCut("stream ended without a finish_reason")
        await self.record_usage(reply, messages)
        return reply
      except openai.APIStatusError as exc:
        if exc.status_code == 400 and await self._remedy(
            str(exc), messages, compact_fn, sent_effort=sent_effort
        ):
          continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          raise
        failure: Exception = exc
      except StreamBadRequest as exc:
        if await self._remedy(
            str(exc), messages, compact_fn, sent_effort=sent_effort
        ):
          continue
        raise
      except _STREAM_RETRY_ERRORS as exc:
        failure = exc

      wait = next(waits, None)
      if wait is None:
        raise failure
      left = self.session.time_left()
      if left is not None and left - wait < reserve_sec:
        await self.session.log(
            f"model call failed ({str(failure)[:250]}); no time left to wait {wait}s"
        )
        raise OutOfTime(str(failure)[:250]) from failure
      await self.session.log(
          f"model call failed ({str(failure)[:250]}); retrying in {wait}s"
      )
      try:
        await asyncio.wait_for(self.session.cancelled.wait(), timeout=wait)
        raise taskbridge.Cancelled()
      except asyncio.TimeoutError:
        pass

  async def _remedy(
      self,
      error: str,
      messages: list[dict[str, Any]],
      compact_fn: Any,
      *,
      sent_effort: bool = True,
  ) -> bool:
    if CONTEXT_FULL.search(error):
      sent = self.max_output
      measured = self._learn_context(error, messages)
      if (
          measured
          and (self.room(messages) or 0) >= MIN_OUTPUT
          and self.output_limit(messages) < sent
      ):
        return True
      if compact_fn is not None and await compact_fn(messages, force=True):
        return True
      if not measured and self.output_limit(messages) < sent:
        return True
      return self.cut_unread(messages)
    return (
        self._use_responses(error)
        or self._use_max_tokens(error)
        or self._drop_effort(error, sent_effort=sent_effort)
        or self._shrink_output(error)
        or self._strip_images(error, messages)
    )

  @staticmethod
  def unread_tool_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    last_asst = max(
        (i for i, m in enumerate(messages) if m["role"] == "assistant"),
        default=0,
    )
    return [m for m in messages[last_asst:] if m["role"] == "tool"]

  def cut_unread(self, messages: list[dict[str, Any]]) -> bool:
    unread = [
        m
        for m in self.unread_tool_messages(messages)
        if len(m.get("content") or "") > 2 * UNREAD_KEEP
    ]
    if not unread:
      return False
    share: int | None = None
    if self.context_window:
      rest = (
          self.estimate_tokens(messages)
          - sum(len(m["content"]) for m in unread) // 4
      )
      share = (self.compact_threshold() - rest) * 4 // len(unread)
    for m in unread:
      size = len(m["content"])
      keep = size // 2 if share is None or share >= size - 100 else share
      m["content"] = clip_text(m["content"], max(UNREAD_KEEP, keep))
    self.set_prompt_tokens(messages, self.estimate_tokens(messages))
    return True
