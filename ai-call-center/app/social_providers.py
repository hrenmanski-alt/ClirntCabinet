from __future__ import annotations

import json
from dataclasses import dataclass

import httpx

from .config import settings


@dataclass(frozen=True)
class PublishResult:
    ok: bool
    external_id: str = ""
    error: str = ""


def _clean(text: str, secret: str = "") -> str:
    """Не даём токену утечь в лог/журнал через текст ошибки."""
    if secret and secret in text:
        text = text.replace(secret, "***")
    return text[:400]


async def _post(url: str, *, data: dict | None = None, json_body: dict | None = None) -> dict:
    async with httpx.AsyncClient(timeout=20.0, proxy=settings.https_proxy or None) as client:
        response = await client.post(url, data=data, json=json_body)
    try:
        return response.json()
    except Exception:
        return {"ok": False, "error": f"HTTP {response.status_code}: {response.text[:200]}"}


class MockProvider:
    """Демо-режим: ничего наружу не отправляет."""

    async def publish(self, config: dict, text: str, media_url: str = "") -> PublishResult:
        return PublishResult(ok=True, external_id=f"mock-{len(text)}", error="")


class TelegramProvider:
    async def publish(self, config: dict, text: str, media_url: str = "") -> PublishResult:
        token = str(config.get("token", "")).strip()
        chat_id = str(config.get("chat_id", "")).strip()
        if not token or not chat_id:
            return PublishResult(ok=False, error="Нужен token и chat_id")
        base = f"https://api.telegram.org/bot{token}"
        try:
            if media_url:
                body = await _post(
                    f"{base}/sendPhoto",
                    data={"chat_id": chat_id, "photo": media_url, "caption": text[:1000]},
                )
            else:
                body = await _post(
                    f"{base}/sendMessage",
                    json_body={"chat_id": chat_id, "text": text[:4000]},
                )
            if body.get("ok"):
                msg = body.get("result", {})
                return PublishResult(
                    ok=True,
                    external_id=str(msg.get("message_id", "")),
                )
            return PublishResult(ok=False, error=_clean(str(body.get("description", body)), token))
        except Exception as exc:
            return PublishResult(ok=False, error=_clean(str(exc), token))


class VkProvider:
    async def publish(self, config: dict, text: str, media_url: str = "") -> PublishResult:
        token = str(config.get("token", "")).strip()
        owner_id = str(config.get("owner_id", "")).strip()
        if not token or not owner_id:
            return PublishResult(ok=False, error="Нужен token и owner_id")
        payload = {
            "owner_id": owner_id,
            "message": text[:4000],
            "access_token": token,
            "v": "5.131",
        }
        if media_url:
            payload["attachments"] = media_url
        try:
            body = await _post("https://api.vk.com/method/wall.post", data=payload)
            if "post_id" in body.get("response", {}):
                return PublishResult(ok=True, external_id=str(body["response"]["post_id"]))
            return PublishResult(ok=False, error=_clean(str(body.get("error", body)), token))
        except Exception as exc:
            return PublishResult(ok=False, error=_clean(str(exc), token))


PROVIDERS = {
    "mock": MockProvider,
    "telegram": TelegramProvider,
    "vk": VkProvider,
}


async def publish(provider: str, config: dict, text: str, media_url: str = "") -> PublishResult:
    cls = PROVIDERS.get(provider)
    if cls is None:
        return PublishResult(ok=False, error=f"Неизвестный провайдер: {provider}")
    return await cls().publish(config, text, media_url)


def public_config(config: dict) -> dict:
    """Конфиг канала без секретов — для выдачи в UI."""
    data = json.loads(json.dumps(config, ensure_ascii=False))
    for key in ("token", "password", "secret", "api_key"):
        if key in data and data[key]:
            data[key] = "***"
    return data
