"""Provider-specific, opt-in reasoning controls for the task's executor."""

from dataclasses import dataclass
import re
from typing import Literal
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Efforts:
    levels: tuple[str, ...] = ()
    unverified: bool = False
    thinking: Literal["adaptive", "preserved", "switch"] | None = None


_STANDARD = ("low", "medium", "high")
_EXTENDED = (*_STANDARD, "xhigh")
_FULL = (*_EXTENDED, "max")
_COMPATIBLE = Efforts(_FULL, unverified=True)
_DATE = re.compile(r"-(?:\d{4}-\d{2}-\d{2}|\d{8})$")


def is_external(base_url: str) -> bool:
    return urlsplit(base_url).hostname not in ("localhost", "127.0.0.1", "::1")


def endpoint(protocol, base_url, cloud=None):
    """Identify known first-party routes, leaving generic gateways on their protocol."""
    if cloud:
        return cloud
    url = urlsplit(base_url)
    if protocol == "openai" and url.scheme == "https":
        if url.hostname == "api.openai.com":
            return "gpt"
        if url.hostname == "api.deepseek.com":
            return "deepseek"
    return protocol


def provider_for(profile: dict) -> str:
    return endpoint(profile["protocol"], profile["base_url"], profile.get("cloud"))


def use_responses(provider: str, model: str) -> bool:
    # GPT-6 requires Responses for general tool use with reasoning enabled.
    return provider == "gpt" and (
        model.startswith("gpt-6")
        or "-codex" in model
        or re.match(r"^gpt-5(?:\.\d+)?-pro(?:-|$)", model) is not None
        or model.startswith(("o1-pro", "o3-pro"))
    )


def options(profile: dict) -> Efforts:
    if not profile:
        return Efforts()
    model = _DATE.sub("", profile["model"].lower())
    url = profile["base_url"]
    provider = provider_for(profile)
    if not is_external(url) and model == "qwen3-0.6b":
        return Efforts()
    if provider == "gpt":
        if model in ("gpt-6.1-terra", "gpt-6-sol", "gpt-6-luna", "gpt-5.6-terra"):
            return Efforts(("none", *_FULL))
        if re.fullmatch(r"gpt-6(?:\.[123])?-(?:astra|sol)", model):
            return Efforts(_FULL)
        if re.fullmatch(r"gpt-5\.[245]-pro", model):
            return Efforts(("medium", "high", "xhigh"))
        if model in ("gpt-5-pro", "o1-pro", "o3-pro"):
            return Efforts(("high",))
        if re.fullmatch(r"gpt-5\.[234](?:-mini|-nano)?", model) or model == "gpt-5.5":
            return Efforts(("none", *_EXTENDED))
        if "-codex" in model:
            return Efforts(_EXTENDED if re.match(r"gpt-5\.[2-9]", model) else _STANDARD)
        if model == "gpt-5.1":
            return Efforts(("none", *_STANDARD))
        if model in ("gpt-5", "gpt-5-mini", "gpt-5-nano"):
            return Efforts(("minimal", *_STANDARD))
        if model in ("o1", "o3", "o3-mini", "o4-mini"):
            return Efforts(_STANDARD)
        if model.startswith(("gpt-4", "gpt-3.5", "chatgpt-4o")):
            return Efforts()
    elif provider == "gemini":
        if model.startswith(("gemini-4-hydrogen", "gemini-4-neon")):
            return Efforts(_EXTENDED)
        if model.startswith(("gemini-3-flash", "gemini-3.1-flash-lite")):
            return Efforts(("minimal", *_STANDARD))
        if model.startswith(("gemini-2.5-", "gemini-3.8-flash", "gemini-4-")):
            return Efforts(_STANDARD)
        if model.startswith(("gemini-1.", "gemini-2.0-")):
            return Efforts()
        return Efforts(_STANDARD, unverified=True)
    elif provider == "deepseek":
        return Efforts(
            ("low", "high", "max"),
            model not in ("deepseek-flash", "deepseek-v4-pro", "deepseek-v4-flash"),
        )
    elif provider == "kimi":
        if model.startswith("kimi-k3"):
            return Efforts(("low", "high", "max"))
        if model in {"kimi-k2.5", "kimi-k2.6"}:
            return Efforts(("none", "enabled"), thinking="switch")
        # K2.7 Code always thinks and does not accept reasoning_effort.
        return Efforts()
    elif provider == "glm":
        if model.startswith(("glm-5.3", "glm-5.4")):
            return Efforts(("low", "high", "max"), thinking="preserved")
        if model in {
            "glm-4.7",
            "glm-4.7-flash",
            "glm-4.7-flashx",
            "glm-4.6",
            "glm-5",
            "glm-5.1",
        }:
            return Efforts(("none", "enabled"), thinking="switch")
        return Efforts()
    elif provider in ("anthropic", "claude"):
        if model in ("claude-opus-4-6", "claude-sonnet-4-6", "claude-mythos-preview"):
            return Efforts((*_STANDARD, "max"), thinking="adaptive")
        if model == "claude-opus-4-5":
            return Efforts(_STANDARD)
        if re.fullmatch(
            r"claude-(?:opus-4-[78]|(?:opus|sonnet|haiku|mythos|fable)-5(?:-\d)?)",
            model,
        ):
            return Efforts(_FULL, thinking="adaptive")
        if model.startswith(
            ("claude-3-", "claude-3.", "claude-haiku-4-5", "claude-sonnet-4-5")
        ):
            return Efforts()
    # A third-party alias cannot be identified by its name alone. Leave
    # automatic mode untouched and advertise the other choices as unverified.
    return _COMPATIBLE
