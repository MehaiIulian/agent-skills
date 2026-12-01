"""User repository with parameterized queries."""
import sqlite3


def get_user(conn: sqlite3.Connection, user_id: int):
    row = conn.execute("SELECT id, email FROM users WHERE id = ?", (user_id,)).fetchone()
    return {"id": row[0], "email": row[1]} if row else None


def list_users(conn: sqlite3.Connection, limit: int = 50):
    limit = max(1, min(int(limit), 100))
    return conn.execute("SELECT id, email FROM users ORDER BY id LIMIT ?", (limit,)).fetchall()
