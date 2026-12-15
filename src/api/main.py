from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from src.config import settings
from src.db.connection import init_db
from src.correction.job_queue import start_worker_pool, stop_worker_pool
from src.api.routes.corrections import router as corrections_router
from src.api.routes.classified import router as classified_router

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: ensure tables exist and launch Neon Postgres grading workers
    await init_db()
    await start_worker_pool()
    try:
        yield
    finally:
        await stop_worker_pool()

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
        "http://192.168.1.61:3000",
    ],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(corrections_router, prefix="/api")
app.include_router(classified_router, prefix="/api")

@app.get("/healthz")
async def health_check():
    return {
        "status": "ok",
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION
    }
