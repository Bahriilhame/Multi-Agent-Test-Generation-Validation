"""Persistence layer for task resources."""

import sqlite3
from typing import Any


class TaskRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def create(self, title: str) -> dict[str, Any]:
        cursor = self.connection.execute("INSERT INTO tasks(title) VALUES (?)", (title,))
        self.connection.commit()
        return {"id": cursor.lastrowid, "title": title}

    def list_all(self) -> list[dict[str, Any]]:
        rows = self.connection.execute("SELECT id, title FROM tasks ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        self.connection.close()
