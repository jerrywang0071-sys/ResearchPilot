"""Share optional reading rounds without spending another member's delivery."""

import json
import os

from researchpilot.context import estimate
from researchpilot.core.contracts import Message


def reserve_deliveries(job):
    """Reserve all fixed rounds before the first parallel worker starts."""
    limit = job.run["team_budget"]
    if limit is not None:
        # One delivery, one review and optionally one revision per member,
        # followed by one synthesis. Planning and discussion are already paid.
        required = 3 * len(job.run["team"]) + 1
        job.read_slots = limit - job.run["model_calls"] - required


def take_extra(job):
    """Reserve before awaiting the model, so simultaneous readers cannot overspend."""
    if job.run["team_budget"] is None:
        return True
    if not hasattr(job, "read_slots"):
        reserve_deliveries(job)
    if job.read_slots <= 0:
        return False
    job.read_slots -= 1
    return True


class TeamReads:
    """The team registry contains only list_files and read_file."""

    def __init__(self, job, member, ctx, final_prompt):
        self.job = job
        self.member = member
        self.ctx = ctx
        self.final_prompt = final_prompt
        self.evidence = []
        self.seen = set()
        self.ranges = {}
        self.partial_files = set()
        self.snapshot_bytes = self.trimmed = 0
        self.skipped = 0
        self.failures = 0
        self.reserved = False
        self.closed = False
        self.cursor = 1

    def notice(self, text):
        self.member["read_notice"] = text
        self.job.event("team.read_notice", member=self.member["name"], reason=text)

    def remember_page(self, path, output):
        path = os.path.normcase(path)
        if isinstance(output, str):
            start, end, total = 0, len(output), len(output)
        else:
            start, total = output["offset"], output["total_characters"]
            end = output["next_offset"] if output["next_offset"] is not None else total
        ranges = self.ranges.setdefault(path, [])
        ranges.append((start, end, total))
        through = 0
        for first, last, _ in sorted(ranges):
            if first > through:
                break
            through = max(through, last)
        if through < total:
            self.partial_files.add(path)
        else:
            self.partial_files.discard(path)

    def trim_snapshots(self):
        # Each old request duplicates the entire growing conversation. Keep
        # the last request intact and retain counts/usage on every older one.
        snapshots = self.ctx.snapshots
        self.snapshot_bytes += 3 * snapshots[-1]["estimated_tokens"]
        while (
            self.snapshot_bytes > 2 * 1024 * 1024 and self.trimmed < len(snapshots) - 1
        ):
            old = snapshots[self.trimmed]
            self.snapshot_bytes -= 3 * old["estimated_tokens"]
            old.update(messages=[], tools=[])
            old["compression_notes"].append(
                "长任务仅保留此轮用量，较早的请求正文已省略。"
            )
            self.trimmed += 1

    def collect(self, history):
        batch = history[self.cursor :]
        if not batch:
            return
        self.cursor = len(history)
        request, *results = batch
        self.trim_snapshots()
        progress = False
        for call, result in zip(request.tool_calls, results, strict=True):
            outcome = json.loads(result.content)
            self.evidence.append(
                dict(name=call.name, arguments=call.arguments, **outcome)
            )
            progress |= outcome["ok"]
            if outcome["ok"] and call.name == "read_file":
                self.remember_page(call.arguments["path"], outcome["output"])
        self.failures = 0 if progress else self.failures + 1
        if self.failures >= 2:
            self.closed = True
            self.notice("连续两轮未能读取资料，已停止读取。请核对缺失的证据。")
        elif not self.closed:
            # Avoid evicting early evidence while inviting yet more tool use.
            used = self.ctx.snapshots[-1]["estimated_tokens"] + estimate(
                [m.model_dump() for m in batch]
            )
            # The previous snapshot already includes older replay metadata.
            if (
                used + self.ctx.replay_tokens(request, True)
                >= self.ctx.input_limit * 0.85
            ):
                self.closed = True
                self.notice("材料已接近输入上限，停止读取并按现有资料交付。")

    def prepare(self, history, schemas):
        self.collect(history)
        self.reserved = not self.closed and take_extra(self.job)
        if self.reserved:
            return history, schemas
        self.closed = True
        # A fresh, tool-free request keeps actual paired results, without
        # forwarding a partial tool batch, reasoning or provider signatures.
        data = {"read_results": self.evidence}
        if self.skipped:
            data["skipped_reads"] = self.skipped
        return [Message(role="user", content=self.final_prompt(data))], []

    def select(self, calls):
        # Validate IDs in the runtime before limiting any part of the batch.
        # Never continue the native tool conversation after omitting a call.
        selected = []
        for call in calls:
            args = call.arguments
            path = os.path.normcase(str(args.get("path", ".")))
            offset = args.get("offset", 0)
            key = (call.name, path, str(offset))
            covered = (
                call.name == "read_file"
                and type(offset) is int
                and any(
                    start <= offset < end or offset == end == total
                    for start, end, total in self.ranges.get(path, ())
                )
            )
            if covered or key in self.seen or len(selected) >= 4:
                self.skipped += 1
                continue
            self.seen.add(key)
            selected.append(call)
        if self.skipped:
            self.closed = True
            self.notice(
                f"有 {self.skipped} 次重复或超出单批范围的读取未执行，改用已有资料交付。"
            )
        return selected

    def finish(self):
        # A direct answer did not need the extra round held for its tool results.
        if self.reserved and self.job.run["team_budget"] is not None:
            self.job.read_slots += 1
        if not self.member.get("read_notice") and (
            self.partial_files or any(not item["ok"] for item in self.evidence)
        ):
            self.notice("有文件未读完或读取失败，请核对资料覆盖范围。")
