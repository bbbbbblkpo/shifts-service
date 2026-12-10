# Сервис учёта смен

## Переменные окружения

`OWNER_LOGIN`, `OWNER_PASSWORD`, `SECRET_KEY`, `DATABASE_URL`.

## Запуск

```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT
```

На бесплатном Render файловая система не сохраняется между перезапусками. Для
рабочих данных используйте PostgreSQL и задайте его адрес через `DATABASE_URL`.
Для локального запуска по HTTP задайте `COOKIE_SECURE=false`.
