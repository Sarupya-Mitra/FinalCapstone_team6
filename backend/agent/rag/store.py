"""
Policy document storage and retrieval (raw SQL + numpy).

Embeddings live in policy_chunks.embedding (REAL[]). Search loads the
active chunks' vectors once into an in-memory matrix (cached until the
chunk set changes) and ranks them by cosine similarity, blended with a
small keyword score so exact terms like "purchase order" or "GSTIN" are
not missed by a small embedding model.
"""
import hashlib
import re
import threading

import numpy as np

from agent.rag.chunking import chunk_policy, embedding_text
from agent.rag.embeddings import embed_texts, model_id
from app.core.config import settings

KEYWORD_WEIGHT = 0.2
_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "of", "to", "and", "or", "for", "in", "on", "is", "are", "be", "by", "with",
         "must", "shall", "any", "all", "this", "that", "than", "as", "at", "it", "from", "not", "no"}

_cache: dict = {"key": None, "matrix": None, "rows": []}
_cache_lock = threading.Lock()


def _terms(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1}


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------
# Ingestion
# ------------------------------------------------------------------
def store_chunks(cursor, document_id: int, title: str, text: str) -> int:
    """(Re)build the chunks of one document. Returns the number of chunks."""
    chunks = chunk_policy(text)
    if not chunks:
        raise ValueError("The policy document has no text to index")
    vectors = embed_texts([embedding_text(c, title) for c in chunks], purpose="policy_index")
    model = model_id()
    cursor.execute("DELETE FROM policy_chunks WHERE document_id = %s", (document_id,))
    for chunk, vector in zip(chunks, vectors):
        cursor.execute(
            """
            INSERT INTO policy_chunks
                (document_id, chunk_index, clause_ref, heading, content, embedding, embedding_model)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (document_id, chunk.index, chunk.clause_ref, (chunk.heading or "")[:300] or None,
             chunk.content, [float(x) for x in vector], model),
        )
    invalidate_cache()
    return len(chunks)


def ingest_document(cursor, *, code: str, title: str, text: str, version: str = "1.0",
                    category: str = "procurement", effective_date=None, source_filename=None,
                    user: dict | None = None) -> dict:
    """Create or replace a policy document (by code) and index its clauses."""
    text = text.strip()
    if not text:
        raise ValueError("The policy document is empty")
    cursor.execute(
        """
        INSERT INTO policy_documents (code, title, version, category, effective_date, status,
                                      source_filename, content, content_sha256,
                                      uploaded_by_role, uploaded_by_id)
        VALUES (%s, %s, %s, %s, %s, 'active', %s, %s, %s, %s, %s)
        ON CONFLICT (code) DO UPDATE SET
            title = EXCLUDED.title, version = EXCLUDED.version, category = EXCLUDED.category,
            effective_date = EXCLUDED.effective_date, status = 'active',
            source_filename = EXCLUDED.source_filename, content = EXCLUDED.content,
            content_sha256 = EXCLUDED.content_sha256, uploaded_by_role = EXCLUDED.uploaded_by_role,
            uploaded_by_id = EXCLUDED.uploaded_by_id, updated_at = now()
        RETURNING document_id
        """,
        (code.strip().upper(), title.strip(), version, category, effective_date, source_filename,
         text, sha256_text(text), (user or {}).get("role"), (user or {}).get("id")),
    )
    document_id = cursor.fetchone()[0]
    count = store_chunks(cursor, document_id, title, text)
    return {"document_id": document_id, "chunks": count}


def reindex_all(cursor) -> dict:
    """Re-embed every document with the current embedding model."""
    cursor.execute("SELECT document_id, title, content FROM policy_documents ORDER BY document_id")
    totals = {"documents": 0, "chunks": 0}
    for document_id, title, content in cursor.fetchall():
        totals["chunks"] += store_chunks(cursor, document_id, title, content)
        totals["documents"] += 1
    return totals


# ------------------------------------------------------------------
# Retrieval
# ------------------------------------------------------------------
def invalidate_cache() -> None:
    with _cache_lock:
        _cache["key"] = None


def _load_index(cursor, model: str):
    cursor.execute(
        """
        SELECT COUNT(*), COALESCE(MAX(c.chunk_id), 0), COALESCE(MAX(d.updated_at)::text, '')
        FROM policy_chunks c
        JOIN policy_documents d ON d.document_id = c.document_id
        WHERE d.status = 'active' AND c.embedding_model = %s
        """,
        (model,),
    )
    key = (model, *cursor.fetchone())
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["matrix"], _cache["rows"]
    cursor.execute(
        """
        SELECT c.chunk_id, c.clause_ref, c.heading, c.content, c.embedding,
               d.document_id, d.code, d.title, d.version
        FROM policy_chunks c
        JOIN policy_documents d ON d.document_id = c.document_id
        WHERE d.status = 'active' AND c.embedding_model = %s
        ORDER BY c.chunk_id
        """,
        (model,),
    )
    rows, vectors = [], []
    for chunk_id, clause_ref, heading, content, embedding, doc_id, code, title, version in cursor.fetchall():
        rows.append({
            "chunk_id": chunk_id, "document_id": doc_id, "code": code, "title": title,
            "version": version, "clause_ref": clause_ref, "heading": heading, "content": content,
            "terms": _terms(f"{heading or ''} {content}"),
        })
        vectors.append(embedding)
    matrix = np.asarray(vectors, dtype=np.float32) if vectors else np.zeros((0, 0), dtype=np.float32)
    with _cache_lock:
        _cache.update(key=key, matrix=matrix, rows=rows)
    return matrix, rows


def search_policy(cursor, query: str, k: int | None = None, min_score: float = 0.0) -> list[dict]:
    """Top-k policy clauses for a question, with citation and score."""
    query = (query or "").strip()
    if not query:
        return []
    k = k or settings.POLICY_SEARCH_TOP_K
    matrix, rows = _load_index(cursor, model_id())
    if not rows:
        return []
    q = embed_texts([query], purpose="policy_search")[0]
    if matrix.shape[1] != q.shape[0]:
        raise ValueError("Stored policy vectors use a different dimension; re-index the policies")
    semantic = matrix @ q
    q_terms = _terms(query)
    keyword = np.array([len(q_terms & r["terms"]) / len(q_terms) if q_terms else 0.0 for r in rows])
    scores = (1 - KEYWORD_WEIGHT) * semantic + KEYWORD_WEIGHT * keyword
    order = np.argsort(-scores)[:k]
    hits = []
    for i in order:
        if scores[i] < min_score:
            continue
        r = rows[i]
        hits.append({
            "chunk_id": r["chunk_id"], "document_id": r["document_id"], "code": r["code"],
            "title": r["title"], "version": r["version"], "clause_ref": r["clause_ref"],
            "heading": r["heading"], "content": r["content"],
            "citation": f"{r['code']} {r['clause_ref']}" if r["clause_ref"] else r["code"],
            "score": round(float(scores[i]), 3),
            "semantic": round(float(semantic[i]), 3),
        })
    return hits


def get_clause(cursor, document_id: int | None, clause_ref: str | None) -> dict | None:
    """The text of a specific clause (for rule citations)."""
    if document_id is None or not clause_ref:
        return None
    cursor.execute(
        """
        SELECT d.code, d.title, d.version, c.clause_ref, c.content
        FROM policy_chunks c
        JOIN policy_documents d ON d.document_id = c.document_id
        WHERE c.document_id = %s AND c.clause_ref = %s
        ORDER BY c.chunk_index
        LIMIT 1
        """,
        (document_id, clause_ref),
    )
    row = cursor.fetchone()
    if not row:
        return None
    code, title, version, ref, content = row
    return {"citation": f"{code} {ref}", "title": title, "version": version, "content": content}
