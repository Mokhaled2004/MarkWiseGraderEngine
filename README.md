# MarkWiseGraderEngine

FastAPI + Uvicorn AI grading engine for MarkWise (IGCSE & IAL handwritten script OCR, rubric auditing, and report generation).

## Local Development

```bash
pip install -r requirements.txt
uvicorn src.api.main:app --host 0.0.0.0 --port 8000 --reload
```

## Cloud Deployment (Railway / Render / Fly.io)

- **Start command:** `uvicorn src.api.main:app --host 0.0.0.0 --port $PORT`
- **Health check:** `GET /healthz`
- Set `DATABASE_URL`, `GEMINI_API_KEY`, and `STORAGE_PROVIDER` / `B2_*` in your host's environment variables. Leave `DATA_DIR` and `RUNTIME_DATA_DIR` unset on Linux containers so they resolve relative to `/app`.
