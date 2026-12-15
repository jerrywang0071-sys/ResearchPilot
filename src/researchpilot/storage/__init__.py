"""SQLite-backed JSON records for the trusted application data directory."""

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


class Store:
    def __init__(self, path: Path):
        self.path = Path(path).absolute()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS records (
                    seq INTEGER PRIMARY KEY,
                    collection TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    UNIQUE (collection, key)
                )
            """)

    @contextmanager
    def connection(self):
        """One connection per operation. SQLite serializes independent writers."""
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA trusted_schema=OFF")
            yield db

    def put(self, collection: str, key: str, value: dict) -> None:
        self.put_many(collection, {key: value})

    def put_many(self, collection: str, items: dict[str, dict]) -> None:
        """Commit related settings together or leave the previous values intact."""
        rows = []
        for key, value in items.items():
            if not isinstance(value, dict):
                raise TypeError("Expected a JSON object")
            rows.append(
                (
                    collection,
                    key,
                    json.dumps(value, ensure_ascii=False, allow_nan=False),
                )
            )
        with self.connection() as db:
            db.executemany(
                """
                INSERT INTO records(collection, key, value) VALUES (?, ?, ?)
                ON CONFLICT(collection, key) DO UPDATE SET value=excluded.value
            """,
                rows,
            )

    def get(self, collection: str, key: str) -> dict | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT value FROM records WHERE collection=? AND key=?",
                (collection, key),
            ).fetchone()
            return json.loads(row[0]) if row else None

    def all(self, collection: str) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT value FROM records WHERE collection=? ORDER BY seq",
                (collection,),
            )
            return [json.loads(value) for (value,) in rows]
