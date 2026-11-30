"""
Configuration for the invoice AI agent.

Values come from the central backend settings (backend/.env, see
backend/.env.example). AI_PROVIDER switches the LLM backend without any
code change:

    AI_PROVIDER=local       Ollama / LM Studio (OpenAI-compatible, no key needed)
    AI_PROVIDER=openrouter  OpenRouter
    AI_PROVIDER=foundry     Azure AI Foundry / Azure OpenAI

All three speak the OpenAI chat-completions protocol; only the base URL,
model name and auth header differ. The rest of the agent reads the
resolved AI_* values below and never needs to know which provider is used.
"""
from app.core.config import settings

AI_PROVIDER = settings.AI_PROVIDER
AI_TIMEOUT = float(settings.AI_TIMEOUT)
# Upper bound on invoice text sent to the model
AI_MAX_INPUT_CHARS = settings.AI_MAX_INPUT_CHARS
# Rate-limit (HTTP 429) handling and the agent output cap; see app/core/config.py
AI_RATE_LIMIT_RETRIES = max(0, settings.AI_RATE_LIMIT_RETRIES)
AI_RATE_LIMIT_MAX_WAIT = float(settings.AI_RATE_LIMIT_MAX_WAIT)
AI_AGENT_MAX_TOKENS = settings.AI_AGENT_MAX_TOKENS

# Optional OpenRouter attribution headers
OPENROUTER_APP_NAME = settings.OPENROUTER_APP_NAME
OPENROUTER_SITE_URL = settings.OPENROUTER_SITE_URL

_PROFILES = {
    "local": {
        "base_url": settings.LOCAL_LLM_BASE_URL,
        "model": settings.LOCAL_LLM_MODEL,
        "api_key": settings.LOCAL_LLM_API_KEY,
        "api_version": "",
        "key_required": False,
    },
    "openrouter": {
        "base_url": settings.OPENROUTER_BASE_URL,
        "model": settings.OPENROUTER_MODEL,
        "api_key": settings.OPENROUTER_API_KEY,
        "api_version": "",
        "key_required": True,
    },
    "foundry": {
        "base_url": settings.FOUNDRY_ENDPOINT,
        "model": settings.FOUNDRY_MODEL,
        "api_key": settings.FOUNDRY_API_KEY,
        "api_version": settings.FOUNDRY_API_VERSION,
        "key_required": True,
    },
}
_profile = _PROFILES[AI_PROVIDER]

# Resolved settings for the active provider
AI_BASE_URL = _profile["base_url"].strip().rstrip("/")
AI_MODEL = _profile["model"].strip()
AI_API_KEY = _profile["api_key"].strip()
AI_API_VERSION = _profile["api_version"].strip()
AI_KEY_REQUIRED = _profile["key_required"]
