"""
Procurement policies (RAG source) and the deterministic policy rules.

Everyone signed in can read and search policies. Auditors (compliance)
upload, retire and re-index documents and tune the rule thresholds;
the admin portal (Phase 6) will take this over.
"""
import json
from datetime import date
from pathlib import Path

import pymupdf
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from agent.rag.embeddings import EmbeddingError
from agent.rag.store import ingest_document, invalidate_cache, reindex_all, search_policy
from app.db.database import fetch_all_dicts, fetch_one_dict, get_connection_db
from app.routers.auth import get_current_user, require_role
from app.schemas.policy import (
    PARAM_VALIDATORS,
    PolicyDocumentDetail,
    PolicyDocumentSummary,
    PolicyRule,
    PolicyRuleUpdate,
    PolicySearch,
    PolicySearchHit,
)
from app.services.audit import audit_details

router = APIRouter(prefix="/policies", tags=["Policies"])

MAX_POLICY_BYTES = 5 * 1024 * 1024
ALLOWED_POLICY_TYPES = {".pdf", ".md", ".txt"}

_DOC_SELECT = """
    SELECT d.document_id, d.code, d.title, d.version, d.category, d.effective_date,
           d.status, d.source_filename, d.created_at, d.updated_at,
           (SELECT COUNT(*) FROM policy_chunks c WHERE c.document_id = d.document_id) AS chunk_count
    FROM policy_documents d
"""

_RULE_SELECT = """
    SELECT r.rule_id, r.rule_key, r.description, r.params, r.severity, r.active,
           r.document_id, r.clause_ref, r.updated_at,
           CASE WHEN d.code IS NOT NULL AND r.clause_ref IS NOT NULL
                THEN d.code || ' ' || r.clause_ref END AS citation
    FROM policy_rules r
    LEFT JOIN policy_documents d ON d.document_id = r.document_id
"""


def _read_text(filename: str, raw: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        try:
            with pymupdf.open(stream=raw, filetype="pdf") as doc:
                return "\n".join(page.get_text() for page in doc)
        except Exception:
            raise HTTPException(status_code=400, detail="The PDF could not be read")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="Text files must be UTF-8")


@router.get("/", response_model=list[PolicyDocumentSummary])
def list_policies(current_user: dict = Depends(get_current_user)):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(_DOC_SELECT + " ORDER BY d.status, d.code")
            return fetch_all_dicts(cursor)
    finally:
        conn.close()


@router.get("/rules", response_model=list[PolicyRule])
def list_rules(current_user: dict = Depends(get_current_user)):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(_RULE_SELECT + " ORDER BY r.rule_id")
            return fetch_all_dicts(cursor)
    finally:
        conn.close()


@router.put("/rules/{rule_key}", response_model=PolicyRule)
def update_rule(rule_key: str, body: PolicyRuleUpdate, current_user: dict = Depends(require_role("auditor"))):
    if rule_key not in PARAM_VALIDATORS:
        raise HTTPException(status_code=404, detail="Unknown policy rule")
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "params" in changes:
        try:
            changes["params"] = json.dumps(PARAM_VALIDATORS[rule_key](changes["params"]))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    if not changes:
        raise HTTPException(status_code=400, detail="Nothing to update")

    sets = ", ".join(f"{k} = %s::jsonb" if k == "params" else f"{k} = %s" for k in changes)
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"UPDATE policy_rules SET {sets}, updated_at = now() WHERE rule_key = %s",
                [*changes.values(), rule_key],
            )
            if cursor.rowcount != 1:
                raise HTTPException(status_code=404, detail="Policy rule not found")
            cursor.execute(_RULE_SELECT + " WHERE r.rule_key = %s", (rule_key,))
            rule = fetch_one_dict(cursor)
        conn.commit()
        return rule
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.post("/search", response_model=list[PolicySearchHit])
def search_policies(body: PolicySearch, current_user: dict = Depends(get_current_user)):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            return search_policy(cursor, body.query, k=body.k)
    except EmbeddingError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    finally:
        conn.close()


@router.post("/reindex")
def reindex_policies(current_user: dict = Depends(require_role("auditor"))):
    """Re-embed every document, e.g. after changing EMBEDDING_MODEL."""
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            totals = reindex_all(cursor)
        conn.commit()
        return totals
    except EmbeddingError as e:
        conn.rollback()
        raise HTTPException(status_code=503, detail=str(e))
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.get("/{document_id}", response_model=PolicyDocumentDetail)
def get_policy(document_id: int, current_user: dict = Depends(get_current_user)):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(_DOC_SELECT + " WHERE d.document_id = %s", (document_id,))
            doc = fetch_one_dict(cursor)
            if doc is None:
                raise HTTPException(status_code=404, detail="Policy not found")
            cursor.execute(
                """
                SELECT chunk_id, chunk_index, clause_ref, heading, content, embedding_model
                FROM policy_chunks
                WHERE document_id = %s
                ORDER BY chunk_index
                """,
                (document_id,),
            )
            doc["clauses"] = fetch_all_dicts(cursor)
            return doc
    finally:
        conn.close()


@router.post("/", response_model=PolicyDocumentDetail, status_code=201)
def upload_policy(
    file: UploadFile = File(...),
    code: str = Form(..., min_length=2, max_length=20, pattern=r"^[A-Za-z0-9][A-Za-z0-9\-_]*$"),
    title: str = Form(..., min_length=2, max_length=200),
    version: str = Form("1.0", max_length=20),
    category: str = Form("procurement", max_length=50),
    effective_date: date | None = Form(None),
    current_user: dict = Depends(require_role("auditor")),
):
    """Upload (or replace, by code) a policy and index its clauses."""
    filename = Path(file.filename or "").name
    if Path(filename).suffix.lower() not in ALLOWED_POLICY_TYPES:
        raise HTTPException(status_code=400, detail="Upload a .pdf, .md or .txt policy document")
    raw = file.file.read(MAX_POLICY_BYTES + 1)
    if len(raw) > MAX_POLICY_BYTES:
        raise HTTPException(status_code=413, detail="Policy documents are limited to 5 MB")
    text = _read_text(filename, raw)
    if len(text.strip()) < 20:
        raise HTTPException(status_code=400, detail="The document has no readable text")

    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            result = ingest_document(
                cursor, code=code, title=title, text=text, version=version, category=category,
                effective_date=effective_date, source_filename=filename, user=current_user,
            )
        conn.commit()
    except EmbeddingError as e:
        conn.rollback()
        raise HTTPException(status_code=503, detail=str(e))
    except ValueError as e:
        conn.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    audit_details(entity_id=result["document_id"], code=code, chunks=result["chunks"])
    return get_policy(result["document_id"], current_user)


def _set_status(document_id: int, status: str) -> PolicyDocumentDetail:
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "UPDATE policy_documents SET status = %s, updated_at = now() WHERE document_id = %s",
                (status, document_id),
            )
            if cursor.rowcount != 1:
                raise HTTPException(status_code=404, detail="Policy not found")
        conn.commit()
        invalidate_cache()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return get_policy(document_id, {})


@router.post("/{document_id}/retire", response_model=PolicyDocumentDetail)
def retire_policy(document_id: int, current_user: dict = Depends(require_role("auditor"))):
    """Retired policies are no longer searched or cited."""
    return _set_status(document_id, "retired")


@router.post("/{document_id}/activate", response_model=PolicyDocumentDetail)
def activate_policy(document_id: int, current_user: dict = Depends(require_role("auditor"))):
    return _set_status(document_id, "active")
