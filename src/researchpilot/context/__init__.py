"""Build an application-level context. Keep an independent, redacted audit copy."""

import json
import re
from time import perf_counter

from researchpilot.core.contracts import Message
from researchpilot.models.provider import ModelOutputLimit, ModelProviderError

_REFERENCE = "Reference data (JSON): "
_GOAL = "\nCurrent goal: "

_SECRET = (
    r"(?:[\w.-]{1,96}[_-])?(?:(?:api|openai|gpt|google|gemini|deepseek|anthropic"
    r"|claude|kimi|moonshot|glm|zhipu|zhipuai)[_-]?key"
    r"|access[_-]?token|token|password|secret|authorization|cookie)"
)
_AUTH = re.compile(
    r"(?i:bearer\s+)[\w.~+/=-]+|(?<![a-zA-Z0-9])(?i:sk-)[a-zA-Z0-9._~+/=-]+"
    r"|AIza[a-zA-Z0-9_-]{8,}"
    r"|(?i:[a-f0-9]{32}\.[a-z0-9]{16})(?![a-zA-Z0-9])"
)
_HEADERS = re.compile(
    r"(?im)(\b(?:authorization|cookie|set-cookie)[ \t]*:[ \t]*)[^\r\n]+"
)
_PAIR = re.compile(
    rf"""(?i)(["']?\b{_SECRET}\b["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;}}]+)"""
)


def _text(value, tool_id=None):
    if value.lstrip().startswith(("{", "[")):
        try:
            decoded = json.loads(value)
        except (ValueError, RecursionError):
            pass
        else:
            clean = redact(decoded)
            if (
                tool_id
                and isinstance(decoded, dict)
                and decoded.get("call_id") == tool_id
            ):
                clean["call_id"] = tool_id
            # Substituting across an already-clean document could strip JSON escapes
            # on the second audit pass.
            return value if clean == decoded else json.dumps(clean, ensure_ascii=False)
    value = _HEADERS.sub(r'\1"[redacted]"', value)
    return _PAIR.sub(r'\1"[redacted]"', _AUTH.sub("[redacted]", value))


def redact(value):
    if isinstance(value, dict):
        return {
            k: "[redacted]" if re.fullmatch(_SECRET, k, re.I) else redact(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        if value.startswith(_REFERENCE) and _GOAL in value:
            reference, goal = value[len(_REFERENCE) :].split(_GOAL, 1)
            return _REFERENCE + _text(reference) + _GOAL + _text(goal)
        return _text(value)
    return value


def _outgoing(message: Message) -> Message:
    # Copy only untrusted fields. Serializing and reconstructing the entire message
    # would lose non-persistent transport data such as a Gemini tool signature.
    calls = [
        call.model_copy(update={"arguments": redact(call.arguments)})
        for call in message.tool_calls
    ]
    content = (
        _text(message.content, message.tool_call_id)
        if message.role == "tool"
        else redact(message.content)
    )
    return message.model_copy(update={"content": content, "tool_calls": calls})


def estimate(items):
    return (
        len(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode()) + 2
    ) // 3


class ContextProvider:
    def __init__(
        self, provider, *, system="", past=(), limit=8192, reserve=1024, reference=""
    ):
        self.provider = provider
        self.reference = reference
        self.system = system
        self.past = list(past)
        self.limit = limit
        self.reserve = reserve
        capacity = getattr(getattr(provider, "capabilities", None), "max_input", None)
        self.input_limit = min(limit - reserve, capacity or limit)
        self.compression_notes = []
        self.prompt_savings = 0
        self.compact_goal = None
        self.snapshots = []
        self.history = []
        self.overflow = False

    def replay_tokens(self, message, with_tools):
        measure = getattr(self.provider, "replay_bytes", None)
        if not message.tool_calls or not measure:
            return 0
        return (measure(_outgoing(message), with_tools) + 2) // 3

    async def complete(self, messages, tools):
        system = [Message(role="system", content=self.system)] if self.system else []
        goal, *tail = messages
        if self.reference:
            goal = Message(
                role="user",
                content=f"{_REFERENCE}{self.reference}{_GOAL}{goal.content}",
            )
        groups = []
        for item in tail:
            if item.role == "assistant":
                groups.append([item])
            elif groups:
                groups[-1].append(item)
            else:
                raise ModelProviderError("Orphan tool response")
        previous = list(self.past)
        self.overflow = False

        def build():
            return (
                system
                + [m for turn in previous for m in turn]
                + [goal]
                + [m for pair in groups for m in pair]
            )

        def payload():
            return [m.model_dump() for m in build()]

        # Excluded protocol fields still consume input space. Cache sizes only
        # within this request, and drop a batch's cost when it gets compacted.
        replay = {
            id(m): self.replay_tokens(m, bool(tools)) for m in build() if m.tool_calls
        }

        def input_size():
            return estimate(payload()) + sum(replay.get(id(m), 0) for m in build())

        self.history = redact(payload())
        removed = 0
        tool_size = estimate(tools)
        before = input_size() + tool_size + self.prompt_savings
        notes = list(self.compression_notes)
        while input_size() + tool_size > self.input_limit:
            if previous:
                previous.pop(0)
            elif len(groups) > 1:
                groups.pop(0)
            else:
                # A tool batch may need space that the first request did not.
                # Only a structured goal with a component-specific reducer can
                # safely release more space. Never split the latest tool batch.
                if groups and self.compact_goal:
                    base = [Message(role="system", content=self.system), goal]
                    extra = input_size() - estimate([m.model_dump() for m in base])
                    compact = self.compact_goal(extra + 2)
                    if compact:
                        goal = goal.model_copy(update={"content": compact})
                        if input_size() + tool_size <= self.input_limit:
                            notes.append(
                                "工具返回后再次压缩了团队背景，保留最近一组工具结果。"
                            )
                            break
                self.overflow = True
                raise ModelProviderError(
                    "Insufficient context for goal and most recent tool batch"
                )
            removed += 1
            note = f"[已压缩 {removed} 组较早记录，原文保留在本地历史]"
            system = [Message(role="system", content=f"{self.system}\n{note}")]
        raw = payload()
        clean = redact(raw)
        safe_tools = redact(tools)
        snap = dict(
            messages=clean,
            tools=safe_tools,
            redacted=clean != raw or safe_tools != tools,
            compressed=bool(removed or notes),
            compression_notes=notes,
            before_tokens=before,
            removed_groups=removed,
            estimated_tokens=input_size() + tool_size,
            tool_tokens_estimate=tool_size,
            budget=self.limit,
            reserved=self.reserve,
            output_limited=False,
            input_tokens=None,
            output_tokens=None,
            cached_tokens=None,
            cost=None,
        )
        self.snapshots.append(snap)
        start = perf_counter()
        try:
            outgoing = build()
            if getattr(self.provider, "external", False) or getattr(
                self.provider, "_cloud", None
            ):
                outgoing = [_outgoing(message) for message in outgoing]
            reply = await self.provider.complete(outgoing, tools)
            snap.update(
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
                cached_tokens=getattr(reply, "cached_tokens", None),
            )
            return reply
        except ModelOutputLimit as exc:
            snap.update(
                output_limited=True,
                input_tokens=exc.input_tokens,
                output_tokens=exc.output_tokens,
                cached_tokens=exc.cached_tokens,
            )
            raise
        finally:
            snap["duration_ms"] = round((perf_counter() - start) * 1000, 2)

    def output_limit_message(self):
        snap = self.snapshots[-1] if self.snapshots else {}
        input_size = snap.get("input_tokens")
        if input_size is not None:
            used = f"输入 {input_size:,}"
        elif snap.get("estimated_tokens") is not None:
            used = f"输入估算 {snap['estimated_tokens']:,}"
        else:
            used = "输入用量未知"
        return (
            f"生成被截断。单次输出上限 {self.reserve:,} tokens，{used}，"
            f"上下文窗口 {self.limit:,}。"
            "请检查输出上限、推理强度或分批交付。压缩输入不会提高输出上限。"
        )
