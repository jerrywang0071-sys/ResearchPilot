"""First-party services. Catalog and inference use the same pinned origin."""

from dataclasses import dataclass
from typing import Literal

CloudName = Literal["gpt", "gemini", "deepseek", "claude", "kimi", "glm"]


@dataclass(frozen=True)
class Provider:
    title: str
    origin: str
    list_path: str
    inference_path: str
    models: tuple[str, ...]
    key_variable: str
    protocol: Literal["openai", "anthropic"] = "openai"
    catalog_key_header: str | None = None

    def headers(self, secret: str, *, catalog=False):
        if self.protocol == "anthropic":
            return {"x-api-key": secret, "anthropic-version": "2023-06-01"}
        if catalog and self.catalog_key_header:
            return {self.catalog_key_header: secret}
        return {"Authorization": "Bearer " + secret}


CLOUD: dict[CloudName, Provider] = {
    "gpt": Provider(
        "OpenAI · GPT",
        "https://api.openai.com",
        "/v1/models",
        "/v1/chat/completions",
        ("gpt-5.4-mini", "gpt-6.3-astra", "gpt-5.5", "gpt-5-mini"),
        "OPENAI_API_KEY",
    ),
    "gemini": Provider(
        "Google · Gemini",
        "https://generativelanguage.googleapis.com",
        "/v1beta/models",
        "/v1beta/openai/chat/completions",
        ("gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon", "gemini-3.8-flash"),
        "GEMINI_API_KEY",
        catalog_key_header="x-goog-api-key",
    ),
    "deepseek": Provider(
        "DeepSeek",
        "https://api.deepseek.com",
        "/models",
        "/chat/completions",
        ("deepseek-flash", "deepseek-v4-pro"),
        "DEEPSEEK_API_KEY",
    ),
    "claude": Provider(
        "Anthropic · Claude",
        "https://api.anthropic.com",
        "/v1/models",
        "/v1/messages",
        (
            "claude-sonnet-5-5",
            "claude-opus-5-5",
            "claude-haiku-5-5",
            "claude-fable-5-2",
            "claude-sonnet-4-6",
            "claude-opus-4-6",
        ),
        "ANTHROPIC_API_KEY",
        protocol="anthropic",
    ),
    "kimi": Provider(
        "月之暗面 · Kimi",
        "https://api.moonshot.cn",
        "/v1/models",
        "/v1/chat/completions",
        ("kimi-k3.1-pro", "kimi-k3.1-pro-highspeed", "kimi-k3"),
        "MOONSHOT_API_KEY",
    ),
    "glm": Provider(
        "智谱 · GLM",
        "https://open.bigmodel.cn",
        "/api/paas/v4/models",
        "/api/paas/v4/chat/completions",
        ("glm-5.4", "glm-5.3", "glm-5.3-flash", "glm-5.3-flashx", "glm-4.7"),
        "ZHIPUAI_API_KEY",
    ),
}
