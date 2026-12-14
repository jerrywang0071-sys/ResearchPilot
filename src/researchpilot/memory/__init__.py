"""User-managed memory for a single local user."""

import sqlite3
from uuid import uuid4

from researchpilot.storage import Store

_VISIBLE = """(scope='global' OR
               (project_id=? AND (scope='project' OR (scope='session' AND session_id=?))))"""


def _required(*fields: str) -> None:
    if not all(isinstance(field, str) and field.strip() for field in fields):
        raise ValueError("Expected non-empty memory fields")


class Memory:
    def __init__(self, store: Store, *, enabled: bool = True):
        self.store = store
        self.enabled = enabled
        with store.connection() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    seq INTEGER PRIMARY KEY,
                    id TEXT NOT NULL UNIQUE,
                    project_id TEXT, session_id TEXT,
                    scope TEXT NOT NULL, kind TEXT NOT NULL,
                    content TEXT NOT NULL, source TEXT NOT NULL,
                    searchable TEXT NOT NULL
                )
            """)

    def list(self, project_id: str, session_id: str, q: str = "") -> list[dict]:
        if not self.enabled:
            return []
        _required(project_id, session_id)
        with self.store.connection() as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(f"""
                SELECT id, project_id, session_id, kind, scope, content, source
                FROM memories WHERE {_VISIBLE} AND instr(searchable, ?) > 0 ORDER BY seq
            """, (project_id, session_id, q.strip().casefold()))
            return [dict(row) for row in rows]

    def save(self, project_id: str, session_id: str, *, content: str, kind: str,
             scope: str, id: str | None = None, source: str = "user") -> dict:
        if not self.enabled:
            raise PermissionError("Memory disabled")
        _required(project_id, session_id, content, source, kind, scope)
        if kind not in {"working", "episodic", "semantic", "procedural"}:
            raise ValueError("Unknown memory type")
        if scope not in {"global", "project", "session"}:
            raise ValueError("Unknown memory scope")
        record = dict(id=uuid4().hex if id is None else id,
                      project_id=None if scope == "global" else project_id,
                      session_id=session_id if scope == "session" else None,
                      content=content, kind=kind, scope=scope, source=source)
        values = dict(record, searchable=content.casefold())
        with self.store.connection() as db:
            if id is None:
                db.execute("""
                    INSERT INTO memories(id, project_id, session_id, content, kind, scope, source, searchable)
                    VALUES (:id, :project_id, :session_id, :content, :kind, :scope, :source, :searchable)
                """, values)
            else:
                _required(id)
                changed = db.execute("""
                    UPDATE memories SET content=:content, kind=:kind, source=:source,
                                        searchable=:searchable
                    WHERE id=:id AND scope=:scope AND project_id IS :project_id
                        AND session_id IS :session_id
                """, values)
                if not changed.rowcount:
                    raise ValueError("Unknown memory in this scope")
        return record

    def remove(self, project_id: str, session_id: str, id: str) -> bool:
        if not self.enabled:
            raise PermissionError("Memory disabled")
        _required(project_id, session_id, id)
        with self.store.connection() as db:
            changed = db.execute(f"DELETE FROM memories WHERE id=? AND {_VISIBLE}",
                                 (id, project_id, session_id))
            return bool(changed.rowcount)
