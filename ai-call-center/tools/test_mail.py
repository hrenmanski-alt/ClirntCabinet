"""Smoke-тест email-рассылки: mock-канал, временная БД, без реальных писем."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

tmp = tempfile.mkdtemp(prefix="cc-mail-")
os.environ["DB_PATH"] = str(Path(tmp) / "app.db")
os.environ["SOCIAL_WORKER"] = "0"
os.environ["MAIL_DAILY_LIMIT"] = "3"
os.environ["MAIL_RATE_LIMIT"] = "0.1"
os.environ["MAIL_MAX_IMPORT"] = "10"

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402

ok = 0


def check(name: str, condition: bool) -> None:
    global ok
    if not condition:
        raise AssertionError(name)
    ok += 1
    print(f"ok - {name}")


def main() -> None:
    # Контекстный менеджер держит event loop живым для фоновых задач.
    with TestClient(app) as client:
        _run(client)


def _run(client: TestClient) -> None:
    check("health", client.get("/api/health").status_code == 200)
    check("unauthorized", client.get("/api/mail/channels").status_code == 401)

    client.post("/register", data={"email": "mail@test.ru", "password": "secret123"})

    r = client.post("/api/mail/channels", json={"provider": "mock", "name": "Демо"})
    check("channel created", r.status_code == 200 and r.json()["ok"])
    channel_id = r.json()["id"]

    r = client.post(
        "/api/mail/channels",
        json={
            "provider": "smtp",
            "name": "Gmail",
            "username": "test@gmail.com",
            "password": "TOP_SECRET_PASSWORD",
            "from_addr": "test@gmail.com",
        },
    )
    check("smtp channel created", r.status_code == 200)
    r = client.get("/api/mail/channels")
    check("password hidden", "TOP_SECRET_PASSWORD" not in r.text)

    r = client.post(
        "/api/mail/contacts",
        json={
            "items": [
                "a@mail.ru, Анна",
                "b@mail.ru, Борис",
                "bad-email",
                "a@mail.ru, Дубль",
                "c@mail.ru, Виктор",
            ]
        },
    )
    check("import", r.json()["added"] == 3 and r.json()["skipped"] == 2)

    r = client.get("/api/mail/contacts")
    check("contacts listed", len(r.json()) == 3)

    r = client.post(
        "/api/mail/campaigns",
        json={
            "channel_id": channel_id,
            "subject": "Тест",
            "body": "Здравствуйте, {{name}}! Пишите нам.",
        },
    )
    check("campaign draft", r.status_code == 200 and r.json()["total"] == 3)
    campaign_id = r.json()["id"]

    r = client.post(f"/api/mail/campaigns/{campaign_id}/run", json={"confirm": False})
    check("confirm required", r.status_code == 400)
    check("nothing sent", client.get("/api/mail/limits").json()["sent_today"] == 0)

    r = client.post(f"/api/mail/campaigns/{campaign_id}/run", json={"confirm": True})
    check("campaign queued", r.status_code == 200 and r.json()["status"] == "queued")

    for _ in range(80):
        status = client.get(f"/api/mail/campaigns/{campaign_id}").json()
        if status["status"] == "completed":
            break
        time.sleep(0.1)
    check("campaign completed", status["status"] == "completed")
    check("sent counted", status["sent"] == 3 and status["failed"] == 0)

    limits = client.get("/api/mail/limits").json()
    check("daily limit counted", limits["sent_today"] == 3 and limits["remaining"] == 0)

    r = client.post(
        "/api/mail/campaigns",
        json={"channel_id": channel_id, "subject": "Вторая", "body": "Ещё письмо"},
    )
    second = r.json()["id"]
    client.post(f"/api/mail/campaigns/{second}/run", json={"confirm": True})
    time.sleep(0.4)
    check("limit blocks overtime", client.get(f"/api/mail/campaigns/{second}").json()["status"] == "failed")

    with db.connect() as conn:
        token = conn.execute("SELECT token FROM mail_contacts WHERE email = ?", ("a@mail.ru",)).fetchone()["token"]
    check("unsubscribe", client.get(f"/mail/unsubscribe?token={token}").status_code == 200)
    stats = db.count_mail_contacts(1)
    check("contact unsubscribed", stats.get("unsubscribed") == 1)

    r = client.get("/mail")
    check("mail page", r.status_code == 200 and "Email-рассылка" in r.text)

    print(f"\nAll {ok} checks passed")


if __name__ == "__main__":
    main()
