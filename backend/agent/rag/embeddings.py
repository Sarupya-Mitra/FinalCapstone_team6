"""
Text embeddings for policy RAG, switchable with EMBEDDING_PROVIDER:

    local        fastembed (ONNX) on this machine; model downloaded once
                 into EMBEDDING_CACHE_DIR, no API key, no per-call cost
    ai_provider  POST {AI_BASE_URL}/embeddings on the active AI_PROVIDER
                 (Ollama, OpenRouter, an Azure AI Foundry deployment ...)

Vectors are L2-normalised, so cosine similarity is a dot product.
Each stored chunk records the model that embedded it; search only compares
vectors from the same model (re-index after changing the model).
"""
import json
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

from agent import config, telemetry
from app.core.config import BASE_DIR, settings

_model = None
_model_lock = threading.Lock()


class EmbeddingError(Exception):
    pass


def model_id() -> str:
    """Identifier stored with every vector (provider + model)."""
    if settings.EMBEDDING_PROVIDER == "local":
        return f"fastembed:{settings.EMBEDDING_MODEL}"
    return f"{config.AI_PROVIDER}:{settings.EMBEDDING_MODEL}"


def _normalise(vectors) -> np.ndarray:
    array = np.asarray(vectors, dtype=np.float32)
    if array.ndim != 2 or not array.size:
        raise EmbeddingError("Embedding provider returned no vectors")
    norms = np.linalg.norm(array, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return array / norms


def _local_model():
    global _model
    with _model_lock:
        if _model is None:
            from fastembed import TextEmbedding

            cache = Path(settings.EMBEDDING_CACHE_DIR or BASE_DIR / ".cache" / "fastembed")
            cache.mkdir(parents=True, exist_ok=True)
            _model = TextEmbedding(settings.EMBEDDING_MODEL, cache_dir=str(cache))
        return _model


def _embed_local(texts: list[str]) -> np.ndarray:
    return _normalise(list(_local_model().embed(texts)))


def _embed_remote(texts: list[str]) -> np.ndarray:
    from agent.client import _endpoint_url, _headers  # same auth as chat calls

    url = _endpoint_url().replace("/chat/completions", "/embeddings")
    request = urllib.request.Request(
        url,
        data=json.dumps({"model": settings.EMBEDDING_MODEL, "input": texts}).encode("utf-8"),
        headers=_headers(),
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=config.AI_TIMEOUT) as response:
            body = json.loads(response.read().decode("utf-8"))
        data = sorted(body["data"], key=lambda d: d["index"])
        return _normalise([d["embedding"] for d in data])
    except Exception as e:
        raise EmbeddingError(f"Embedding request failed: {type(e).__name__}") from None


def embed_texts(texts: list[str], purpose: str = "embed") -> np.ndarray:
    """Embed texts as an (n, dim) float32 array of unit vectors."""
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    started = time.perf_counter()
    status, error = "success", None
    try:
        if settings.EMBEDDING_PROVIDER == "local":
            return _embed_local(texts)
        return _embed_remote(texts)
    except EmbeddingError as e:
        status, error = "failed", str(e)
        raise
    except Exception as e:
        status, error = "failed", f"{type(e).__name__}: {e}"
        raise EmbeddingError(f"Embedding failed: {error}") from None
    finally:
        telemetry.record_step(
            "tool", f"embed_{purpose}", status,
            latency_ms=int((time.perf_counter() - started) * 1000),
            error_message=error,
            metadata={"texts": len(texts), "model": model_id()},
        )
