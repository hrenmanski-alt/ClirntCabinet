"""Smoke-тест автопостинга: временная БД, mock-провайдер, без реальных отправок."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

tmp = tempfile.mkdtemp(prefix="cc-social-")
os.environ["DB_PATH"] = str(Path(tmp) / "app.db")
os.environ["SOCIAL_WORKER"] = "0"
os.environ["SOCIAL_DAILY_LIMIT"] = "5"
os.environ["SOCIAL_MAX_BATCH"] = "5"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)
ok = 0


def check(name: str, condition: bool) -> None:
    global ok
    if not condition:
        raise AssertionError(name)
    ok += 1
    print(f"ok - {name}")


def main() -> None:
    check("health", client.get("/api/health").json()["status"] == "ok")

    r = client.post("/api/social/channels", json={"provider": "mock", "name": "Тест"})
    check("unauthorized 401", r.status_code == 401)

    r = client.post("/register", data={"email": "social@test.ru", "password": "secret123"})
    check("register", r.status_code in (200, 302))

    r = client.post("/api/social/channels", json={"provider": "mock", "name": "Демо"})
    check("channel created", r.status_code == 200 and r.json()["ok"])
    channel_id = r.json()["id"]

    client.post(
        "/api/social/channels",
        json={
            "provider": "telegram",
            "name": "Телеграм",
            "token": "SUPER_SECRET_TOKEN",
            "chat_id": "@test",
        },
    )
    r = client.get("/api/social/channels")
    body = r.text
    check("token not exposed", "SUPER_SECRET_TOKEN" not in body and "***" in body)

    r = client.post(
        "/api/social/batch",
        json={"channel_id": channel_id, "items": ["Пост 1", "Пост 2", "Пост 3"]},
    )
    check("batch created", r.status_code == 200 and r.json()["created"] == 3)
    check("preview limited", len(r.json()["preview"]) == 3)
    ids = []

    r = client.get("/api/social/posts")
    ids = [p["id"] for p in r.json()]
    check("posts in journal", len(ids) == 3)
    check("all drafts", all(p["status"] == "draft" for p in r.json()))

    r = client.post("/api/social/publish", json={"ids": ids, "confirm": False})
    check("confirm required", r.status_code == 400)
    check("nothing sent", client.get("/api/social/limits").json()["sent_today"] == 0)

    r = client.post("/api/social/publish", json={"ids": ids, "confirm": True})
    check("publish", r.status_code == 200 and r.json()["sent"] == 3)

    limits = client.get("/api/social/limits").json()
    check("limit counted", limits["sent_today"] == 3 and limits["remaining"] == 2)

    r = client.post("/api/social/publish", json={"ids": ids, "confirm": True})
    check(
        "repeat is safe",
        r.status_code == 200 and r.json()["sent"] == 0 and r.json()["skipped"] == 3,
    )

    r = client.post("/api/social/batch", json={"channel_id": channel_id, "items": ["x"] * 10})
    check("batch cap", r.status_code == 400)

    r = client.post(
        "/api/social/posts",
        json={"channel_id": channel_id, "text": "Отложенный", "scheduled_at": 1},
    )
    check("scheduled post", r.status_code == 200 and r.json()["status"] == "scheduled")

    print(f"\nAll {ok} checks passed")


if __name__ == "__main__":
    main()
