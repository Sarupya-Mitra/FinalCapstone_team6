"""
Central configuration for the backend (FastAPI app + AI agent).

All values come from a single file, backend/.env (see backend/.env.example).
Real process environment variables take precedence over the file.
"""
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent
# The one and only env file for the backend
ENV_FILE = BASE_DIR / ".env"
# Max upload size per file = 10MB. Every file (original + compressed PDF copy)
# is stored in the database; nothing is written to disk.
# Supported formats: app/services/document_converter.py
MAX_FILE_SIZE = 10 * 1024 * 1024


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

    # Key for hashing vendor bank account numbers (falls back to
    # JWT_SECRET_KEY). Changing it invalidates stored bank hashes.
    BANK_HASH_SECRET: str = ""

    # ---------------------------------------------------------------
    # AI agent: which LLM provider to use.
    #   local      -> any OpenAI-compatible local server (Ollama, LM Studio)
    #   openrouter -> OpenRouter
    #   foundry    -> Azure AI Foundry / Azure OpenAI deployment
    # ---------------------------------------------------------------
    AI_PROVIDER: Literal["local", "openrouter", "foundry"] = "local"
    # Seconds per request (local models on CPU can be slow)
    AI_TIMEOUT: float = 120
    # Upper bound on invoice text sent to the model
    AI_MAX_INPUT_CHARS: int = 20000
    # On HTTP 429 (rate limit) wait and retry instead of failing at once.
    # The wait honours the provider's Retry-After header (Azure sends one),
    # otherwise backs off 2s, 4s, 8s... A requested wait longer than
    # AI_RATE_LIMIT_MAX_WAIT seconds is not worth blocking on: fail instead.
    AI_RATE_LIMIT_RETRIES: int = 3
    AI_RATE_LIMIT_MAX_WAIT: float = 30
    # Output cap for the agent (LangChain) calls. Azure counts max_tokens
    # against the tokens-per-minute quota when a request is admitted.
    AI_AGENT_MAX_TOKENS: int = 1000
    # Policy RAG embeddings:
    #   local       -> fastembed on this machine (no API, model cached once)
    #   ai_provider -> the active AI_PROVIDER's OpenAI-compatible /embeddings
    #                  endpoint (Ollama, OpenRouter, Foundry deployment)
    EMBEDDING_PROVIDER: Literal["local", "ai_provider"] = "local"
    EMBEDDING_MODEL: str = "BAAI/bge-small-en-v1.5"
    EMBEDDING_CACHE_DIR: str = ""  # default: backend/.cache/fastembed
    POLICY_SEARCH_TOP_K: int = 5
    # Advisory LLM review of each submitted invoice against retrieved clauses.
    # Off by default: small local models (e.g. llama3.2:3b) misread clauses
    # and numbers. Turn on with a stronger model (Foundry, 8B+ local).
    # The binding policy rules (policy_rules) always run, either way.
    AI_POLICY_REVIEW_ENABLED: bool = False

    # Reading scanned invoices (Phase 5): PDF text layer first, then
    # Tesseract OCR, then (optional) a vision model for poor scans.
    OCR_ENABLED: bool = True
    TESSERACT_CMD: str = ""            # empty = `tesseract` on PATH
    OCR_LANGUAGES: str = "eng"         # e.g. "eng+hin"
    OCR_DPI: int = 300
    OCR_MIN_CONFIDENCE: float = 60     # mean word confidence (0-100) to trust OCR
    VISION_ENABLED: bool = False       # needs a vision-capable model
    VISION_MODEL: str = ""             # e.g. qwen2.5vl:3b on Ollama; empty = the AI model
    VISION_MAX_PAGES: int = 3

    # Review graph (Phase 4): the LLM orchestrator that picks read-only
    # investigations and writes the approver briefing. Mandatory controls run
    # either way; with it off the briefing is rule-based.
    AGENT_ORCHESTRATOR_ENABLED: bool = True
    AGENT_MAX_TOOL_CALLS: int = 3

    # Bulk upload (app/services/bulk_upload.py). Two separate limits:
    #   BULK_WORKERS          documents read at the same time (PDF render +
    #                         Tesseract OCR are CPU-bound: ~half the CPU cores)
    #   BULK_LLM_CONCURRENCY  calls to the AI model at the same time. A local
    #                         Ollama model on CPU answers one at a time: keep 1.
    #                         Foundry / OpenRouter: size it to the quota;
    #                         ~4-5k tokens per invoice, so a 30k TPM
    #                         deployment fits 2.
    BULK_WORKER_ENABLED: bool = True
    BULK_WORKERS: int = 3
    BULK_LLM_CONCURRENCY: int = 1
    BULK_MAX_FILES_PER_BATCH: int = 200
    BULK_MAX_FILES_PER_REQUEST: int = 10
    # Let the LLM agent pick vendor-lookup tools when the deterministic
    # lookups do not find exactly one vendor. Off = deterministic ranking only.
    VENDOR_AGENT_ENABLED: bool = True
    VENDOR_AGENT_MAX_TOOL_CALLS: int = 4

    # Record every LLM/tool call in agent_runs / agent_steps
    AI_TELEMETRY_ENABLED: bool = True
    # Price of the ACTIVE provider/model in USD per 1M tokens (0 for local)
    AI_COST_INPUT_PER_1M_TOKENS: float = 0
    AI_COST_OUTPUT_PER_1M_TOKENS: float = 0

    # Local (Ollama default; LM Studio is http://localhost:1234/v1)
    LOCAL_LLM_BASE_URL: str = "http://localhost:11434/v1"
    LOCAL_LLM_MODEL: str = "llama3.2:3b"
    LOCAL_LLM_API_KEY: str = ""  # usually not needed

    # OpenRouter
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = "meta-llama/llama-3.3-70b-instruct:free"
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    OPENROUTER_APP_NAME: str = "Invoice Processing System"
    OPENROUTER_SITE_URL: str = "http://localhost"

    # Azure AI Foundry. FOUNDRY_ENDPOINT is the base URL that
    # "/chat/completions" is appended to, e.g.
    #   https://<resource>.openai.azure.com/openai/v1            (v1 API, no version)
    #   https://<resource>.openai.azure.com/openai/deployments/<deployment>
    #                                                            (needs FOUNDRY_API_VERSION)
    FOUNDRY_ENDPOINT: str = ""
    FOUNDRY_API_KEY: str = ""
    FOUNDRY_MODEL: str = ""  # deployment name
    FOUNDRY_API_VERSION: str = ""  # e.g. 2024-10-21; leave empty for the v1 API

    model_config = SettingsConfigDict(
        # Absolute path so it works no matter which directory the app runs from
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        # Ignore unrelated keys (e.g. SEED_USER_PASSWORD) instead of failing
        extra="ignore",
    )


settings = Settings()
