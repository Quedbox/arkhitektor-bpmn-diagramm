FROM python:3.11-slim
WORKDIR /app/backend
COPY backend/requirements.txt .
COPY backend/requirements-models.txt .
RUN pip install --no-cache-dir -r requirements.txt -r requirements-models.txt
COPY backend/app ./app
COPY backend/scripts/bootstrap_admin.py backend/scripts/evaluate.py ./scripts/
COPY backend/evaluation.py backend/offline.py backend/reporting.py ./
COPY evaluation/cases.json /app/evaluation/cases.json
COPY evaluation/replays /app/evaluation/replays
COPY examples/inputs /app/examples/inputs
RUN mkdir -p /data /secrets && useradd -u 10001 -m bpmn && chown -R bpmn /data /secrets /app
USER bpmn
ENV DATABASE_URL=sqlite:////data/portfolio.sqlite3 DATA_ENCRYPTION_KEY_FILE=/secrets/data.key LOG_DIR=/data/logs
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
