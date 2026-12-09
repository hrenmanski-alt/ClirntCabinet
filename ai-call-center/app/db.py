from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

_DB_PATH = Path(
    os.getenv("DB_PATH", str(Path(__file__).resolve().parent.parent / "data" / "app.db"))
)
_DB_PATH.parent.mkdir(parents=True, exist_ok=True)


class _ClosingConnection(sqlite3.Connection):
    """SQLite Connection, который реально закрывается при выходе из `with`.

    Стандартный `sqlite3.Connection.__exit__` только коммитит/откатывает,
    но оставляет соединение (и файловый дескриптор) открытым. При частых
    вызовах из фоновых воркеров это приводит к исчерпанию лимита FD.
    """

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH, timeout=10, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE,
                salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                template TEXT NOT NULL,
                title TEXT NOT NULL,
                data TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'draft',
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS workflows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                recipe TEXT NOT NULL,
                title TEXT NOT NULL,
                config TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'created',
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invoices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                amount INTEGER NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                provider TEXT NOT NULL DEFAULT 'mock',
                phone TEXT NOT NULL DEFAULT '',
                scenario TEXT NOT NULL DEFAULT 'sales',
                status TEXT NOT NULL DEFAULT 'created',
                transcript TEXT NOT NULL DEFAULT '[]',
                result TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                finished_at REAL
            );
            CREATE TABLE IF NOT EXISTS social_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                provider TEXT NOT NULL,
                name TEXT NOT NULL,
                config TEXT NOT NULL DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS social_posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                channel_id INTEGER NOT NULL REFERENCES social_channels(id) ON DELETE CASCADE,
                text TEXT NOT NULL DEFAULT '',
                media_url TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'draft',
                external_id TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                scheduled_at REAL,
                created_at REAL NOT NULL,
                published_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_social_posts_user ON social_posts(user_id, status);
            CREATE INDEX IF NOT EXISTS idx_social_posts_due ON social_posts(status, scheduled_at);

            CREATE TABLE IF NOT EXISTS mail_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                provider TEXT NOT NULL DEFAULT 'smtp',
                name TEXT NOT NULL,
                host TEXT NOT NULL DEFAULT 'smtp.gmail.com',
                port INTEGER NOT NULL DEFAULT 587,
                username TEXT NOT NULL DEFAULT '',
                password TEXT NOT NULL DEFAULT '',
                from_addr TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mail_contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                email TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                token TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at REAL NOT NULL,
                unsubscribed_at REAL,
                UNIQUE(user_id, email)
            );
            CREATE INDEX IF NOT EXISTS idx_mail_contacts_user ON mail_contacts(user_id, status);
            CREATE TABLE IF NOT EXISTS mail_campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                channel_id INTEGER NOT NULL REFERENCES mail_channels(id) ON DELETE CASCADE,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                base_url TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'draft',
                total INTEGER NOT NULL DEFAULT 0,
                sent INTEGER NOT NULL DEFAULT 0,
                failed INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL
            );
            CREATE TABLE IF NOT EXISTS mail_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                campaign_id INTEGER NOT NULL REFERENCES mail_campaigns(id) ON DELETE CASCADE,
                contact_id INTEGER NOT NULL REFERENCES mail_contacts(id) ON DELETE CASCADE,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                error TEXT NOT NULL DEFAULT '',
                sent_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_mail_queue_campaign ON mail_queue(campaign_id, status);
            """
        )


# ── Пароли ──────────────────────────────────────────────────────────────────
def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 120_000).hex()
    return salt, digest


def verify_password(password: str, salt: str, digest: str) -> bool:
    return secrets.compare_digest(hash_password(password, salt)[1], digest)


# ── Пользователи и сессии ───────────────────────────────────────────────────
def create_user(email: str, password: str) -> int | None:
    email = email.strip().lower()
    salt, digest = hash_password(password)
    try:
        with connect() as conn:
            cur = conn.execute(
                "INSERT INTO users (email, salt, password_hash, created_at) VALUES (?,?,?,?)",
                (email, salt, digest, time.time()),
            )
            return int(cur.lastrowid)
    except sqlite3.IntegrityError:
        return None


def get_user_by_email(email: str) -> sqlite3.Row | None:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM users WHERE email = ?", (email.strip().lower(),)
        ).fetchone()


def get_user_by_id(user_id: int) -> sqlite3.Row | None:
    with connect() as conn:
        return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with connect() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at) VALUES (?,?,?)",
            (token, user_id, time.time()),
        )
    return token


def get_session_user(token: str | None) -> sqlite3.Row | None:
    if not token:
        return None
    with connect() as conn:
        return conn.execute(
            """SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token = ?""",
            (token,),
        ).fetchone()


def delete_session(token: str | None) -> None:
    if not token:
        return
    with connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


# ── Проекты пользователя ────────────────────────────────────────────────────
def create_site(user_id: int, template: str, title: str, data: dict[str, Any]) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO sites (user_id, template, title, data, created_at) VALUES (?,?,?,?,?)",
            (user_id, template, title, json.dumps(data, ensure_ascii=False), time.time()),
        )
        return int(cur.lastrowid)


def list_sites(user_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM sites WHERE user_id = ? ORDER BY created_at DESC", (user_id,)
        ).fetchall()


def create_workflow(user_id: int, recipe: str, title: str, config: dict[str, Any]) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO workflows (user_id, recipe, title, config, created_at) VALUES (?,?,?,?,?)",
            (user_id, recipe, title, json.dumps(config, ensure_ascii=False), time.time()),
        )
        return int(cur.lastrowid)


def list_workflows(user_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM workflows WHERE user_id = ? ORDER BY created_at DESC", (user_id,)
        ).fetchall()


def create_invoice(user_id: int, amount: int, description: str) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO invoices (user_id, amount, description, created_at) VALUES (?,?,?,?)",
            (user_id, amount, description, time.time()),
        )
        return int(cur.lastrowid)


def list_invoices(user_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM invoices WHERE user_id = ? ORDER BY created_at DESC", (user_id,)
        ).fetchall()


def pay_invoice(invoice_id: int, user_id: int) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE invoices SET status = 'paid' WHERE id = ? AND user_id = ?",
            (invoice_id, user_id),
        )


# ── Звонки ──────────────────────────────────────────────────────────────────
def create_call(user_id: int, phone: str, scenario: str, provider: str) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO calls (user_id, provider, phone, scenario, status, created_at)
               VALUES (?,?,?,?,?,?)""",
            (user_id, provider, phone, scenario, "created", time.time()),
        )
        return int(cur.lastrowid)


def list_calls(user_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM calls WHERE user_id = ? ORDER BY created_at DESC", (user_id,)
        ).fetchall()


def get_call(call_id: int, user_id: int | None = None) -> sqlite3.Row | None:
    with connect() as conn:
        if user_id is None:
            return conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
        return conn.execute(
            "SELECT * FROM calls WHERE id = ? AND user_id = ?", (call_id, user_id)
        ).fetchone()


def set_call_status(call_id: int, status: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE calls SET status = ? WHERE id = ?", (status, call_id))


def append_transcript(call_id: int, role: str, text: str) -> None:
    with connect() as conn:
        row = conn.execute("SELECT transcript FROM calls WHERE id = ?", (call_id,)).fetchone()
        if not row:
            return
        transcript = json.loads(row["transcript"] or "[]")
        transcript.append({"role": role, "text": text})
        conn.execute(
            "UPDATE calls SET transcript = ? WHERE id = ?",
            (json.dumps(transcript, ensure_ascii=False), call_id),
        )


def finish_call(call_id: int, result: str = "", status: str = "completed") -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE calls SET status = ?, result = ?, finished_at = ? WHERE id = ?",
            (status, result, time.time(), call_id),
        )


def stats(user_id: int) -> dict[str, int]:
    with connect() as conn:
        def count(table: str) -> int:
            return conn.execute(
                f"SELECT COUNT(*) AS n FROM {table} WHERE user_id = ?", (user_id,)
            ).fetchone()["n"]

        return {
            "sites": count("sites"),
            "workflows": count("workflows"),
            "invoices": count("invoices"),
            "calls": count("calls"),
            "posts": count("social_posts"),
        }


# ── Автопостинг ─────────────────────────────────────────────────────────────
def create_social_channel(user_id: int, provider: str, name: str, config: dict[str, Any]) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO social_channels (user_id, provider, name, config, created_at)
               VALUES (?,?,?,?,?)""",
            (user_id, provider, name.strip(), json.dumps(config, ensure_ascii=False), time.time()),
        )
        return int(cur.lastrowid)


def list_social_channels(user_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM social_channels WHERE user_id = ? ORDER BY created_at DESC", (user_id,)
        ).fetchall()


def get_social_channel(channel_id: int, user_id: int | None = None) -> sqlite3.Row | None:
    with connect() as conn:
        if user_id is None:
            return conn.execute("SELECT * FROM social_channels WHERE id = ?", (channel_id,)).fetchone()
        return conn.execute(
            "SELECT * FROM social_channels WHERE id = ? AND user_id = ?", (channel_id, user_id)
        ).fetchone()


def delete_social_channel(channel_id: int, user_id: int) -> None:
    with connect() as conn:
        conn.execute(
            "DELETE FROM social_channels WHERE id = ? AND user_id = ?", (channel_id, user_id)
        )


def create_social_post(
    user_id: int,
    channel_id: int,
    text: str,
    media_url: str = "",
    scheduled_at: float | None = None,
) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO social_posts
               (user_id, channel_id, text, media_url, status, scheduled_at, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (
                user_id,
                channel_id,
                text.strip(),
                media_url.strip(),
                "scheduled" if scheduled_at else "draft",
                scheduled_at,
                time.time(),
            ),
        )
        return int(cur.lastrowid)


def list_social_posts(user_id: int, limit: int = 100) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM social_posts WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()


def get_social_post(post_id: int, user_id: int | None = None) -> sqlite3.Row | None:
    with connect() as conn:
        if user_id is None:
            return conn.execute("SELECT * FROM social_posts WHERE id = ?", (post_id,)).fetchone()
        return conn.execute(
            "SELECT * FROM social_posts WHERE id = ? AND user_id = ?", (post_id, user_id)
        ).fetchone()


def due_social_posts(limit: int = 20) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            """SELECT * FROM social_posts
               WHERE status = 'scheduled' AND scheduled_at <= ?
               ORDER BY scheduled_at LIMIT ?""",
            (time.time(), limit),
        ).fetchall()


def set_social_post_status(post_id: int, status: str, error: str = "", external_id: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE social_posts SET status = ?, error = ?, external_id = ? WHERE id = ?",
            (status, error[:500], external_id[:200], post_id),
        )


def mark_social_post_published(post_id: int, external_id: str = "") -> None:
    with connect() as conn:
        conn.execute(
            """UPDATE social_posts
               SET status = 'published', external_id = ?, published_at = ?, error = ''
               WHERE id = ?""",
            (external_id[:200], time.time(), post_id),
        )


def posts_sent_today(user_id: int) -> int:
    day_start = time.time() - 86400
    with connect() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS n FROM social_posts
               WHERE user_id = ? AND status = 'published' AND published_at >= ?""",
            (user_id, day_start),
        ).fetchone()
        return int(row["n"])


# ── Email-рассылки ──────────────────────────────────────────────────────────
def create_mail_channel(
    user_id: int,
    name: str,
    provider: str,
    host: str,
    port: int,
    username: str,
    password: str,
    from_addr: str,
) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO mail_channels
               (user_id, name, provider, host, port, username, password, from_addr, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                user_id,
                name.strip(),
                provider,
                host.strip(),
                int(port),
                username.strip(),
                password,
                from_addr.strip(),
                time.time(),
            ),
        )
        return int(cur.lastrowid)


def list_mail_channels(user_id: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM mail_channels WHERE user_id = ? ORDER BY created_at DESC", (user_id,)
        ).fetchall()


def get_mail_channel(channel_id: int, user_id: int | None = None) -> sqlite3.Row | None:
    with connect() as conn:
        if user_id is None:
            return conn.execute("SELECT * FROM mail_channels WHERE id = ?", (channel_id,)).fetchone()
        return conn.execute(
            "SELECT * FROM mail_channels WHERE id = ? AND user_id = ?", (channel_id, user_id)
        ).fetchone()


def delete_mail_channel(channel_id: int, user_id: int) -> None:
    with connect() as conn:
        conn.execute(
            "DELETE FROM mail_channels WHERE id = ? AND user_id = ?", (channel_id, user_id)
        )


def import_mail_contacts(user_id: int, items: list[tuple[str, str]]) -> tuple[int, int]:
    added = 0
    skipped = 0
    with connect() as conn:
        for email, name in items:
            email = email.strip().lower()
            if "@" not in email or "." not in email.split("@")[-1]:
                skipped += 1
                continue
            try:
                conn.execute(
                    """INSERT INTO mail_contacts (user_id, email, name, token, created_at)
                       VALUES (?,?,?,?,?)""",
                    (user_id, email, name.strip(), secrets.token_urlsafe(16), time.time()),
                )
                added += 1
            except sqlite3.IntegrityError:
                skipped += 1
    return added, skipped


def list_mail_contacts(user_id: int, status: str = "", limit: int = 100) -> list[sqlite3.Row]:
    with connect() as conn:
        if status:
            return conn.execute(
                """SELECT id, email, name, status, created_at FROM mail_contacts
                   WHERE user_id = ? AND status = ? ORDER BY id LIMIT ?""",
                (user_id, status, limit),
            ).fetchall()
        return conn.execute(
            """SELECT id, email, name, status, created_at FROM mail_contacts
               WHERE user_id = ? ORDER BY id DESC LIMIT ?""",
            (user_id, limit),
        ).fetchall()


def count_mail_contacts(user_id: int) -> dict[str, int]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM mail_contacts WHERE user_id = ? GROUP BY status",
            (user_id,),
        ).fetchall()
        return {row["status"]: int(row["n"]) for row in rows}


def unsubscribe_contact(token: str) -> bool:
    with connect() as conn:
        cur = conn.execute(
            """UPDATE mail_contacts SET status = 'unsubscribed', unsubscribed_at = ?
               WHERE token = ? AND status = 'active'""",
            (time.time(), token),
        )
        return cur.rowcount > 0


def create_mail_campaign(
    user_id: int, channel_id: int, subject: str, body: str, base_url: str, contact_ids: list[int]
) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO mail_campaigns
               (user_id, channel_id, subject, body, base_url, total, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (user_id, channel_id, subject.strip(), body, base_url.strip(), len(contact_ids), time.time()),
        )
        campaign_id = int(cur.lastrowid)
        for contact_id in contact_ids:
            conn.execute(
                """INSERT INTO mail_queue (user_id, campaign_id, contact_id, subject, body)
                   VALUES (?,?,?,?,?)""",
                (user_id, campaign_id, contact_id, subject.strip(), body),
            )
        return campaign_id


def list_mail_campaigns(user_id: int, limit: int = 50) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM mail_campaigns WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()


def get_mail_campaign(campaign_id: int, user_id: int | None = None) -> sqlite3.Row | None:
    with connect() as conn:
        if user_id is None:
            return conn.execute("SELECT * FROM mail_campaigns WHERE id = ?", (campaign_id,)).fetchone()
        return conn.execute(
            "SELECT * FROM mail_campaigns WHERE id = ? AND user_id = ?", (campaign_id, user_id)
        ).fetchone()


def set_mail_campaign_status(campaign_id: int, status: str, error: str = "") -> None:
    with connect() as conn:
        column = "finished_at" if status in ("completed", "failed", "cancelled") else "started_at"
        conn.execute(
            f"UPDATE mail_campaigns SET status = ?, error = ?, {column} = ? WHERE id = ?",
            (status, error[:500], time.time(), campaign_id),
        )


def bump_mail_campaign(campaign_id: int, ok: bool) -> None:
    field = "sent" if ok else "failed"
    with connect() as conn:
        conn.execute(
            f"UPDATE mail_campaigns SET {field} = {field} + 1 WHERE id = ?", (campaign_id,)
        )


def pending_mail_queue(campaign_id: int, limit: int) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            """SELECT q.*, c.email, c.name, c.token FROM mail_queue q
               JOIN mail_contacts c ON c.id = q.contact_id
               WHERE q.campaign_id = ? AND q.status = 'pending' AND c.status = 'active'
               ORDER BY q.id LIMIT ?""",
            (campaign_id, limit),
        ).fetchall()


def queue_remaining(campaign_id: int) -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM mail_queue WHERE campaign_id = ? AND status = 'pending'",
                (campaign_id,),
            ).fetchone()["n"]
        )


def set_mail_queue_status(queue_id: int, status: str, error: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE mail_queue SET status = ?, error = ?, sent_at = ? WHERE id = ?",
            (status, error[:500], time.time() if status == "sent" else None, queue_id),
        )


def queued_mail_campaigns() -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM mail_campaigns WHERE status IN ('queued','running') ORDER BY id"
        ).fetchall()


def mails_sent_today(user_id: int) -> int:
    day_start = time.time() - 86400
    with connect() as conn:
        return int(
            conn.execute(
                """SELECT COUNT(*) AS n FROM mail_queue
                   WHERE user_id = ? AND status = 'sent' AND sent_at >= ?""",
                (user_id, day_start),
            ).fetchone()["n"]
        )
