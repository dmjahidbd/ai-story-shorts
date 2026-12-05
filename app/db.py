#!/usr/bin/env python3
"""AI Content Platform — SQLite database layer.

Manages connection, schema creation, and migration system for the platform.
All state is persisted in a single SQLite database file for zero-config deployment.
"""
import json
import os
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "platform.db"

# Thread-local storage for database connections
_local = threading.local()


def get_connection() -> sqlite3.Connection:
    """Get a thread-local SQLite connection.

    Returns a connection that is reused within the same thread,
    ensuring thread safety without connection sharing.
    """
    if not hasattr(_local, "conn") or _local.conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(DB_PATH), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return _local.conn


def close_connection():
    """Close the thread-local database connection."""
    if hasattr(_local, "conn") and _local.conn is not None:
        _local.conn.close()
        _local.conn = None


def execute(query: str, params: Optional[Dict[str, Any]] = None) -> sqlite3.Cursor:
    """Execute a SQL query and commit.

    Args:
        query: SQL query with optional named parameters (:name)
        params: Dictionary of parameter values

    Returns:
        Cursor with results (if SELECT) or execution info
    """
    conn = get_connection()
    cursor = conn.cursor()
    if params:
        cursor.execute(query, params)
    else:
        cursor.execute(query)
    conn.commit()
    return cursor


def fetch_one(query: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Fetch a single row as a dictionary.

    Args:
        query: SQL query with optional named parameters
        params: Dictionary of parameter values

    Returns:
        Dictionary representing the row, or None if no row found
    """
    cursor = execute(query, params)
    row = cursor.fetchone()
    return dict(row) if row else None


def fetch_all(query: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Fetch all rows as dictionaries.

    Args:
        query: SQL query with optional named parameters
        params: Dictionary of parameter values

    Returns:
        List of dictionaries representing the rows
    """
    cursor = execute(query, params)
    rows = cursor.fetchall()
    return [dict(row) for row in rows]


def fetch_all_no_commit(query: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Fetch all rows without committing (for read-only queries).

    Args:
        query: SQL query with optional named parameters
        params: Dictionary of parameter values

    Returns:
        List of dictionaries representing the rows
    """
    conn = get_connection()
    cursor = conn.cursor()
    if params:
        cursor.execute(query, params)
    else:
        cursor.execute(query)
    rows = cursor.fetchall()
    return [dict(row) for row in rows]


def insert_and_return_id(query: str, params: Dict[str, Any]) -> int:
    """Execute an INSERT and return the new row ID.

    Args:
        query: INSERT SQL query with named parameters
        params: Dictionary of parameter values

    Returns:
        The integer ID of the newly inserted row
    """
    cursor = execute(query, params)
    return cursor.lastrowid


# ------------------------------------------------------------------ Migration system

MIGRATIONS_DIR = ROOT / "migrations"


def get_current_version() -> int:
    """Get the current schema version.

    Returns:
        Current version number, or 0 if the table doesn't exist yet.
    """
    conn = get_connection()
    cursor = conn.cursor()
    try:
        # Check if schema_migrations table exists
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        )
        if not cursor.fetchone():
            return 0
        cursor.execute("SELECT MAX(version) as version FROM schema_migrations")
        row = cursor.fetchone()
        return row["version"] if row and row["version"] else 0
    except Exception:
        return 0


def get_pending_migrations() -> List[Path]:
    """Get list of pending migration files.

    Returns:
        List of migration file paths that haven't been applied yet.
    """
    current_version = get_current_version()
    pending = []

    if not MIGRATIONS_DIR.exists():
        return pending

    for migration_file in sorted(MIGRATIONS_DIR.glob("*.sql")):
        version_str = migration_file.stem  # e.g., "001_initial"
        # Extract numeric prefix from filename (e.g., "001_initial" -> 1)
        try:
            version = int(''.join(c for c in version_str if c.isdigit()) or '0')
            if version > current_version:
                pending.append(migration_file)
        except ValueError:
            continue

    return pending


def run_migrations() -> List[str]:
    """Run all pending database migrations.

    Returns:
        List of migration versions that were applied.
    """
    applied = []
    pending = get_pending_migrations()

    if not pending:
        return applied

    conn = get_connection()
    cursor = conn.cursor()

    for migration_file in pending:
        version_str = migration_file.stem
        # Extract numeric prefix from filename (e.g., "001_initial" -> 1)
        try:
            version = int(''.join(c for c in version_str if c.isdigit()) or '0')
        except ValueError:
            continue

        # Read and execute the migration SQL
        sql = migration_file.read_text()
        try:
            cursor.executescript(sql)
            # Record the migration version
            cursor.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (:version, :applied_at)",
                {
                    "version": version,
                    "applied_at": datetime.now().isoformat()
                }
            )
            conn.commit()
            applied.append(version_str)
        except Exception as e:
            conn.rollback()
            raise RuntimeError(f"Migration {version_str} failed: {e}")

    return applied


# ------------------------------------------------------------------ JSON state migration

def migrate_json_state():
    """Migrate existing JSON state files to the database.

    Imports data from keys.json, channels.json, uploads.json, and usage.json
    into the corresponding database tables. Preserves existing JSON files as fallback.
    """
    keys_file = ROOT / "keys.json"
    channels_file = ROOT / "channels.json"
    uploads_file = ROOT / "uploads.json"
    usage_file = ROOT / "usage.json"

    # Migrate API keys
    if keys_file.exists():
        try:
            keys = json.loads(keys_file.read_text()) if keys_file.read_text().strip() else []
            for key_data in keys:
                if isinstance(key_data, dict):
                    provider = key_data.get("provider", "gemini")
                    key_value = key_data.get("key", "")
                    if key_value:
                        execute(
                            """
                            INSERT OR IGNORE INTO api_keys (provider, model, key, label, free_only)
                            VALUES (:provider, :model, :key, :label, :free_only)
                            """,
                            {
                                "provider": provider,
                                "model": key_data.get("model", ""),
                                "key": key_value,
                                "label": key_data.get("label", provider),
                                "free_only": 1
                            }
                        )
        except Exception:
            pass

    # Migrate YouTube channels
    if channels_file.exists():
        try:
            channels = json.loads(channels_file.read_text()) if channels_file.read_text().strip() else []
            for ch in channels:
                if isinstance(ch, dict):
                    name = ch.get("name", "Unknown")
                    channel_id = ch.get("channel_id", "")
                    if channel_id:
                        execute(
                            """
                            INSERT OR IGNORE INTO youtube_channels
                            (name, channel_id, token_file, category, language, privacy)
                            VALUES (:name, :channel_id, :token_file, :category, :language, :privacy)
                            """,
                            {
                                "name": name,
                                "channel_id": channel_id,
                                "token_file": ch.get("token_file", ""),
                                "category": ch.get("category", ""),
                                "language": ch.get("language", "en"),
                                "privacy": ch.get("privacy", "public")
                            }
                        )
        except Exception:
            pass

    # Migrate upload history
    if uploads_file.exists():
        try:
            uploads = json.loads(uploads_file.read_text()) if uploads_file.read_text().strip() else []
            for upload in uploads:
                if isinstance(upload, dict):
                    video_path = upload.get("video_path", "")
                    if video_path:
                        execute(
                            """
                            INSERT OR IGNORE INTO final_videos
                            (project_id, path, metadata, status)
                            VALUES (:project_id, :path, :metadata, :status)
                            """,
                            {
                                "project_id": "legacy",
                                "path": video_path,
                                "metadata": json.dumps(upload),
                                "status": "completed"
                            }
                        )
        except Exception:
            pass

    # Migrate API usage
    if usage_file.exists():
        try:
            usage = json.loads(usage_file.read_text()) if usage_file.read_text().strip() else []
            for usage_entry in usage:
                if isinstance(usage_entry, dict):
                    date_str = usage_entry.get("date", datetime.now().strftime("%Y-%m-%d"))
                    provider = usage_entry.get("provider", "unknown")
                    execute(
                        """
                        INSERT OR IGNORE INTO api_usage (date, provider, ok, error)
                        VALUES (:date, :provider, :ok, :error)
                        """,
                        {
                            "date": date_str,
                            "provider": provider,
                            "ok": usage_entry.get("ok", 0),
                            "error": usage_entry.get("error", 0)
                        }
                    )
        except Exception:
            pass


# ------------------------------------------------------------------ Initialization

def initialize_database():
    """Initialize the database with schema and run migrations.

    Creates the database file if it doesn't exist, runs all pending
    migrations, and migrates existing JSON state.

    Returns:
        List of migration versions that were applied.
    """
    applied = run_migrations()
    if applied:
        # First time setup or new migrations — migrate JSON state
        migrate_json_state()
    return applied


def database_exists() -> bool:
    """Check if the database file exists.

    Returns:
        True if the database file exists, False otherwise.
    """
    return DB_PATH.exists()
