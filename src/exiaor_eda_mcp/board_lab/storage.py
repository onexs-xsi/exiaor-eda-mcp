"""Lazy SQLite schema owned exclusively by the Board Lab vertical slice."""
from __future__ import annotations

import sqlite3

TABLES = (
    'board_lab_mirror_labels',
    'board_lab_run_samples',
    'board_lab_writebacks',
    'board_lab_map_notes',
    'board_lab_writeback_ops',
    'board_lab_routing_profiles',
    'board_lab_retained_candidates',
    'board_lab_archived_history',
)


def ensure_schema(db: sqlite3.Connection) -> None:
    """Create Board Lab SQLite tables on demand when the feature is initialized."""
    db.execute('CREATE TABLE IF NOT EXISTS board_lab_mirror_labels (mirror_id TEXT PRIMARY KEY, value TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS board_lab_run_samples (run_id TEXT, round INTEGER, value TEXT NOT NULL, PRIMARY KEY(run_id,round))')
    db.execute('CREATE TABLE IF NOT EXISTS board_lab_writebacks (plan_id TEXT PRIMARY KEY, value TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS board_lab_map_notes (id TEXT PRIMARY KEY, version_id TEXT NOT NULL, value TEXT NOT NULL)')
    db.execute('CREATE INDEX IF NOT EXISTS board_lab_map_notes_version ON board_lab_map_notes(version_id)')
    db.execute('CREATE TABLE IF NOT EXISTS board_lab_writeback_ops (plan_id TEXT, op_index INTEGER, value TEXT NOT NULL, PRIMARY KEY(plan_id,op_index))')
    db.execute('CREATE TABLE IF NOT EXISTS board_lab_routing_profiles (mirror_id TEXT PRIMARY KEY, value TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS board_lab_retained_candidates (branch_id TEXT PRIMARY KEY, name TEXT NOT NULL)')
    db.execute('''CREATE TABLE IF NOT EXISTS board_lab_archived_history (
        item_id TEXT PRIMARY KEY, mirror_id TEXT NOT NULL, kind TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS board_lab_archived_mirror ON board_lab_archived_history(mirror_id)')
    db.commit()
