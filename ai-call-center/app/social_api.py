from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from . import db
from .config import settings
from .social_providers import PROVIDERS, publish, public_config
from .portal import templates

router = APIRouter()
COOKIE = "cc_session"


class ChannelRequest(BaseModel):
    provider: str = "mock"
    name: str = ""
    token: str = ""
    chat_id: str = ""
    owner_id: str = ""


class PostRequest(BaseModel):
    channel_id: int
    text: str = ""
    media_url: str = ""
    scheduled_at: float | None = None


class BatchRequest(BaseModel):
    channel_id: int
    items: list[str] = []
    scheduled_at: float | None = None


class ConfirmRequest(BaseModel):
    confirm: bool = False
    ids: list[int] = []


def _user(request: Request):
    return db.get_session_user(request.cookies.get(COOKIE))


def _unauthorized() -> JSONResponse:
    return JSONResponse({"detail": "Нужно войти в аккаунт"}, status_code=401)


def _limits(user_id: int) -> dict[str, int]:
    sent = db.posts_sent_today(user_id)
    return {
        "daily_limit": settings.social_daily_limit,
        "sent_today": sent,
        "remaining": max(0, settings.social_daily_limit - sent),
        "max_batch": settings.social_max_batch,
    }


def _has_confirm(payload: ConfirmRequest) -> bool:
    return (not settings.social_confirm_required) or payload.confirm is True


# ── Страница ────────────────────────────────────────────────────────────────
@router.get("/social", response_class=HTMLResponse, include_in_schema=False)
def social_page(request: Request):
    user = _user(request)
    if not user:
        from fastapi.responses import RedirectResponse

        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse(
        "social.html",
        {
            "request": request,
            "user": user,
            "channels": db.list_social_channels(user["id"]),
            "posts": db.list_social_posts(user["id"]),
            "limits": _limits(user["id"]),
            "providers": sorted(PROVIDERS),
        },
    )


# ── Каналы ──────────────────────────────────────────────────────────────────
@router.post("/api/social/channels")
def add_channel(request: Request, payload: ChannelRequest):
    user = _user(request)
    if not user:
        return _unauthorized()
    provider = payload.provider.strip().lower()
    if provider not in PROVIDERS:
        return JSONResponse({"detail": "Неизвестный провайдер"}, status_code=400)
    config: dict[str, Any] = {}
    if payload.token.strip():
        config["token"] = payload.token.strip()
    if payload.chat_id.strip():
        config["chat_id"] = payload.chat_id.strip()
    if payload.owner_id.strip():
        config["owner_id"] = payload.owner_id.strip()
    name = payload.name.strip() or provider
    channel_id = db.create_social_channel(user["id"], provider, name, config)
    return {"ok": True, "id": channel_id, "provider": provider, "name": name}


@router.get("/api/social/channels")
def list_channels(request: Request):
    user = _user(request)
    if not user:
        return _unauthorized()
    return [
        {
            "id": row["id"],
            "provider": row["provider"],
            "name": row["name"],
            "enabled": bool(row["enabled"]),
            "config": public_config(__import__("json").loads(row["config"] or "{}")),
        }
        for row in db.list_social_channels(user["id"])
    ]


@router.delete("/api/social/channels/{channel_id}")
def remove_channel(request: Request, channel_id: int):
    user = _user(request)
    if not user:
        return _unauthorized()
    db.delete_social_channel(channel_id, user["id"])
    return {"ok": True}


# ── Очередь ─────────────────────────────────────────────────────────────────
@router.post("/api/social/posts")
def add_post(request: Request, payload: PostRequest):
    user = _user(request)
    if not user:
        return _unauthorized()
    channel = db.get_social_channel(payload.channel_id, user["id"])
    if not channel:
        return JSONResponse({"detail": "Канал не найден"}, status_code=404)
    if not payload.text.strip() and not payload.media_url.strip():
        return JSONResponse({"detail": "Пустой пост"}, status_code=400)
    post_id = db.create_social_post(
        user["id"],
        payload.channel_id,
        payload.text,
        payload.media_url,
        payload.scheduled_at,
    )
    return {"ok": True, "id": post_id, "status": "scheduled" if payload.scheduled_at else "draft"}


@router.post("/api/social/batch")
def add_batch(request: Request, payload: BatchRequest):
    user = _user(request)
    if not user:
        return _unauthorized()
    channel = db.get_social_channel(payload.channel_id, user["id"])
    if not channel:
        return JSONResponse({"detail": "Канал не найден"}, status_code=404)
    items = [str(item).strip() for item in payload.items if str(item).strip()]
    if not items:
        return JSONResponse({"detail": "База пуста"}, status_code=400)
    if len(items) > settings.social_max_batch:
        return JSONResponse(
            {"detail": f"Лимит пакета — {settings.social_max_batch} записей"}, status_code=400
        )
    ids = [
        db.create_social_post(user["id"], payload.channel_id, item, scheduled_at=payload.scheduled_at)
        for item in items
    ]
    return {
        "ok": True,
        "created": len(ids),
        "preview": items[:10],
        "ids": ids[:10],
        "limits": _limits(user["id"]),
    }


@router.get("/api/social/posts")
def list_posts(request: Request):
    user = _user(request)
    if not user:
        return _unauthorized()
    return [
        {
            "id": row["id"],
            "channel_id": row["channel_id"],
            "text": row["text"],
            "status": row["status"],
            "error": row["error"],
            "created_at": row["created_at"],
            "published_at": row["published_at"],
        }
        for row in db.list_social_posts(user["id"])
    ]


@router.get("/api/social/limits")
def get_limits(request: Request):
    user = _user(request)
    if not user:
        return _unauthorized()
    return {"ok": True, **_limits(user["id"]), "confirm_required": settings.social_confirm_required}


async def _send_one(post_id: int, user_id: int | None = None) -> dict[str, Any]:
    post = db.get_social_post(post_id, user_id)
    if not post:
        return {"id": post_id, "ok": False, "error": "Пост не найден"}
    if post["status"] == "published":
        return {"id": post_id, "ok": True, "external_id": post["external_id"], "already": True}
    channel = db.get_social_channel(post["channel_id"], user_id)
    if not channel or not channel["enabled"]:
        db.set_social_post_status(post_id, "failed", error="Канал выключен или удалён")
        return {"id": post_id, "ok": False, "error": "Канал недоступен"}
    import json

    config = json.loads(channel["config"] or "{}")
    result = await publish(
        channel["provider"], config, post["text"], post["media_url"]
    )
    if result.ok:
        db.mark_social_post_published(post_id, result.external_id)
    else:
        db.set_social_post_status(post_id, "failed", error=result.error)
    return {"id": post_id, "ok": result.ok, "external_id": result.external_id, "error": result.error}


@router.post("/api/social/publish")
async def publish_posts(request: Request, payload: ConfirmRequest):
    user = _user(request)
    if not user:
        return _unauthorized()
    if not _has_confirm(payload):
        return JSONResponse(
            {"detail": "Нужно подтверждение: confirm=true"}, status_code=400
        )
    ids = payload.ids[: settings.social_max_batch]
    if not ids:
        return JSONResponse({"detail": "Нет постов для публикации"}, status_code=400)
    limits = _limits(user["id"])
    results: list[dict[str, Any]] = []
    pending: list[int] = []
    skipped = 0
    for post_id in ids:
        post = db.get_social_post(post_id, user["id"])
        if post is None:
            results.append({"id": post_id, "ok": False, "error": "Пост не найден"})
        elif post["status"] == "published":
            results.append({"id": post_id, "ok": True, "already": True})
            skipped += 1
        else:
            pending.append(post_id)
    allowed = min(limits["remaining"], len(pending))
    if not pending:
        return {"ok": True, "sent": 0, "skipped": skipped, "results": results, "limits": limits}
    if allowed <= 0:
        return JSONResponse({"detail": "Дневной лимит исчерпан"}, status_code=429)
    sent = 0
    for post_id in pending[:allowed]:
        result = await _send_one(post_id, user["id"])
        results.append(result)
        sent += 1
        await asyncio.sleep(0.35)
    return {
        "ok": True,
        "sent": sent,
        "skipped": skipped,
        "results": results,
        "limits": _limits(user["id"]),
    }


# ── Фоновый воркер отложенных постов ────────────────────────────────────────
_worker_task: asyncio.Task | None = None


async def worker_loop() -> None:
    while True:
        try:
            for post in db.due_social_posts(limit=10):
                if db.posts_sent_today(post["user_id"]) >= settings.social_daily_limit:
                    continue
                await _send_one(post["id"])
                await asyncio.sleep(0.35)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[social] worker: {str(exc)[:200]}")
        await asyncio.sleep(max(5, settings.social_interval))


def start_worker() -> None:
    global _worker_task
    if settings.social_worker and _worker_task is None:
        _worker_task = asyncio.create_task(worker_loop())


def stop_worker() -> None:
    global _worker_task
    if _worker_task is not None:
        _worker_task.cancel()
        _worker_task = None
