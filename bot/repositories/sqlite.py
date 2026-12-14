"""SQLite persistence for user preferences, audit logs, and deployment templates.

Note: API tokens and root passwords are NEVER written to SQLite.
"""

import json
from pathlib import Path
from typing import Any

import aiosqlite


class SQLiteRepository:
    def __init__(self, path: Path) -> None:
        self._path = path

    async def initialize(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self._path) as db:
            await db.executescript(
                """
                PRAGMA foreign_keys = ON;
                CREATE TABLE IF NOT EXISTS telegram_users (
                    telegram_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS preferences (
                    telegram_id INTEGER PRIMARY KEY REFERENCES telegram_users(telegram_id) ON DELETE CASCADE,
                    favourite_region TEXT,
                    favourite_plan TEXT,
                    last_region TEXT,
                    last_image TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS recent_servers (
                    telegram_id INTEGER NOT NULL REFERENCES telegram_users(telegram_id) ON DELETE CASCADE,
                    linode_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    used_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (telegram_id, linode_id)
                );
                CREATE TABLE IF NOT EXISTS conversation_state (
                    telegram_id INTEGER PRIMARY KEY REFERENCES telegram_users(telegram_id) ON DELETE CASCADE,
                    state_name TEXT NOT NULL,
                    state_data TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL,
                    provider TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_audit_logs_user_time
                    ON audit_logs (telegram_id, id DESC);
                CREATE TABLE IF NOT EXISTS deploy_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    region TEXT NOT NULL,
                    image TEXT NOT NULL,
                    plan TEXT NOT NULL,
                    backups_enabled INTEGER NOT NULL DEFAULT 0,
                    private_ip INTEGER NOT NULL DEFAULT 0,
                    firewall_id TEXT,
                    ssh_key_id TEXT,
                    tags TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (telegram_id, provider, name)
                );
                """
            )
            await db.commit()

    async def upsert_user(self, telegram_id: int, username: str | None, first_name: str | None) -> None:
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                """INSERT INTO telegram_users (telegram_id, username, first_name) VALUES (?, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET username=excluded.username,
                first_name=excluded.first_name, updated_at=CURRENT_TIMESTAMP""",
                (telegram_id, username, first_name),
            )
            await db.commit()

    async def record_server(self, telegram_id: int, linode_id: int | str, label: str) -> None:
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                """INSERT INTO recent_servers (telegram_id, linode_id, label) VALUES (?, ?, ?)
                ON CONFLICT(telegram_id, linode_id) DO UPDATE SET label=excluded.label, used_at=CURRENT_TIMESTAMP""",
                (telegram_id, str(linode_id), label),
            )
            await db.commit()

    async def get_preferences(self, telegram_id: int) -> dict[str, Any]:
        async with aiosqlite.connect(self._path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                "SELECT last_region, last_image FROM preferences WHERE telegram_id = ?",
                (telegram_id,),
            )
            row = await cursor.fetchone()
            return dict(row) if row else {}

    async def save_last_choices(self, telegram_id: int, last_region: str, last_image: str) -> None:
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                """INSERT INTO preferences (telegram_id, last_region, last_image) VALUES (?, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    last_region=excluded.last_region,
                    last_image=excluded.last_image,
                    updated_at=CURRENT_TIMESTAMP""",
                (telegram_id, last_region, last_image),
            )
            await db.commit()

    # ── Audit Log ─────────────────────────────────────────────────────────────

    async def log_action(
        self,
        telegram_id: int,
        provider: str,
        action: str,
        target: str,
        details: str = "",
    ) -> None:
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                """INSERT INTO audit_logs (telegram_id, provider, action, target, details)
                VALUES (?, ?, ?, ?, ?)""",
                (telegram_id, provider, action, target, details),
            )
            await db.commit()

    async def get_audit_logs(self, telegram_id: int, limit: int = 20) -> list[dict[str, Any]]:
        async with aiosqlite.connect(self._path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """SELECT id, provider, action, target, details, created_at
                FROM audit_logs
                WHERE telegram_id = ?
                ORDER BY id DESC
                LIMIT ?""",
                (telegram_id, limit),
            )
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]

    # ── Deploy Templates (never stores passwords or API tokens) ───────────────

    async def save_template(
        self,
        telegram_id: int,
        name: str,
        provider: str,
        region: str,
        image: str,
        plan: str,
        backups_enabled: bool = False,
        private_ip: bool = False,
        firewall_id: int | str | None = None,
        ssh_key_id: int | str | None = None,
        tags: list[str] | None = None,
    ) -> int:
        tags_json = json.dumps(tags or [])
        fw_str = str(firewall_id) if firewall_id is not None else None
        key_str = str(ssh_key_id) if ssh_key_id is not None else None
        async with aiosqlite.connect(self._path) as db:
            cursor = await db.execute(
                """INSERT INTO deploy_templates
                    (telegram_id, name, provider, region, image, plan,
                     backups_enabled, private_ip, firewall_id, ssh_key_id, tags)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(telegram_id, provider, name) DO UPDATE SET
                    region=excluded.region,
                    image=excluded.image,
                    plan=excluded.plan,
                    backups_enabled=excluded.backups_enabled,
                    private_ip=excluded.private_ip,
                    firewall_id=excluded.firewall_id,
                    ssh_key_id=excluded.ssh_key_id,
                    tags=excluded.tags,
                    created_at=CURRENT_TIMESTAMP""",
                (
                    telegram_id,
                    name,
                    provider,
                    region,
                    image,
                    plan,
                    int(backups_enabled),
                    int(private_ip),
                    fw_str,
                    key_str,
                    tags_json,
                ),
            )
            await db.commit()
            return int(cursor.lastrowid or 0)

    async def list_templates(self, telegram_id: int, provider: str | None = None) -> list[dict[str, Any]]:
        async with aiosqlite.connect(self._path) as db:
            db.row_factory = aiosqlite.Row
            if provider:
                cursor = await db.execute(
                    """SELECT * FROM deploy_templates
                    WHERE telegram_id = ? AND provider = ?
                    ORDER BY created_at DESC, id DESC""",
                    (telegram_id, provider),
                )
            else:
                cursor = await db.execute(
                    """SELECT * FROM deploy_templates
                    WHERE telegram_id = ?
                    ORDER BY created_at DESC, id DESC""",
                    (telegram_id,),
                )
            rows = await cursor.fetchall()
            result = []
            for r in rows:
                d = dict(r)
                d["backups_enabled"] = bool(d["backups_enabled"])
                d["private_ip"] = bool(d["private_ip"])
                try:
                    d["tags"] = json.loads(d.get("tags") or "[]")
                except json.JSONDecodeError:
                    d["tags"] = []
                result.append(d)
            return result

    async def get_template(self, telegram_id: int, template_id: int) -> dict[str, Any] | None:
        async with aiosqlite.connect(self._path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                "SELECT * FROM deploy_templates WHERE telegram_id = ? AND id = ?",
                (telegram_id, template_id),
            )
            row = await cursor.fetchone()
            if not row:
                return None
            d = dict(row)
            d["backups_enabled"] = bool(d["backups_enabled"])
            d["private_ip"] = bool(d["private_ip"])
            try:
                d["tags"] = json.loads(d.get("tags") or "[]")
            except json.JSONDecodeError:
                d["tags"] = []
            return d

    async def delete_template(self, telegram_id: int, template_id: int) -> None:
        async with aiosqlite.connect(self._path) as db:
            await db.execute(
                "DELETE FROM deploy_templates WHERE telegram_id = ? AND id = ?",
                (telegram_id, template_id),
            )
            await db.commit()
