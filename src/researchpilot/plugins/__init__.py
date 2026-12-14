"""A local manifest selects an owner-supplied factory, never an import path."""

from copy import deepcopy
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,50}$")
    name: str
    description: str
    entry: str
    version: str
    api_version: Literal[1] = 1
    kind: Literal[
        "tool", "provider", "strategy", "inspector", "skill", "hook", "memory"
    ]
    permissions: list[Literal["compute", "inspect"]] = Field(default_factory=list)


class Plugins:
    def __init__(self):
        self.entries = {}
        self.settings = {}

    def register(self, manifest: Manifest, factory, enabled=False):
        if manifest.id in self.entries or not callable(factory):
            raise ValueError("Invalid or duplicate plugin")
        self.entries[manifest.id] = (manifest, factory)
        self.settings[manifest.id] = {"enabled": enabled, "options": {}}

    def discover(self, directory: Path, trusted: dict):
        for path in sorted(directory.glob("*.json")):
            if path.is_symlink() or path.stat().st_size > 65536:
                raise ValueError("Unsafe manifest")
            item = Manifest.model_validate_json(path.read_bytes())
            if item.entry not in trusted:
                raise ValueError("Untrusted entry")
            self.register(item, trusted[item.entry])

    def configure(self, key, enabled: bool, options: dict | None = None):
        self.settings[key]["enabled"] = enabled
        if options is not None:
            self.settings[key]["options"] = deepcopy(options)

    def active(self, key):
        return self.settings[key]["enabled"]

    def load(self, key):
        if not self.active(key):
            raise PermissionError("Plugin disabled")
        return self.entries[key][1](deepcopy(self.settings[key]["options"]))

    def list(self):
        return [
            m.model_dump() | deepcopy(self.settings[key])
            for key, (m, _) in self.entries.items()
        ]
