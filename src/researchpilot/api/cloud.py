"""Opt-in credentials for fixed, first-party inference endpoints."""

import os
import re
from uuid import uuid4

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from researchpilot.context import redact
from researchpilot.models.adapters import ModelCapabilities, cloud_client_options
from researchpilot.models.cloud import CLOUD
from researchpilot.models.limits import (
    KNOWN,
    Limits,
    identity,
    recommendations,
    request_timeout,
)
from researchpilot.models.effort import is_external


MODEL_ID = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,149}$"


def safe_model_id(value: str, secret: str) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(MODEL_ID, value) is not None
        and (not secret or secret not in value)
        and not value.startswith(("sk-", "AIza"))
        # Match ModelSettings even when more letters follow a pasted key.
        and not re.search(r"[a-f0-9]{32}\.[a-z0-9]{16}", value, re.I)
        and redact(value) == value
    )


class KeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    api_key: SecretStr | None = None


class BudgetInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    context_window: int | None = Field(default=None, ge=2, le=2147483647)
    max_tokens: int | None = Field(default=None, ge=1, le=2147483647)


class ProfileInput(KeyInput, BudgetInput):
    model: str = Field(pattern=MODEL_ID)


class BudgetUpdate(BudgetInput):
    model_revision: str | None = Field(default=None, max_length=64)


def message_for_status(status: int) -> str:
    if status in (401, 403):
        return "服务商拒绝访问，请检查 API 密钥及模型权限。"
    if status == 429:
        return "服务商限制请求，请检查额度、余额和调用频率。"
    if status == 402:
        return "服务商提示账户余额不足，请检查 API 账户。"
    if status in (400, 404, 422):
        return "服务商不接受该请求，请检查模型 ID、推理强度和工具调用支持。"
    return f"模型服务暂时不可用（HTTP {status}）。"


class CloudModels:
    def __init__(self, service):
        self.service = service
        self.environment = {}
        self.current = {}
        self.revisions = {}
        self.custom = {
            k: v
            for k, v in service.models.items()
            if k not in CLOUD and is_external(v["base_url"])
        }
        for key in self.custom:
            self.refresh_custom(key)
        for name, spec in CLOUD.items():
            secret = os.getenv("RP_" + name.upper() + "_KEY") or os.getenv(
                spec.key_variable
            )
            if secret:
                self.environment[name] = secret.strip()
        for name in CLOUD:
            self.refresh(name)

    def storage_key(self, key):
        if key in self.custom:
            return "limits/" + key + "/" + identity(self.custom[key])
        return "limits/" + key

    def check_revision(self, name, revision):
        # Legacy custom clients may omit the revision. Never ignore a supplied
        # one, even if the endpoint is now local and has no revision.
        if revision is None and name not in CLOUD:
            return
        if revision != self.revisions.get(name):
            raise HTTPException(409, "模型配置已变更，请刷新后重新选择。")

    def limits(self, key, model):
        if key not in self.custom:
            return recommendations(key, model)
        profile = self.custom[key]
        caps = profile.get("capabilities", ModelCapabilities())
        window = caps.context_window or max(32768, 2 * profile.get("max_tokens", 0))
        output = profile.get("max_tokens", min(4096, window // 2))
        return Limits(window, output, max_input=caps.max_input)

    def budgets(self, key, model):
        saved = self.service.option(self.storage_key(key), {})
        return {
            k: self.limits(key, k).describe(saved.get(k, {}))
            for k in sorted({model, *KNOWN.get(key, {}), *saved})
            if key in self.custom or self.valid_model(k)
        }

    def limit_changes(self, key, model, data):
        store = self.storage_key(key)
        saved = self.service.option(store, {})
        overrides = dict(saved.get(model, {}))
        for field in data.model_fields_set & {"context_window", "max_tokens"}:
            value = getattr(data, field)
            if value is None:
                overrides.pop(field, None)
            else:
                overrides[field] = value
        try:
            self.limits(key, model).resolve(overrides)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if overrides:
            saved[model] = overrides
        elif model in saved:
            del saved[model]
        else:
            return {}
        return {store: {"value": saved}}

    def apply_limits(self, key, profile):
        model = profile["model"]
        settings = self.service.option(self.storage_key(key), {}).get(model, {})
        limits = self.limits(key, model)
        window, output = limits.resolve(settings)
        caps = profile.get("capabilities", ModelCapabilities())
        return profile | dict(
            capabilities=caps.model_copy(
                update={
                    "context_window": window,
                    "max_input": limits.max_input or caps.max_input,
                }
            ),
            max_tokens=output,
            timeout_s=profile.get("timeout_s", request_timeout(output)),
        )

    def refresh_custom(self, name):
        self.revisions[name] = uuid4().hex
        try:
            self.service.models[name] = self.apply_limits(name, self.custom[name])
        except ValueError:
            # An administrator may reduce an endpoint's window between launches.
            # Keep its settings editable but do not dispatch with an invalid budget.
            self.service.models.pop(name, None)

    def custom_catalog(self):
        return [
            dict(
                id=k,
                revision=self.revisions[k],
                name="自定义 · " + v["protocol"],
                configured=True,
                model=v["model"],
                suggestions=[],
                origin="自定义外接端点",
                limits_only=True,
                source=None,
                invalid_budget=k not in self.service.models,
                budgets=self.budgets(k, v["model"]),
            )
            for k, v in self.custom.items()
        ]

    def refresh(self, name):
        self.revisions[name] = uuid4().hex
        spec = CLOUD[name]
        secret = self.current.get(name) or self.environment.get(name)
        model = self.model(name)
        if not secret or not model:
            self.service.models.pop(name, None)
            return
        profile = dict(
            protocol=spec.protocol,
            base_url=spec.origin,
            model=model,
            api_key=secret,
            cloud=name,
        )
        try:
            self.service.models[name] = self.apply_limits(name, profile)
        except ValueError:
            # A newly recognized model can have tighter limits than an old override.
            self.service.models.pop(name, None)

    def valid_model(self, value, secret=""):
        return safe_model_id(value, secret) and not any(
            key and key in value
            for key in (*self.environment.values(), *self.current.values())
        )

    def model(self, name):
        default = os.getenv("RP_" + name.upper() + "_MODEL") or CLOUD[name].models[0]
        value = self.service.option("model/" + name, default)
        # Never echo a misplaced credential or silently select a different paid model.
        return value if self.valid_model(value) else ""

    def catalog(self):
        return [
            dict(
                id=k,
                revision=self.revisions[k],
                name=v.title,
                origin=v.origin,
                model=self.model(k),
                suggestions=v.models,
                budgets=self.budgets(k, self.model(k)),
                fallback=Limits().describe({}),
                configured=k in self.service.models,
                invalid_budget=bool(self.model(k))
                and k not in self.service.models
                and bool(self.current.get(k) or self.environment.get(k)),
                source="session"
                if k in self.current
                else "environment"
                if k in self.environment
                else None,
            )
            for k, v in CLOUD.items()
        ]

    def credentials(self, name, data):
        if name not in CLOUD:
            raise HTTPException(404, "未知模型服务")
        secret = data.api_key.get_secret_value().strip() if data.api_key else ""
        if not secret:
            secret = self.current.get(name) or self.environment.get(name) or ""
        if not re.fullmatch(r"[\x21-\x7e]{1,4096}", secret):
            raise HTTPException(422, "请输入有效的 API 密钥。")
        return secret

    def mount(self, router):
        @router.post("/models/{name}")
        async def configure(name: str, data: ProfileInput):
            secret = self.credentials(name, data)
            if not self.valid_model(data.model, secret):
                raise HTTPException(422, "请将密钥填入 API 密钥一栏。")
            changes = self.limit_changes(name, data.model, data)
            changes["model/" + name] = {"value": data.model}
            self.service.store.put_many("config", changes)
            if data.api_key and data.api_key.get_secret_value().strip():
                self.current[name] = secret
            self.refresh(name)
            return {"id": name}

        @router.post("/models/{name}/limits")
        async def tune_limits(name: str, data: BudgetUpdate):
            if name not in self.revisions or (
                name not in self.service.models and name not in self.custom
            ):
                raise HTTPException(404, "未找到已连接的模型。")
            self.check_revision(name, data.model_revision)
            profile = (
                self.custom[name] if name in self.custom else self.service.models[name]
            )
            if changes := self.limit_changes(name, profile["model"], data):
                self.service.store.put_many("config", changes)
            if name in CLOUD:
                self.refresh(name)
            else:
                self.refresh_custom(name)
            return {"id": name, "revision": self.revisions[name]}

        @router.post("/models/{name}/clear")
        async def clear(name: str):
            if name not in CLOUD:
                raise HTTPException(404, "未知模型服务")
            self.current.pop(name, None)
            self.refresh(name)
            return {"id": name}

        @router.post("/models/{name}/check")
        async def check(name: str, data: KeyInput):
            secret = self.credentials(name, data)
            info = CLOUD[name]
            headers = info.headers(secret, catalog=True)
            try:
                async with httpx.AsyncClient(
                    timeout=12, follow_redirects=False, **await cloud_client_options()
                ) as client:
                    res = await client.get(
                        info.origin + info.list_path, headers=headers
                    )
                if not res.is_success:
                    raise HTTPException(422, message_for_status(res.status_code))
                google = name == "gemini"
                items = res.json()["models" if google else "data"]
                if not isinstance(items, list):
                    raise ValueError
                models = set()
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if google and "generateContent" not in item.get(
                        "supportedGenerationMethods", ["generateContent"]
                    ):
                        continue
                    value = item.get("name" if google else "id", "")
                    if isinstance(value, str):
                        model = value.removeprefix("models/")
                        if self.valid_model(model, secret):
                            models.add(model)
            except (KeyError, ValueError, TypeError, httpx.HTTPError):
                raise HTTPException(
                    502, "无法获取模型列表，请检查网络和服务商连接。"
                ) from None
            return {"models": sorted(models)}
