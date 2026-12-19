## Reads all app settings from environment variables in one place.
import os
from pathlib import Path


def _load_dotenv_file() -> None:
    ## Load variables from a local .env file if it exists (does not override real env vars).
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _fix_database_url(url: str) -> str:
    ## Render gives postgres:// URLs, and SQLAlchemy 2.1 defaults postgresql:// to psycopg v3.
    ## Force postgresql+psycopg2:// so psycopg2-binary is always used cleanly on both 2.0 and 2.1.
    cleaned = (url or "").strip()
    if not cleaned:
        return "sqlite:///./hireflow.db"
    if cleaned.startswith("postgres://"):
        return cleaned.replace("postgres://", "postgresql+psycopg2://", 1)
    if cleaned.startswith("postgresql://"):
        return cleaned.replace("postgresql://", "postgresql+psycopg2://", 1)
    return cleaned


def _to_int(value: str, default: int) -> int:
    ## Safely parse integer env vars so blank strings never crash startup.
    try:
        return int((value or "").strip())
    except ValueError:
        return default


def _to_bool(value: str, default: bool = True) -> bool:
    ## Convert common text values like "true"/"false" into a Python boolean.
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


_load_dotenv_file()


class Settings:
    ## Central settings object used across the whole app.
    APP_SECRET: str = os.getenv("APP_SECRET", "change-me-in-production")
    HR_USERNAME: str = os.getenv("HR_USERNAME", "admin")
    HR_PASSWORD: str = os.getenv("HR_PASSWORD", "admin123")
    DATABASE_URL: str = _fix_database_url(
        os.getenv("DATABASE_URL", "sqlite:///./hireflow.db")
    )
    LLM_API_KEY: str = os.getenv("LLM_API_KEY", "").strip()
    LLM_MODEL: str = os.getenv("LLM_MODEL", "gemini-2.0-flash").strip()
    SMTP_HOST: str = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
    SMTP_PORT: int = _to_int(os.getenv("SMTP_PORT", "587"), 587)
    SMTP_USER: str = os.getenv("SMTP_USER", "").strip()
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "").strip()
    EMAIL_FROM: str = (
        os.getenv("EMAIL_FROM", "").strip()
        or os.getenv("SMTP_USER", "").strip()
        or "noreply@hireflow.local"
    )
    EMAIL_DRY_RUN: bool = _to_bool(os.getenv("EMAIL_DRY_RUN", "true"), default=True)
    BASE_URL: str = os.getenv("BASE_URL", "http://localhost:8000").rstrip("/")


settings = Settings()
