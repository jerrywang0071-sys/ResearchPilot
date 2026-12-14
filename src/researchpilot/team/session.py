"""Concurrent negotiation and delivery within a single persisted workbench run."""

import asyncio

from researchpilot.execution.files import MAX_BYTES, WorkspaceFiles, check_name
from researchpilot.projects import visible_name
from researchpilot.tools.dispatcher import ToolError
from .matching import assign, summaries
from .publish import publish
from .reading import reserve_deliveries
from .turn import StageFormatError, TeamError, call, prepare_turn


def brief(member):
    keys = (
        "model",
        "name",
        "specialty",
        "strength",
        "proposal",
        "bid",
        "scores",
        "task",
        "task_id",
        "max_tokens",
        "context_window",
    )
    return {k: v for k, v in member.items() if k in keys}


class TeamSession:
    def __init__(self, job):
        self.job = job
        self.r = job.run
        self.team = self.r["team"]
        self.ids = [m["model"] for m in self.team]
        self.by_id = {m["model"]: m for m in self.team}
        self.read_lock = asyncio.Lock()
        self.tasks = []
        self.files = {}
        self.feedback = {}
        self.questions = {}
        self.targets = {}
        self.ballots = {}
        self.peers = {k: {} for k in self.ids}
        self.review_targets = {}
        self.lead = self.team[0]
        job.team_files = WorkspaceFiles(job.root)

    def stage(self, phase, active):
        self.r["phase"] = phase
        for m in self.team:
            m["status"] = phase if m in active else "waiting"
        self.job.event("team.phase", phase=phase, members=[m["model"] for m in active])

    def draft(self, member):
        return dict(
            model=member["model"],
            name=member["name"],
            task=member["task"],
            output=member["output"],
            files=self.files[member["model"]],
        )

    def candidates(self, reviewer):
        # IDs are local to a ballot. The caller cannot choose a recipient
        # outside this list, change its own identity or vote for itself.
        others = (k for k in self.ids if k != reviewer)
        return {f"p{i}": key for i, key in enumerate(others, 1)}

    def collect_reviews(self):
        # Commit only complete ballots, in roster order rather than reply order.
        for m in self.team:
            m["peer_reviews"] = []
        for reviewer in self.team:
            key = reviewer["model"]
            if key not in self.ballots:
                continue
            for alias, target in self.candidates(key).items():
                vote = self.ballots[key][alias]
                self.peers[target][key] = vote["scores"]
                self.by_id[target]["peer_reviews"].append(
                    dict(model=key, name=reviewer["name"], **vote)
                )
        self.job.event(
            "team.peer_scored", valid=len(self.ballots), total=len(self.team)
        )

    def request(self, m, phase, review_target=None):
        key = m["model"]
        message = dict(
            phase=phase,
            goal=self.r.get("continuation_goal", self.r["goal"]),
            self=dict(
                model=key,
                name=m["name"],
                specialty=m["specialty"],
                max_tokens=m.get("max_tokens"),
            ),
            contract=self.r.get("contract", ""),
        )
        if phase in {"proposing", "planning", "working"}:
            message["project"] = self.job.context[:1800]
            message["previous"] = [
                dict(
                    goal=p.get("continuation_goal", p["goal"])[:300],
                    answer=p["answer"][:700],
                )
                for p in self.job.previous
                if p["status"] == "completed"
            ][-3:]
        if phase in {"proposing", "planning", "bidding", "discussing", "responding"}:
            message["members"] = [brief(other) for other in self.team]
            message["tasks"] = self.tasks
        if phase == "peer_scoring":
            message["tasks"] = self.tasks
            fields = (
                "specialty",
                "strength",
                "proposal",
                "max_tokens",
                "context_window",
            )
            message["peers"] = [
                dict(
                    id=alias,
                    **{
                        f: self.by_id[target][f]
                        for f in fields
                        if f in self.by_id[target]
                    },
                )
                for alias, target in self.candidates(key).items()
            ]
        if phase in {"discussing", "responding"} and "scores" in m:
            message["self"]["scores"] = m["scores"]
        if phase == "discussing":
            message["peer"] = brief(self.targets[key])
        if phase == "responding":
            message["incoming"] = self.questions[key]
        if phase in {"responding", "working"}:
            message["discussion"] = list(self.r["discussion"])
        if phase in {"working", "reviewing", "revising", "synthesizing"}:
            message["resolution"] = self.r["resolution"]
        if phase == "working":
            message["task"] = m["task"]
            if not self.r["demo"]:
                # A peer must be able to inspect the *entire* draft. Warn a
                # long-output writer when all eligible reviewers are smaller.
                rooms = []
                for other in self.team:
                    if other["model"] == key:
                        continue
                    config = self.job.models[other["model"]]
                    room = other["context_window"] - other["max_tokens"]
                    cap = getattr(config.get("capabilities"), "max_input", None)
                    rooms.append(min(room, cap or room))
                if max(rooms) < m["max_tokens"]:
                    message["review_input"] = max(rooms)
        if phase in {"working", "revising"} and "expected_files" in m:
            message["expected_files"] = m["expected_files"]
        if phase == "reviewing":
            message["peer"] = self.draft(review_target or self.review_targets[key])
        if phase == "revising":
            message.update(draft=self.draft(m), feedback=self.feedback[key])
        if phase == "synthesizing":
            message["deliverables"] = [
                dict(
                    model=k,
                    output=self.by_id[k]["output"],
                    files=[f["path"] for f in self.files[k]],
                    review=self.feedback[k]["review"],
                    revised=bool(self.by_id[k].get("revision")),
                )
                for k in self.ids
            ]
        return message

    async def review(self):
        """Prefer the original ring. Reassign oversized drafts before dispatch."""
        queue = {k: [] for k in self.ids}
        for i, author in enumerate(self.team):
            # A review must see the entire draft. The author never reviews itself.
            for step in range(1, len(self.team)):
                reviewer = self.team[i - step]
                key = reviewer["model"]
                if not self.r["demo"]:
                    data = self.request(reviewer, "reviewing", author)
                    try:
                        prepare_turn(
                            self.job, reviewer, "reviewing", data, self.read_lock
                        )
                    except TeamError as exc:
                        if step == len(self.team) - 1:
                            raise TeamError(
                                f"{author['name']} 的完整草稿无法交给其他成员审阅。{exc}"
                            ) from None
                        continue
                queue[key].append(author)
                if step > 1:
                    self.job.event(
                        "team.review_reassigned",
                        author=author["name"],
                        reviewer=reviewer["name"],
                        reason="context_window",
                    )
                break
        # A long-context reviewer may cover multiple authors, but never
        # simultaneously. Total reviews and the request ceiling stay unchanged.
        while any(queue.values()):
            self.review_targets = {
                k: items.pop(0) for k, items in queue.items() if items
            }
            await self.parallel(
                "reviewing", [self.by_id[k] for k in self.review_targets]
            )

    def speech(self, m, target, text, kind, **more):
        row = dict(
            model=m["model"],
            name=m["name"],
            to=target["model"],
            to_name=target["name"],
            text=text,
            kind=kind,
            **more,
        )
        self.r["discussion"].append(row)
        return row

    def update(self, m, phase, result):
        key = m["model"]
        if phase == "proposing":
            m.update(result)
        elif phase == "planning":
            tasks = result["tasks"]
            if len(tasks) != len(self.team) or len(
                {t["title"].casefold() for t in tasks}
            ) != len(tasks):
                raise TeamError("工作包数量或名称不符合分工要求，未开始执行。")
            claimed = set()
            for task in tasks:
                for path in task.get("files") or []:
                    check_name(path, writing=True)
                    if not visible_name(path) or len(path.encode()) > 255:
                        raise TeamError("工作包包含不允许交付的文件名。")
                    if path.casefold() in claimed:
                        raise TeamError("文件清单中存在重复分配，未开始执行。")
                    claimed.add(path.casefold())
            self.r["contract"] = result["contract"]
            self.tasks = [dict(id=f"t{i}", **task) for i, task in enumerate(tasks, 1)]
            self.r["work_packages"] = self.tasks
        elif phase == "peer_scoring":
            votes = result["reviews"]
            candidates = self.candidates(key)
            if votes.keys() != candidates.keys():
                raise StageFormatError("他评的同伴编号与本轮名单不符。")
            if any(
                v["scores"].keys() != {t["id"] for t in self.tasks}
                for v in votes.values()
            ):
                raise StageFormatError("他评未按任务清单逐项评分。")
            for alias, target in candidates.items():
                peer = self.by_id[target]
                if votes[alias]["reason"] in (
                    peer.get("strength"),
                    peer.get("proposal"),
                ):
                    raise StageFormatError("他评理由照抄了同伴的自荐。")
            self.ballots[key] = votes
        elif phase in ("bidding", "responding"):
            if set(result["scores"]) != {t["id"] for t in self.tasks}:
                raise StageFormatError("自评未按任务清单逐项评分。")
            m["scores"] = result["scores"]
            if phase == "bidding":
                m.update(initial_scores=result["scores"], bid=result["reason"])
            else:
                recipient = self.by_id[self.questions[key]["model"]]
                self.speech(
                    m, recipient, result["reply"], "reply", decision=result["decision"]
                )
        elif phase == "discussing":
            other = self.targets[key]
            self.questions[other["model"]] = self.speech(
                m, other, result["message"], "question"
            )
        elif phase in ("working", "revising"):
            files = result["files"]
            for item in files:
                path = item["path"]
                check_name(path, writing=True)
                if len(item["content"].encode()) > MAX_BYTES:
                    raise TeamError("单个草稿超过工作区 1 MiB 限制，请拆分文件。")
                if not visible_name(path) or "\0" in item["content"]:
                    raise TeamError("草稿路径或文本不符合工作区限制。")
            if phase == "revising":
                if not {a["path"] for a in self.files[key]} <= {
                    a["path"] for a in files
                }:
                    raise TeamError("修订版缺少原交付文件，未写入。")
                m["revision"] = "已根据同伴意见修订一次"
                m["first_output"] = m["output"]
            self.files[key] = files
            m["output"] = result["output"]
            self.r["artifacts"] = [
                dict(**file, model=who, status="draft")
                for who in self.ids
                for file in self.files.get(who, ())
            ]
        elif phase == "reviewing":
            other = self.review_targets[key]
            previous = m.get("review", "")
            m.update(
                review=(previous + "\n" if previous else "")
                + f"给 {other['name']} · {result['review']}",
                needs_revision=m.get("needs_revision", False)
                or result["needs_revision"],
            )
            self.feedback[other["model"]] = dict(reviewer=m["name"], **result)
        elif phase == "synthesizing":
            self.r["answer"] = result["answer"]

    async def run_member(self, m, phase, data):
        try:
            reply = await call(self.job, m, phase, data, self.read_lock)
            self.update(m, phase, reply)
        except asyncio.CancelledError:
            m["status"] = "cancelled"
            raise
        except Exception as exc:
            if phase in ("peer_scoring", "bidding", "responding") and isinstance(
                exc, StageFormatError
            ):
                # A malformed ballot contributes no scores. Never use the
                # other members' scores as if they were this member's own.
                if phase == "peer_scoring":
                    m["peer_notice"] = f"{exc}该成员提交的整份他评未计入。"
                elif phase == "bidding" and not self.peers[m["model"]]:
                    exc = TeamError(f"{exc}该成员没有有效自评或他评，无法分配。")
                else:
                    note = (
                        "跳过本次初评。"
                        if phase == "bidding"
                        else "本次回应未采纳，保留已有评分。"
                    )
                    m["score_notice"] = m.get("score_notice", "") + str(exc) + note
                if isinstance(exc, StageFormatError):
                    m["status"] = "waiting"
                    self.job.event(
                        "team.score_skipped",
                        member=m["name"],
                        phase=phase,
                        reason=str(exc),
                    )
                    return
            if phase == "proposing" and isinstance(exc, StageFormatError):
                # A self-introduction is optional input to planning, not a vote.
                # Drop the entire failed reply, preserving the original roster.
                m.update(
                    status="waiting",
                    proposal_notice=f"{exc}已跳过这份自荐，成员仍参与评分和执行。",
                )
                self.job.event(
                    "team.proposal_skipped",
                    member=m["name"],
                    phase=phase,
                    reason=str(exc),
                )
                return
            if phase == "discussing" and isinstance(exc, StageFormatError):
                # A missing question has no recipient response. The recipient
                # keeps its already-validated initial scores, while the sender
                # can still respond to a different teammate's valid question.
                peer = self.targets[m["model"]]
                m.update(
                    status="waiting",
                    discussion_notice=f"{exc}已跳过这条提议，接收方无需回应。",
                )
                self.job.event(
                    "team.discussion_skipped",
                    member=m["name"],
                    to=peer["name"],
                    phase=phase,
                    reason=str(exc),
                )
                return
            if isinstance(exc, TeamError):
                error = str(exc)
            elif isinstance(exc, ToolError):
                error = "草稿使用了不允许的路径。"
            elif isinstance(exc, ValueError):
                error = "返回的结构不完整或格式不符合阶段要求。"
            else:
                error = "执行中断，请检查模型与项目状态。"
            m.update(status="failed", error=error)
            self.job.event(
                "team.member_failed",
                member=m["name"],
                phase=phase,
                error=type(exc).__name__,
            )
            raise TeamError(f"{m['name']} · {error}") from None
        m["status"] = "waiting"
        self.job.event("team.member_finished", member=m["name"], phase=phase)

    async def parallel(self, phase, members=None):
        active = self.team if members is None else members
        if not active:
            return
        self.stage(phase, active)
        # Build all inputs at the same barrier. Fast replies cannot affect a
        # slower peer's inputs until the next phase.
        batch = [(m, self.request(m, phase)) for m in active]
        try:
            async with asyncio.TaskGroup() as group:
                for m, data in batch:
                    group.create_task(self.run_member(m, phase, data))
        except* TeamError as errors:
            raise errors.exceptions[0] from None

    def discussion_order(self):
        # Prefer neighbours bidding for the same responsibility. The ring
        # guarantees each participant both speaks and receives a direct reply.
        def preference(m):
            if "scores" not in m:
                return ""
            return max((t["id"] for t in self.tasks), key=m["scores"].get)

        ring = self.team if self.r["demo"] else sorted(self.team, key=preference)
        for i, m in enumerate(ring):
            self.targets[m["model"]] = ring[(i + 1) % len(ring)]

    def allocate(self):
        tasks = {t["id"]: t for t in self.tasks}
        scores = {m["model"]: m["scores"] for m in self.team if "scores" in m}
        estimates = {
            k: t["estimated_tokens"]
            for k, t in tasks.items()
            if "estimated_tokens" in t
        }
        capacities = {
            m["model"]: m["max_tokens"] for m in self.team if m.get("max_tokens")
        }
        limits = dict(capacities=capacities, estimates=estimates, peers=self.peers)
        initial = assign(
            self.ids,
            list(tasks),
            {
                m["model"]: m["initial_scores"]
                for m in self.team
                if "initial_scores" in m
            },
            **limits,
        )
        solution = assign(self.ids, list(tasks), scores, **limits)
        breakdown = summaries(self.ids, list(tasks), scores, self.peers)
        changed = sum(m.get("scores") != m.get("initial_scores") for m in self.team)
        lines = [
            "分工按他评均分 70% 和自评 30% 计算。仅有一种有效评分时，按该项 100% 计算。"
        ]
        skipped = [m["name"] for m in self.team if m["model"] not in self.questions]
        if not self.questions:
            lines.append("本轮没有有效提议，采用他评与有效初评。")
        else:
            lines.append(f"讨论后 {changed} 人更新自评。")
            if skipped:
                lines.append(
                    "、".join(skipped) + " 未收到有效提议，自评仅采用有效初评。"
                )
        if estimates and capacities:
            lines.append(
                "每人一项，先尽量减少预计超出输出预算的总量、最大缺口、超限项数，再按全队总分分配。"
            )
            if len(estimates) != len(tasks):
                lines.append("部分任务未提供输出估算，仅核对有估算的任务。")
        else:
            lines.append("按每人一项、全队总分最高分配，同分按成员和工作包顺序确定。")
        for m in self.team:
            k = solution[m["model"]]
            m.update(breakdown[m["model"]])
            task = tasks[k]
            m.update(task_id=k, task=task["title"] + " · " + task["detail"])
            if task.get("files") is not None:
                m["expected_files"] = task["files"]
            prior = initial[m["model"]]
            change = f" · 初评对应「{tasks[prior]['title']}」" if prior != k else ""
            if k in estimates and m["model"] in capacities:
                cap = capacities[m["model"]]
                change += f" · 预计输出 {estimates[k]:,} / {cap:,} tokens"
                if estimates[k] > cap:
                    change += "（可能超限）"
            source = {0: "仅自评", 70: "综合", 100: "仅他评"}[m["peer_weight"]]
            lines.append(
                f"{m['name']} → {task['title']}（{source} {m['combined_scores'][k]:g}）{change}"
            )
        self.r["resolution"] = "\n".join(lines)
        self.job.event(
            "team.assigned", initial=initial, assignments=solution, changed=changed
        )

    async def execute(self):
        try:
            await self.parallel("proposing")
            await self.parallel("planning", [self.lead])
            await self.parallel("peer_scoring")
            self.collect_reviews()
            await self.parallel("bidding")
            self.discussion_order()
            await self.parallel("discussing")
            await self.parallel(
                "responding", [m for m in self.team if m["model"] in self.questions]
            )
            self.allocate()
            reserve_deliveries(self.job)
            await self.parallel("working")
            await self.review()
            await self.parallel(
                "revising",
                [m for m in self.team if self.feedback[m["model"]]["needs_revision"]],
            )
            await self.parallel("synthesizing", [self.lead])
            self.stage("publishing", [])
            saved = await publish(self.job)
            for m in self.team:
                m["status"] = "completed"
            if not saved:
                self.r["phase"] = "failed"
                self.r["answer"] += (
                    "\n\n交付未全部写入。请核对文件状态，已保存的文件会保留。"
                )
                return "inconclusive"
            self.r["phase"] = "completed"
            if self.r["artifacts"]:
                if self.r["permission"] == "read_only":
                    self.r["answer"] += "\n\n本轮只读，文件仅以会话草稿交付。"
                else:
                    self.r["answer"] += (
                        f"\n\n已在项目中新增 {len(self.r['artifacts'])} 个文件并核对写入内容。"
                    )
            self.job.event("team.completed", members=len(self.team))
            return "completed"
        except TeamError as exc:
            self.r["answer"] = f"团队协作已停止。{exc} 尚未向项目写入文件。"
            return "failed"
