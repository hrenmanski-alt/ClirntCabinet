from __future__ import annotations

import smtplib
from dataclasses import dataclass
from email.message import EmailMessage

from .config import settings


@dataclass(frozen=True)
class MailResult:
    ok: bool
    error: str = ""


def _clean(text: str, secret: str = "") -> str:
    if secret and secret in text:
        text = text.replace(secret, "***")
    return text[:400]


def _send_smtp(config: dict, to: str, subject: str, body: str) -> MailResult:
    host = str(config.get("host", "smtp.gmail.com")).strip()
    port = int(config.get("port", 587))
    username = str(config.get("username", "")).strip()
    password = str(config.get("password", "")).strip()
    from_addr = str(config.get("from_addr", username)).strip()
    if not username or not password or not from_addr:
        return MailResult(ok=False, error="Не заполнены SMTP-логин, пароль или отправитель")

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)

    try:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(username, password)
            server.send_message(msg)
        return MailResult(ok=True)
    except Exception as exc:
        return MailResult(ok=False, error=_clean(str(exc), password))


async def send_mail(provider: str, config: dict, to: str, subject: str, body: str) -> MailResult:
    if provider == "mock":
        return MailResult(ok=True)
    if provider != "smtp":
        return MailResult(ok=False, error=f"Неизвестный провайдер: {provider}")
    import asyncio

    return await asyncio.to_thread(_send_smtp, config, to, subject, body)


def public_config(config: dict) -> dict:
    safe = dict(config)
    for key in ("password", "token", "secret"):
        if safe.get(key):
            safe[key] = "***"
    return safe


def gmail_defaults() -> dict:
    return {"host": "smtp.gmail.com", "port": 587}
