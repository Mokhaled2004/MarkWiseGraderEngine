import logging
import urllib.parse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from src.config import settings
from src.db.models import Base

logger = logging.getLogger("uvicorn.error")

POSTGRES_MIGRATIONS = [
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS role VARCHAR(20) DEFAULT 'student' NOT NULL;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS teacher_code VARCHAR(20);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS class_name VARCHAR(100);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS phone_number VARCHAR(50);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS candidate_number VARCHAR(50);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS school_id VARCHAR(100);",
    "ALTER TABLE users ALTER COLUMN email DROP NOT NULL;",
    "CREATE INDEX IF NOT EXISTS ix_users_phone_number ON users(phone_number);",
    "CREATE TABLE IF NOT EXISTS schools (id VARCHAR(100) PRIMARY KEY, name VARCHAR(200) UNIQUE NOT NULL, city VARCHAR(100), country VARCHAR(100), is_active BOOLEAN DEFAULT TRUE NOT NULL, created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL);",
    "CREATE TABLE IF NOT EXISTS parent_student_links (id VARCHAR(100) PRIMARY KEY, parent_id VARCHAR(100) NOT NULL, student_id VARCHAR(100) NOT NULL, relationship VARCHAR(50) DEFAULT 'parent' NOT NULL, status VARCHAR(30) DEFAULT 'active' NOT NULL, linked_at TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS credits INTEGER DEFAULT 10 NOT NULL;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_credit_reset TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL;",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar_url VARCHAR(500);",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS hashed_password VARCHAR(255);",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_teacher_code ON users(teacher_code);",
    "ALTER TABLE student_submissions ADD COLUMN IF NOT EXISTS user_id VARCHAR(36);",
    "ALTER TABLE student_submissions ADD COLUMN IF NOT EXISTS teacher_feedback TEXT;",
    "ALTER TABLE student_submissions ADD COLUMN IF NOT EXISTS teacher_score_override INTEGER;",
    "CREATE TABLE IF NOT EXISTS teacher_cohorts (id VARCHAR(36) PRIMARY KEY, teacher_id VARCHAR(36) REFERENCES users(id) ON DELETE CASCADE NOT NULL, name VARCHAR(100) NOT NULL, session_term VARCHAR(50) NOT NULL, subject_code VARCHAR(20) DEFAULT 'WST01' NOT NULL, class_code VARCHAR(30) UNIQUE NOT NULL, is_active BOOLEAN DEFAULT TRUE NOT NULL, created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL);",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_teacher_cohorts_code ON teacher_cohorts(class_code);",
    "CREATE INDEX IF NOT EXISTS ix_teacher_cohorts_teacher ON teacher_cohorts(teacher_id);",
    "ALTER TABLE teacher_student_links ADD COLUMN IF NOT EXISTS cohort_id VARCHAR(36);",
    "ALTER TABLE question_parts ALTER COLUMN command_word TYPE VARCHAR(255);",
    "ALTER TABLE question_parts ALTER COLUMN answer_type TYPE VARCHAR(100);",
    "ALTER TABLE question_parts ALTER COLUMN topic_tag TYPE VARCHAR(255);",
    "ALTER TABLE question_parts ALTER COLUMN full_identifier TYPE VARCHAR(100);",
    "ALTER TABLE question_parts ALTER COLUMN label TYPE VARCHAR(50);",
    "ALTER TABLE mark_scheme_items ALTER COLUMN tolerance_rule TYPE VARCHAR(100);",
    "ALTER TABLE student_submissions DROP CONSTRAINT IF EXISTS student_submissions_paper_id_fkey;",
    "ALTER TABLE student_submissions ADD CONSTRAINT student_submissions_paper_id_fkey FOREIGN KEY (paper_id) REFERENCES exam_papers(id) ON DELETE CASCADE;",
    "ALTER TABLE teacher_cohorts ALTER COLUMN subject_code TYPE VARCHAR(100);",
    "INSERT INTO users (id, email, full_name, role, auth_provider, credits, last_credit_reset, created_at, updated_at) VALUES ('usr_teacher_default', 'teacher@markwise.ai', 'MarkWise Teacher', 'teacher', 'email', 250, NOW(), NOW(), NOW()) ON CONFLICT (id) DO NOTHING;",
    "CREATE TABLE IF NOT EXISTS grading_jobs (id VARCHAR(64) PRIMARY KEY, status VARCHAR(20) NOT NULL DEFAULT 'queued', payload_json JSONB NOT NULL, file_bytes BYTEA, result_json JSONB, error_text TEXT, attempts INTEGER NOT NULL DEFAULT 0, created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL, started_at TIMESTAMP WITHOUT TIME ZONE, finished_at TIMESTAMP WITHOUT TIME ZONE);",
    "CREATE INDEX IF NOT EXISTS ix_grading_jobs_status_created ON grading_jobs(status, created_at);",
    "CREATE INDEX IF NOT EXISTS ix_student_submissions_user_created ON student_submissions(user_id, created_at DESC);",
    "CREATE INDEX IF NOT EXISTS ix_student_submissions_paper_id ON student_submissions(paper_id);",
    "CREATE INDEX IF NOT EXISTS ix_mistake_resolutions_user_id ON mistake_resolutions(user_id);",
    "CREATE TABLE IF NOT EXISTS ai_usage_logs (id SERIAL PRIMARY KEY, model VARCHAR(80) NOT NULL, call_type VARCHAR(50) NOT NULL DEFAULT 'vision', prompt_tokens INTEGER NOT NULL DEFAULT 0, completion_tokens INTEGER NOT NULL DEFAULT 0, thoughts_tokens INTEGER NOT NULL DEFAULT 0, total_tokens INTEGER NOT NULL DEFAULT 0, cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0, is_batch BOOLEAN NOT NULL DEFAULT FALSE, created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP NOT NULL);",
    "CREATE INDEX IF NOT EXISTS ix_ai_usage_logs_created ON ai_usage_logs(created_at DESC);",
]

async def apply_migrations(conn):
    """Ensures newly added columns exist in older tables without breaking existing records."""
    for stmt in POSTGRES_MIGRATIONS:
        try:
            await conn.execute(text(stmt))
        except Exception as e:
            logger.warning(f"[DB Migration Notice] {e}")

def build_engine(db_url: str):
    connect_args = {}
    if db_url.startswith("postgresql://") or db_url.startswith("postgres://"):
        parsed = urllib.parse.urlparse(db_url)
        query_params = urllib.parse.parse_qs(parsed.query)
        
        # asyncpg expects ssl directly in connect_args, not in query string
        query_params.pop("sslmode", None)
        query_params.pop("channel_binding", None)
        
        clean_query = urllib.parse.urlencode({k: v[0] for k, v in query_params.items()})
        db_url = urllib.parse.urlunparse((
            "postgresql+asyncpg",
            parsed.netloc,
            parsed.path,
            parsed.params,
            clean_query,
            parsed.fragment
        ))
        connect_args["ssl"] = "require"
    
    return create_async_engine(
        db_url,
        echo=False,
        connect_args=connect_args,
        pool_size=15,
        max_overflow=30,
        pool_pre_ping=True,
        pool_recycle=300,
    )

engine = build_engine(settings.DATABASE_URL)
async_session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

async def init_db() -> None:
    """Initialize Neon PostgreSQL tables and apply migrations."""
    global engine, async_session_factory
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await apply_migrations(conn)
        logger.info("[DB] Successfully connected to Neon PostgreSQL and verified schema.")
    except Exception as exc:
        logger.error(f"[DB Error] Failed to initialize Neon PostgreSQL: {exc}")
        raise exc

async def get_db():
    """FastAPI dependency for obtaining async database session."""
    global engine, async_session_factory
    session = async_session_factory()
    try:
        yield session
    finally:
        try:
            await session.close()
        except Exception:
            pass
