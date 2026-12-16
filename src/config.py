import os
from pathlib import Path
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    PROJECT_NAME: str = "AutoIGCSECorrector"
    VERSION: str = "1.0.0"

    # Base Directories (overridable via .env for cloud / external storage mounts)
    BASE_DIR: Path = Path(__file__).resolve().parent.parent
    DATA_DIR: Path = BASE_DIR / "data"
    RUNTIME_DIR: Path = BASE_DIR / "runtime_data"
    RAW_PDFS_DIR: Path = DATA_DIR / "raw_pdfs"
    EXTRACTED_DIR: Path = DATA_DIR / "extracted"
    PAPERS_DIR: Path = DATA_DIR / "papers"
    REPORTS_DIR: Path = RUNTIME_DIR / "reports"
    CURRICULUM_DIR: Path = DATA_DIR / "curriculum"
    PROMPTS_DIR: Path = DATA_DIR / "prompts"
    SUBMISSIONS_DIR: Path = RUNTIME_DIR / "submissions"
    WIKI_DIR: Path = BASE_DIR / "wiki"

    def model_post_init(self, __context) -> None:
        def _resolve(p: Path, base: Path) -> Path:
            return p if p.is_absolute() else (base / p).resolve()

        self.DATA_DIR = _resolve(Path(self.DATA_DIR), self.BASE_DIR)
        self.WIKI_DIR = _resolve(Path(self.WIKI_DIR), self.BASE_DIR)

        # If sub-dirs were not explicitly overridden, derive them from DATA_DIR
        default_data = (self.BASE_DIR / "data").resolve()
        if self.DATA_DIR != default_data:
            if Path(self.RAW_PDFS_DIR) == self.BASE_DIR / "data" / "raw_pdfs":
                self.RAW_PDFS_DIR = self.DATA_DIR / "raw_pdfs"
            if Path(self.EXTRACTED_DIR) == self.BASE_DIR / "data" / "extracted":
                self.EXTRACTED_DIR = self.DATA_DIR / "extracted"
            if Path(self.PAPERS_DIR) == self.BASE_DIR / "data" / "papers":
                self.PAPERS_DIR = self.DATA_DIR / "papers"
            if Path(self.REPORTS_DIR) == self.BASE_DIR / "data" / "reports":
                self.REPORTS_DIR = self.DATA_DIR / "reports"
            if Path(self.CURRICULUM_DIR) == self.BASE_DIR / "data" / "curriculum":
                self.CURRICULUM_DIR = self.DATA_DIR / "curriculum"
            if Path(self.PROMPTS_DIR) == self.BASE_DIR / "data" / "prompts":
                self.PROMPTS_DIR = self.DATA_DIR / "prompts"
            if Path(self.SUBMISSIONS_DIR) == self.BASE_DIR / "data" / "submissions":
                self.SUBMISSIONS_DIR = self.DATA_DIR / "submissions"

        self.RAW_PDFS_DIR = _resolve(Path(self.RAW_PDFS_DIR), self.DATA_DIR)
        self.EXTRACTED_DIR = _resolve(Path(self.EXTRACTED_DIR), self.DATA_DIR)
        self.PAPERS_DIR = _resolve(Path(self.PAPERS_DIR), self.DATA_DIR)
        self.REPORTS_DIR = _resolve(Path(self.REPORTS_DIR), self.DATA_DIR)
        self.CURRICULUM_DIR = _resolve(Path(self.CURRICULUM_DIR), self.DATA_DIR)
        self.PROMPTS_DIR = _resolve(Path(self.PROMPTS_DIR), self.DATA_DIR)
        self.SUBMISSIONS_DIR = _resolve(Path(self.SUBMISSIONS_DIR), self.DATA_DIR)
    
    # Neon PostgreSQL connection string (must be set via DATABASE_URL env / .env)
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")
    
    # Gemini Vision API Key
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    # Groq Vision API Key (Fallback during dev/testing)
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    # OpenRouter API Key (Free :free vision models for dev/testing)
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    # NVIDIA NIM API Key (build.nvidia.com direct Nemotron VL access)
    NVIDIA_API_KEY: str = os.getenv("NVIDIA_API_KEY", "")
    DISABLE_NVIDIA: bool = os.getenv("DISABLE_NVIDIA", "false").lower() == "true"
    # Set DISABLE_GEMINI=true to test fallback providers directly without waiting on Gemini retries
    DISABLE_GEMINI: bool = os.getenv("DISABLE_GEMINI", "false").lower() == "true"
    # Production Gemini model pinning (prevents cross-provider score drift)
    GEMINI_INDEXER_MODEL: str = os.getenv("GEMINI_INDEXER_MODEL", "gemini-3.5-flash-lite")
    GEMINI_OCR_MODEL: str = os.getenv("GEMINI_OCR_MODEL", "gemini-3.5-flash-lite")
    GEMINI_GRADER_MODEL: str = os.getenv("GEMINI_GRADER_MODEL", "gemini-3-flash-preview")
    GEMINI_ESCALATION_MODEL: str = os.getenv("GEMINI_ESCALATION_MODEL", "gemini-3-flash-preview")
    GEMINI_THINKING_BUDGET: int = int(os.getenv("GEMINI_THINKING_BUDGET", "2048"))
    # Set to 0 to disable client-side RPM throttling on paid tiers
    GEMINI_MAX_RPM: int = int(os.getenv("GEMINI_MAX_RPM", "150"))
    # Concurrent AI vision calls per worker process & concurrent queued papers
    VISION_MAX_CONCURRENCY: int = int(os.getenv("VISION_MAX_CONCURRENCY", "15"))
    GRADER_WORKER_CONCURRENCY: int = int(os.getenv("GRADER_WORKER_CONCURRENCY", "4"))
    SAVE_LOCAL_JSON_REPORTS: bool = os.getenv("SAVE_LOCAL_JSON_REPORTS", "false").lower() == "true"
    # Disabled by default so every Re-grade reads, grades, and audits the student PDF fresh
    ENABLE_STUDENT_CACHE: bool = os.getenv("ENABLE_STUDENT_CACHE", "false").lower() == "true"
    # Blind OCR consensus passes (default 2, up to 3 on disagreements/arithmetic alerts)
    TRANSCRIPTION_PASSES: int = int(os.getenv("TRANSCRIPTION_PASSES", "3"))
    # Verify every awarded mark's cited `evidence_quote` exists in the locked transcript
    REQUIRE_EVIDENCE_QUOTE: bool = os.getenv("REQUIRE_EVIDENCE_QUOTE", "true").lower() == "true"
    STRICT_GEMINI_ONLY: bool = os.getenv("STRICT_GEMINI_ONLY", "true").lower() == "true"
    
    # API Settings
    API_PORT: int = int(os.getenv("PORT", "8000"))
    CORS_ORIGINS: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000", "*"]
    
    model_config = {
        "env_file": str(Path(__file__).resolve().parent.parent / ".env"),
        "extra": "ignore"
    }

settings = Settings()

# Ensure required directories exist
for path in [
    settings.DATA_DIR,
    settings.RAW_PDFS_DIR,
    settings.EXTRACTED_DIR,
    settings.PAPERS_DIR,
    settings.REPORTS_DIR,
    settings.CURRICULUM_DIR,
    settings.PROMPTS_DIR,
    settings.SUBMISSIONS_DIR,
    settings.WIKI_DIR,
    settings.WIKI_DIR / "mark_schemes",
    settings.WIKI_DIR / "questions",
    settings.WIKI_DIR / "topics",
]:
    path.mkdir(parents=True, exist_ok=True)
