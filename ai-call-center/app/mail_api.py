from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from . import db
from .config import settings
from .mail_providers import gmail_defaults, send_mail
from .portal import templates

router = APIRouter()
COOKIE = "cc_session"


class ChannelRequest(BaseModel):
    provider: str = "smtp"
    name: str = ""
    host: str = "smtp.gmail.com"
    port: int = 587
    username: str = ""
    password: str = ""
    from_addr: str = ""


class ContactRequest(BaseModel):
    items: list[str] = []


class CampaignRequest(BaseModel):
    channel_id: int
    subject: str = ""
    body: str = ""
    contact_ids: list[int] = []


class ConfirmRequest(BaseModel):
    confirm: bool = False


def _user(request: Request):
    return db.get_session_user(request.cookies.get(COOKIE))


def _unauthorized() -> JSONResponse:
    return JSONResponse({"detail": "Нужно войти в аккаунт"}, status_code=401)


def _limits(user_id: int) -> dict[str, int]:
    sent = db.mails_sent_today(user_id)
    return {
        "daily_limit": settings.mail_daily_limit,
        "sent_today": sent,
        "remaining": max(0, settings.mail_daily_limit - sent),
        "max_import": settings.mail_max_import,
    }


def _base_url(request: Request | None = None) -> str:
    if settings.public_base_url:
        return settings.public_base_url.rstrip("/")
    if request is not None:
        return str(request.base_url).rstrip("/")
    return ""


# ── Страница ────────────────────────────────────────────────────────────────
@router.get("/mail", response_class=HTMLResponse, include_in_schema=False)
def mail_page(request: Request):
    user = _user(request)
    if not user:
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse(
        "mail.html",
        {
            "request": request,
            "user": user,
            "channels": db.list_mail_channels(user["id"]),
            "contacts": db.list_mail_contacts(user["id"], status="active", limit=10),
            "contact_stats": db.count_mail_contacts(user["id"]),
            "campaigns": db.list_mail_campaigns(user["id"]),
            "limits": _limits(user["id"]),
        },
    )


# ── Каналы ──────────────────────────────────────────────────────────────────
@router.post("/api/mail/channels")
def add_channel(request: Request, payload: ChannelRequest):
    user = _user(request)
    if not user:
        return _unauthorized()
    provider = payload.provider.strip().lower()
    if provider not in ("smtp", "mock"):
        return JSONResponse({"detail": "Неизвестный провайдер"}, status_code=400)
    if provider == "smtp":
        if not payload.username.strip() or not payload.password:
            return JSONResponse(
                {"detail": "Нужны SMTP-логин и пароль приложения Gmail"}, status_code=400
            )
        if not payload.from_addr.strip():
            return JSONResponse({"detail": "Укажи адрес отправителя"}, status_code=400)
        data = gmail_defaults()
        host, port = payload.host.strip() or data["host"], int(payload.port or data["port"])
    else:
        host, port = "mock", 0
    channel_id = db.create_mail_channel(
        user["id"],
        payload.name or provider,
        provider,
        host,
        port,
        payload.username,
        payload.password,
        payload.from_addr,
    )
    return {"ok": True, "id": channel_id, "provider": provider}


@router.get("/api/mail/channels")
def list_channels(request: Request):
    user = _user(request)
    if not user:
        return _unauthorized()
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "provider": row["provider"],
            "host": row["host"],
            "port": row["port"],
            "username": row["username"],
            "from_addr": row["from_addr"],
        }
        for row in db.list_mail_channels(user["id"])
    ]


@router.delete("/api/mail/channels/{channel_id}")
def remove_channel(request: Request, channel_id: int):
    user = _user(request)
    if not user:
        return _unauthorized()
    db.delete_mail_channel(channel_id, user["id"])
    return {"ok": True}


# ── База контактов ──────────────────────────────────────────────────────────
@router.post("/api/mail/contacts")
def import_contacts(request: Request, payload: ContactRequest):
    user = _user(request)
    if not user:
        return _unauthorized()
    items: list[tuple[str, str]] = []
    for raw in payload.items:
        line = str(raw).strip()
        if not line:
            continue
        if "," in line:
            email, name = line.split(",", 1)
        elif ";" in line:
            email, name = line.split(";", 1)
        else:
            email, name = line, ""
        items.append((email.strip().lower(), name.strip()))
    if not items:
        return JSONResponse({"detail": "База пуста"}, status_code=400)
    if len(items) > settings.mail_max_import:
        return JSONResponse(
            {"detail": f"Лимит импорта — {settings.mail_max_import}"}, status_code=400
        )
    added, skipped = db.import_mail_contacts(user["id"], items)
    return {
        "ok": True,
        "added": added,
        "skipped": skipped,
        "preview": [email for email, _ in items[:10]],
    }


@router.get("/api/mail/contacts")
def list_contacts(request: Request, status: str = "", limit: int = 100):
    user = _user(request)
    if not user:
        return _unauthorized()
    return [
        {"id": r["id"], "email": r["email"], "name": r["name"], "status": r["status"]}
        for r in db.list_mail_contacts(user["id"], status=status, limit=min(limit, 1000))
    ]


@router.get("/api/mail/limits")
def get_limits(request: Request):
    user = _user(request)
    if not user:
        return _unauthorized()
    return {
        "ok": True,
        **_limits(user["id"]),
        "confirm_required": settings.mail_confirm_required,
    }


# ── Кампании ────────────────────────────────────────────────────────────────
@router.post("/api/mail/campaigns")
def create_campaign(request: Request, payload: CampaignRequest):
    user = _user(request)
    if not user:
        return _unauthorized()
    channel = db.get_mail_channel(payload.channel_id, user["id"])
    if not channel:
        return JSONResponse({"detail": "Канал не найден"}, status_code=404)
    if not payload.subject.strip() or not payload.body.strip():
        return JSONResponse({"detail": "Нужны тема и текст письма"}, status_code=400)

    if payload.contact_ids:
        ids = payload.contact_ids[: settings.mail_max_import]
    else:
        ids = [r["id"] for r in db.list_mail_contacts(user["id"], status="active", limit=settings.mail_max_import)]
    if not ids:
        return JSONResponse({"detail": "Нет активных контактов"}, status_code=400)

    body = payload.body
    if "{{unsubscribe}}" not in body:
        body = body.rstrip() + "\n\nОтписаться: {{unsubscribe}}"
    campaign_id = db.create_mail_campaign(
        user["id"], payload.channel_id, payload.subject, body, _base_url(request), ids
    )
    return {
        "ok": True,
        "id": campaign_id,
        "total": len(ids),
        "preview": [r["email"] for r in db.list_mail_contacts(user["id"], limit=10)],
        "limits": _limits(user["id"]),
    }


@router.get("/api/mail/campaigns")
def list_campaigns(request: Request):
    user = _user(request)
    if not user:
        return _unauthorized()
    return [
        {
            "id": r["id"],
            "subject": r["subject"],
            "status": r["status"],
            "total": r["total"],
            "sent": r["sent"],
            "failed": r["failed"],
            "error": r["error"],
            "created_at": r["created_at"],
        }
        for r in db.list_mail_campaigns(user["id"])
    ]


@router.get("/api/mail/campaigns/{campaign_id}")
def get_campaign(request: Request, campaign_id: int):
    user = _user(request)
    if not user:
        return _unauthorized()
    row = db.get_mail_campaign(campaign_id, user["id"])
    if not row:
        return JSONResponse({"detail": "Кампания не найдена"}, status_code=404)
    return {
        "id": row["id"],
        "status": row["status"],
        "total": row["total"],
        "sent": row["sent"],
        "failed": row["failed"],
        "remaining": db.queue_remaining(campaign_id),
        "error": row["error"],
    }


_tasks: dict[int, asyncio.Task] = {}


async def _process_campaign(campaign_id: int) -> None:
    campaign = db.get_mail_campaign(campaign_id)
    if not campaign:
        return
    user_id = campaign["user_id"]
    channel = db.get_mail_channel(campaign["channel_id"], user_id)
    if not channel:
        db.set_mail_campaign_status(campaign_id, "failed", "Канал удалён")
        return
    cfg = {
        "host": channel["host"],
        "port": channel["port"],
        "username": channel["username"],
        "password": channel["password"],
        "from_addr": channel["from_addr"],
    }
    remaining = settings.mail_daily_limit - db.mails_sent_today(user_id)
    if remaining <= 0:
        db.set_mail_campaign_status(campaign_id, "failed", "Дневной лимит исчерпан")
        return
    db.set_mail_campaign_status(campaign_id, "running")
    try:
        while remaining > 0:
            rows = db.pending_mail_queue(campaign_id, min(remaining, 50))
            if not rows:
                break
            for row in rows:
                body = row["body"].replace("{{name}}", row["name"] or "друг")
                body = body.replace(
                    "{{unsubscribe}}",
                    f"{campaign['base_url']}/mail/unsubscribe?token={row['token']}",
                )
                result = await send_mail(channel["provider"], cfg, row["email"], row["subject"], body)
                if result.ok:
                    db.set_mail_queue_status(row["id"], "sent")
                    db.bump_mail_campaign(campaign_id, True)
                    remaining -= 1
                else:
                    db.set_mail_queue_status(row["id"], "failed", result.error)
                    db.bump_mail_campaign(campaign_id, False)
                await asyncio.sleep(max(0.1, settings.mail_rate_limit))
        status = "completed" if db.queue_remaining(campaign_id) == 0 else "failed"
        db.set_mail_campaign_status(
            campaign_id, status, "" if status == "completed" else "Дневной лимит достигнут"
        )
    except asyncio.CancelledError:
        db.set_mail_campaign_status(campaign_id, "cancelled")
        raise
    except Exception as exc:
        db.set_mail_campaign_status(campaign_id, "failed", str(exc)[:400])
    finally:
        _tasks.pop(campaign_id, None)


@router.post("/api/mail/campaigns/{campaign_id}/run")
async def run_campaign(request: Request, campaign_id: int, payload: ConfirmRequest):
    user = _user(request)
    if not user:
        return _unauthorized()
    if settings.mail_confirm_required and not payload.confirm:
        return JSONResponse({"detail": "Нужно подтверждение: confirm=true"}, status_code=400)
    campaign = db.get_mail_campaign(campaign_id, user["id"])
    if not campaign:
        return JSONResponse({"detail": "Кампания не найдена"}, status_code=404)
    if campaign["status"] in ("queued", "running") or campaign_id in _tasks:
        return JSONResponse({"detail": "Кампания уже запущена"}, status_code=409)
    db.set_mail_campaign_status(campaign_id, "queued")
    _tasks[campaign_id] = asyncio.create_task(_process_campaign(campaign_id))
    return {"ok": True, "id": campaign_id, "status": "queued", "total": campaign["total"]}


def start_pending() -> None:
    for row in db.queued_mail_campaigns():
        if row["id"] not in _tasks:
            _tasks[row["id"]] = asyncio.create_task(_process_campaign(row["id"]))


def stop_all() -> None:
    for task in list(_tasks.values()):
        task.cancel()
    _tasks.clear()


# ── Публичная отписка ───────────────────────────────────────────────────────
@router.get("/mail/unsubscribe", response_class=HTMLResponse, include_in_schema=False)
def unsubscribe(token: str = ""):
    ok = db.unsubscribe_contact(token)
    return HTMLResponse(
        "<!doctype html><html lang='ru'><meta charset='utf-8'><body>"
        + ("<h2>Вы отписаны от рассылки.</h2>" if ok else "<h2>Ссылка не найдена или уже использована.</h2>")
        + "</body></html>"
    )
