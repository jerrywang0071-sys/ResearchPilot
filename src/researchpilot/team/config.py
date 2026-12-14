"""Validate every selected participant before exposing any project information."""

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from researchpilot.api.cloud import CLOUD
from researchpilot.context import redact
from researchpilot.models.effort import is_external, options
from researchpilot.models.limits import identity


class Participant(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=80)
    specialty: str = Field(default="", max_length=120)
    reasoning_effort: str | None = Field(default=None, min_length=1, max_length=16)
    model_revision: str | None = Field(default=None, max_length=64)


def local_delivery_retry(profile):
    return (
        getattr(profile.get("capabilities"), "local_delivery_retry", False)
        and profile["protocol"] == "anthropic"
        and profile["model"] == "qwen3-0.6b"
        and not is_external(profile["base_url"])
        and not profile.get("cloud")
    )


def continuation_goal(goal, history):
    """Resolve only a standalone retry, using this session's failed team runs."""

    def resume(text):
        return text.strip().rstrip("。！!").strip() in {
            "继续",
            "请继续",
            "继续吧",
            "重试",
        }

    if not resume(goal):
        return None
    if history and history[-1]["status"] == "completed":
        # The normal conversation already includes the latest completed answer.
        return None
    for row in reversed(history):
        if (
            row.get("mode") != "team"
            or row.get("demo")
            or row["status"] != "failed"
            or row.get("pending_effects")
            or any(f.get("status") == "saved" for f in row.get("artifacts", []))
        ):
            break
        # Older runs may contain a chain of failed "继续" messages. Carry
        # only the user's original goal, never a failed answer or tool grant.
        source = row.get("continuation_goal") or row["goal"]
        if source.strip() and not resume(source):
            return redact(source)
    raise HTTPException(422, "本会话没有可直接续接的团队目标，请写明要继续的任务。")


def prepare(service, request):
    if request.mode != "team":
        if request.team is not None or request.team_request_limit is not None:
            raise HTTPException(422, "请先切换到团队协作模式。")
        return {}
    if (
        not request.team
        or request.model != "offline"
        or request.model_revision
        or request.reasoning_effort
        or request.skills
    ):
        raise HTTPException(
            422, "请在团队中分别设置模型和推理强度，团队模式不加载单人技能。"
        )
    if request.permission == "full_access" or request.confirm_host:
        raise HTTPException(403, "团队不允许直接执行宿主机命令，请使用其他权限。")
    from .demo import DEMO_NAMES

    keys = [p.model for p in request.team]
    demo = any(key in DEMO_NAMES for key in keys)
    limit = request.team_request_limit
    if not demo and "team_request_limit" not in request.model_fields_set:
        # A still-open older page promised this ceiling. Only an explicit
        # null from the new UI opts into a run without a request-count cap.
        limit = 9 * len(keys) + 2
    if limit is not None:
        minimum = 8 * len(keys) + 2
        if demo:
            raise HTTPException(422, "离线演示不需要请求额度。")
        if limit < minimum:
            raise HTTPException(422, f"请至少预留 {minimum} 次请求，或留空不限次数。")
    if demo and (keys != list(DEMO_NAMES) or "学习系统" not in request.goal):
        raise HTTPException(422, "离线演示仅支持三人学习系统示例，请勿与真实模型混用。")
    members, unique = [], set()
    for selection in request.team:
        key = selection.model
        if demo:
            if (
                selection.model_revision
                or selection.reasoning_effort
                or selection.specialty
            ):
                raise HTTPException(422, "演示成员使用固定配置。")
            name = DEMO_NAMES[key]
        else:
            if key not in service.models:
                raise HTTPException(422, "该成员没有可用配置，请在模型设置中连接服务。")
            if (
                key in CLOUD
                or (
                    key in service.cloud.custom and selection.model_revision is not None
                )
            ) and selection.model_revision != service.cloud.revisions[key]:
                raise HTTPException(
                    409, "团队成员的模型或密钥已更新，请刷新连接后重新确认。"
                )
            profile = service.models[key]
            if identity(profile) in unique:
                raise HTTPException(
                    422, "同一端点的同一模型只能加入一次，请选择其他模型。"
                )
            unique.add(identity(profile))
            if (
                selection.reasoning_effort
                and selection.reasoning_effort not in options(profile).levels
            ):
                raise HTTPException(422, "该成员不支持选定的推理强度。")
            name = (
                CLOUD[key].title + " · " + profile["model"]
                if key in CLOUD
                else profile["model"] + " · " + key
            )
        members.append(
            dict(
                model=key,
                name=name,
                specialty=redact(selection.specialty),
                reasoning_effort=selection.reasoning_effort,
                status="waiting",
                calls=0,
                **(
                    {}
                    if demo
                    else dict(
                        context_window=getattr(
                            profile.get("capabilities"), "context_window", None
                        )
                        or 8192,
                        max_tokens=profile.get("max_tokens", 1024),
                    )
                ),
            )
        )
    return dict(
        team=members,
        demo=demo,
        phase="waiting",
        artifacts=[],
        discussion=[],
        model_name=("离线团队演示" if demo else "团队协作") + f" · {len(keys)} 人",
        team_budget=0 if demo else limit,
    )


def interrupt(run, phase):
    if run.get("team"):
        run["phase"] = phase
        if phase == "failed" and any(m["status"] == "failed" for m in run["team"]):
            # A teammate's failure ends even the turns already waiting at the barrier.
            phase = "cancelled"
        for m in run["team"]:
            if m["status"] not in ("completed", "failed", "cancelled"):
                m["status"] = phase
