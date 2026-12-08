# Автопостинг

Модуль массовой публикации текстов в соцсети. Принцип: **ничего не уходит без подтверждения и лимита**.

## Что умеет

- Каналы: `mock` (демо), `telegram`, `vk`.
- Загрузка базы: список текстов по одному на строку, до `SOCIAL_MAX_BATCH` за раз.
- Предпросмотр первых 10 записей **до** отправки.
- Отправка только при `confirm=true` и при наличии остатка дневного лимита.
- Журнал статусов: `draft`, `scheduled`, `published`, `failed` + текст ошибки.
- Отложенные посты: `scheduled_at` (Unix-время), фоновый воркер раз в `SOCIAL_INTERVAL` секунд.
- Токены каналов не отдаются в API/UI (показывается `***`).

## Переменные `.env`

```
SOCIAL_DAILY_LIMIT=50
SOCIAL_MAX_BATCH=100
SOCIAL_CONFIRM_REQUIRED=1
SOCIAL_WORKER=1
SOCIAL_INTERVAL=30
```

## Эндпоинты

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/social` | Страница кабинета |
| POST | `/api/social/channels` | Добавить канал |
| GET | `/api/social/channels` | Список каналов без секретов |
| DELETE | `/api/social/channels/{id}` | Удалить канал |
| POST | `/api/social/posts` | Один пост/черновик |
| POST | `/api/social/batch` | Пакет из базы (только создаёт черновики) |
| GET | `/api/social/posts` | Журнал |
| GET | `/api/social/limits` | Лимиты |
| POST | `/api/social/publish` | Отправка с `confirm=true` и `ids` |

## Провайдеры

- **Telegram**: `token` + `chat_id`. `sendMessage`, при `media_url` — `sendPhoto`.
- **VK**: `token` + `owner_id`. `wall.post`, `v=5.131`.
- **Mock**: всё сохраняется в журнал, наружу ничего не уходит.

## Безопасность

- Лимит считается по `published_at` за последние 24 часа.
- Ошибки провайдеров очищаются от токенов перед записью в БД.
- `SOCIAL_CONFIRM_REQUIRED=1` запрещает отправку без `confirm=true`.
- Реальные токены хранятся в `social_channels.config` в SQLite, доступ по API закрыт сессией пользователя.

## Проверка

```bash
cd ai-call-center
python tools/test_social.py
```
