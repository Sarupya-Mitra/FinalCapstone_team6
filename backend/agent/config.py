"""
Configuration for the OpenRouter-backed invoice AI agent.

Values come from the central backend settings (backend/.env, see
backend/.env.example); there is no separate agent env file.
"""
from app.core.config import settings

AI_PROVIDER = "openrouter"

OPENROUTER_API_KEY = settings.OPENROUTER_API_KEY.strip()
OPENROUTER_BASE_URL = settings.OPENROUTER_BASE_URL.rstrip("/")
AI_MODEL = settings.OPENROUTER_MODEL.strip()
OPENROUTER_TIMEOUT = float(settings.OPENROUTER_TIMEOUT)

# Optional OpenRouter attribution headers
OPENROUTER_APP_NAME = settings.OPENROUTER_APP_NAME
OPENROUTER_SITE_URL = settings.OPENROUTER_SITE_URL

# Upper bound on invoice text sent to the model
AI_MAX_INPUT_CHARS = settings.AI_MAX_INPUT_CHARS
