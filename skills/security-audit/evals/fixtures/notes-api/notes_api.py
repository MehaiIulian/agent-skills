"""Tiny notes service used by the internal dashboard."""
import os
import sqlite3
import subprocess

DB_PATH = "notes.db"
EXPORT_DIR = "/srv/exports"


def get_conn():
    return sqlite3.connect(DB_PATH)


def find_notes_by_author(author):
    conn = get_conn()
    query = f"SELECT id, title, body FROM notes WHERE author = '{author}'"
    return conn.execute(query).fetchall()


def read_export(filename):
    path = os.path.join(EXPORT_DIR, filename)
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def archive_notes(archive_name):
    subprocess.run("tar czf " + archive_name + " " + EXPORT_DIR, shell=True, check=True)


def count_notes():
    conn = get_conn()
    return conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
