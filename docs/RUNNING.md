# Запуск и проверки

## Native fixture

Установка и три команды запуска приведены в [README](../README.md). Все поддерживаемые команды читают корневой `.env`; `backend/.env` не используется. Для демонстрации оставить `MODEL_PROVIDER=fixture`. Это фиксированный пример, а не локальная LLM.

Native-состояние: `backend/.state/portfolio.sqlite3`; ключ: `backend/.secrets/portfolio.key`. Администратор создаётся интерактивно:

```bash
backend/.venv/bin/python backend/scripts/bootstrap_admin.py --username admin
```

Порты по умолчанию: layout 3001, API 8000, Vite 5173. Если порт занят, задать согласованные URL сервисов и `API_PROXY_TARGET`. Runtime не скачивает NLP-модели или XSD. Первичная установка requirements-models.txt устанавливает небольшие spaCy RU/EN-пакеты версии 3.8.0, без весов LLM.

## Проверки

```bash
backend/.venv/bin/ruff check backend
backend/.venv/bin/ruff format --check backend
backend/.venv/bin/mypy
backend/.venv/bin/python -m pytest -q
backend/.venv/bin/python backend/scripts/evaluate.py --artifacts
npm run build --prefix frontend
npm run test:import --prefix frontend
npm test --prefix layout
backend/.venv/bin/python backend/scripts/run_semantic_regressions.py --browser
backend/.venv/bin/python backend/scripts/run_browser_checks.py
backend/.venv/bin/python backend/scripts/check_docs.py
backend/.venv/bin/python backend/scripts/audit_publication.py
```

Python-тесты и replay блокируют реальные DNS/socket connections, включая localhost. HTTPX MockTransport и внутрипроцессный TestClient работают. Browser runner выбирает свободные порты, новую временную SQLite-базу, синтетические аккаунты и fixture/local_only, затем завершает свои сервисы. Для PNG нужен Chromium Playwright.

Prepared suite начинает с Requirements/ProcessPlan; браузерные сценарии используют fixture API или контролируемые ответы. Эти проверки не измеряют качество LLM. Пройденный набор: 358 backend-тестов, 13 подготовленных планов, 8 layout/render и 6 браузерных сценариев. Остаются предупреждения AnyIO/Starlette и Vite о размере bundle.

Ruff/mypy настроены в pyproject.toml. Mypy проверяет восемь явно перечисленных модулей, не весь backend. Runtime/dev/NLP dependencies разделены в requirements*.txt; Node использует npm ci и lock-файлы. Полного транзитивного Python lock нет; версии среды сохраняются в evaluation JSON.

[GitHub Actions](../.github/workflows/offline.yml) повторяет offline-проверки без inference-токенов. Сеть нужна для установки зависимостей и Chromium, а не для получения ответов модели.

## Docker Compose

Базовая конфигурация запускает web, API со встроенным worker/SQLite и layout:

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec api python scripts/bootstrap_admin.py --username admin
```

Адрес: <http://localhost:8080>. Volumes проекта bpmn-portfolio отделены от прежних запусков; `docker compose down` сохраняет данные. Актуальные образы ещё не проверены запуском. Статически проходят base, server и local-only конфигурации.

`compose.server.yaml` добавляет PostgreSQL и отдельный worker; требует собственного POSTGRES_PASSWORD. `compose.local-only.yaml` добавляет Ollama и внутреннюю сеть; server/local-only вместе не поддерживаются. Для проверки синтаксиса без запуска:

```bash
docker compose config --quiet
POSTGRES_PASSWORD=synthetic-compose-check docker compose -f compose.yaml -f compose.server.yaml config --quiet
OLLAMA_MODEL=synthetic-offline-check docker compose -f compose.yaml -f compose.local-only.yaml config --quiet
```

Синтетические значения нужны только для config, это не рабочие credentials.

## Реальные провайдеры

Эта настройка нужна только для отдельной живой генерации; offline-команды выше её не используют.

**HF:** задать в собственном игнорируемом `.env` MODEL_PROVIDER=hf и HF_TOKEN. Каталог позволяет серверные маршруты GPT-OSS-120B и Qwen3.6-35B-A3B. Выбор сохраняется с job, включая retry. Доступность и оплата зависят от провайдера.

**Ollama:** задать MODEL_PROVIDER=ollama, точный OLLAMA_MODEL и PRIVACY_MODE=local_only. `deploy/provision-ollama.sh` предварительно скачивает выбранные веса; это отдельное действие пользователя. Local-only блокирует HF и ограничивает допустимые хосты Ollama. End-to-end локальная генерация не подтверждена, адаптер проверен MockTransport.

Первая HF-попытка использует HF_MAX_TOKENS, контрактный retry — HF_RETRY_MAX_TOKENS. Форматный fallback входит в общий лимит 10 calls. Для live evaluation дополнительно обязательны явные `--mode live --confirm-live-calls --max-calls N`.

Ключи, `.env`, пользовательскую БД и старые volumes не нужно переносить в исходники. Историческая зашифрованная БД требует своего ключа; формат старого контракта автоматически не мигрируется.
