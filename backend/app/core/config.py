"""
Central configuration for the backend (FastAPI app + AI agent).

All values come from a single file, backend/.env (see backend/.env.example).
Real process environment variables take precedence over the file.
"""
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent
# The one and only env file for the backend
ENV_FILE = BASE_DIR / ".env"
# Invoice storage directory
UPLOAD_DIR = BASE_DIR / "uploads" / "invoices"
# Max upload size = 10MB
MAX_FILE_SIZE = 10 * 1024 * 1024
# Only .pdf allowed
ALLOWED_EXTENSIONS = {".pdf"}


class Settings(BaseSettings):
    # DATABASE
    DB_HOST: str
    DB_PORT: int
    DB_NAME: str
    DB_USER: str
    DB_PASSWORD: str

    # JWT Configuration
    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30

    # AI agent (OpenRouter)
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = "meta-llama/llama-3.3-70b-instruct:free"
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    OPENROUTER_TIMEOUT: float = 60
    OPENROUTER_APP_NAME: str = "Invoice Processing System"
    OPENROUTER_SITE_URL: str = "http://localhost"
    # Upper bound on invoice text sent to the model
    AI_MAX_INPUT_CHARS: int = 20000

    model_config = SettingsConfigDict(
        # Absolute path so it works no matter which directory the app runs from
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        # Ignore unrelated keys (e.g. SEED_USER_PASSWORD) instead of failing
        extra="ignore",
    )


settings = Settings()
