"""
Bulk upload: a database-backed work queue processed in the background.

    POST /bulk-uploads/{id}/files   stores the raw files (fast) as 'queued' rows
    BulkUploadWorker                claims queued rows and processes each one:
        reading     convert to PDF, compress, duplicate check, text layer / OCR
        extracting  AI field extraction (incl. the seller's details)
        matching    vendor resolution (deterministic lookups, agent if needed)
    -> ready | needs_vendor | duplicate | failed

Why it does not overload the machine:
  * the HTTP request only stores bytes; all heavy work happens here;
  * BULK_WORKERS rows are processed at a time (PDF render + OCR are CPU-bound);
  * a separate semaphore allows only BULK_LLM_CONCURRENCY model calls at once
    (a local Ollama model answers one request at a time; more just time out);
  * rows are claimed with FOR UPDATE SKIP LOCKED, so several app processes can
    share the queue, and rows left 'processing' by a crash are re-queued.
"""
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException

from agent import AI_MODEL, AI_PROVIDER, AIAgentError, your_ai_agent
from agent.vendor_match import gather_facts, public_facts, resolve_vendor
from agent.vision import vision_reader
from app.core.config import settings
from app.db.database import get_connection_db
from app.services.document_reader import DocumentReadError, read_document
from app.services.invoice_intake import find_invoice_by_pdf_hash, prepare_upload, validate_ai_output

logger = logging.getLogger(__name__)

STALE_AFTER_MINUTES = 10
MAX_ATTEMPTS = 3
POLL_SECONDS = 2.0


# ------------------------------------------------------------------
# Queue operations (each takes a connection and commits)
# ------------------------------------------------------------------
def claim_items(conn, limit: int) -> list[int]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            UPDATE upload_batch_items
            SET status = 'processing', stage = 'reading', locked_at = now(),
                attempts = attempts + 1, error_message = NULL, updated_at = now()
            WHERE item_id IN (
                SELECT item_id FROM upload_batch_items
                WHERE status = 'queued'
                ORDER BY item_id
                FOR UPDATE SKIP LOCKED
                LIMIT %s
            )
            RETURNING item_id
            """,
            (limit,),
        )
        ids = sorted(row[0] for row in cursor.fetchall())
    conn.commit()
    return ids


def requeue_stale(conn) -> int:
    """Rows stuck in 'processing' (server stopped mid-way) go back to the queue."""
    with conn.cursor() as cursor:
        cursor.execute(
            f"""
            UPDATE upload_batch_items
            SET status = CASE WHEN attempts >= %s THEN 'failed' ELSE 'queued' END,
                error_message = CASE WHEN attempts >= %s
                                     THEN 'Processing was interrupted too many times' END,
                stage = NULL, locked_at = NULL, updated_at = now()
            WHERE status = 'processing'
              AND locked_at < now() - interval '{STALE_AFTER_MINUTES} minutes'
            """,
            (MAX_ATTEMPTS, MAX_ATTEMPTS),
        )
        count = cursor.rowcount
    conn.commit()
    return count


def _set_stage(conn, item_id: int, stage: str, **columns) -> None:
    sets = ["stage = %s", "locked_at = now()", "updated_at = now()"]
    values = [stage]
    for name, value in columns.items():
        sets.append(f"{name} = %s")
        values.append(value)
    with conn.cursor() as cursor:
        cursor.execute(f"UPDATE upload_batch_items SET {', '.join(sets)} WHERE item_id = %s",
                       (*values, item_id))
    conn.commit()


def _finish(conn, item_id: int, status: str, **columns) -> None:
    sets = ["status = %s", "stage = NULL", "locked_at = NULL", "processed_at = now()", "updated_at = now()"]
    values = [status]
    for name, value in columns.items():
        sets.append(f"{name} = %s")
        values.append(value)
    with conn.cursor() as cursor:
        cursor.execute(f"UPDATE upload_batch_items SET {', '.join(sets)} WHERE item_id = %s",
                       (*values, item_id))
    conn.commit()


def _json(value):
    return json.dumps(value, default=str) if value is not None else None


# ------------------------------------------------------------------
# One item
# ------------------------------------------------------------------
def process_item(item_id: int, llm_slot=None) -> str:
    """Run one queued file through reading -> extracting -> matching. Returns the final status."""
    llm_slot = llm_slot or threading.BoundedSemaphore(1)
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT original_filename, file_data FROM upload_batch_items WHERE item_id = %s",
                (item_id,),
            )
            row = cursor.fetchone()
        conn.commit()
        if row is None or row[1] is None:
            return "missing"
        filename, raw = row[0], bytes(row[1])

        # ---- reading
        try:
            prepared = prepare_upload(raw, filename)
        except HTTPException as e:
            _finish(conn, item_id, "failed", error_message=str(e.detail)[:1000])
            return "failed"

        with conn.cursor() as cursor:
            duplicate = find_invoice_by_pdf_hash(cursor, prepared.compressed.sha256)
        conn.commit()
        if duplicate is not None:
            _finish(conn, item_id, "duplicate", duplicate_of_invoice_id=duplicate["invoice_id"],
                    source_type=prepared.converted.source_type,
                    error_message=f"Already uploaded as invoice #{duplicate['invoice_id']} "
                                  f"({duplicate['original_filename']}, status: {duplicate['status']}).")
            return "duplicate"

        try:
            document = read_document(prepared.compressed.data, vision=vision_reader())
        except DocumentReadError as e:
            _finish(conn, item_id, "failed", error_message=str(e)[:1000])
            return "failed"

        _set_stage(
            conn, item_id, "extracting",
            pdf_data=prepared.compressed.data,
            pdf_page_count=prepared.compressed.page_count,
            pdf_original_size=prepared.compressed.original_size,
            source_type=prepared.converted.source_type,
            mime_type=prepared.converted.mime_type,
            document_text=document.text,
            text_source=document.source,
            text_confidence=document.confidence,
            text_details=_json(document.details()),
        )

        # ---- extracting
        extraction, status, error, started = None, "no_text", None, time.time()
        if document.text:
            try:
                with llm_slot:
                    ai_result = your_ai_agent(document.text)
                validated = validate_ai_output(ai_result)
                extraction = validated.model_dump(mode="json")
                extraction["vendor"] = ai_result.get("vendor") or {}
                status = "success"
            except AIAgentError as e:
                status, error = e.run_status, str(e)[:1000]
            except ValueError as e:
                status, error = "failed", str(e)[:1000]
        else:
            error = "No readable text found in the document (text layer, OCR and vision)"

        _set_stage(
            conn, item_id, "matching",
            extracted_json=_json({k: v for k, v in extraction.items() if k != "vendor"} if extraction else None),
            extraction_status=status, extraction_error=error,
            extraction_provider=AI_PROVIDER, extraction_model=AI_MODEL,
            extraction_ms=int((time.time() - started) * 1000),
        )

        # ---- matching
        facts = gather_facts(document.text, extraction)
        with conn.cursor() as cursor:
            result = resolve_vendor(cursor, facts, extraction, llm_slot=llm_slot)
            duplicate_of = None
            if result["vendor_id"] and extraction and extraction.get("invoice_number"):
                cursor.execute(
                    """
                    SELECT invoice_id FROM invoices
                    WHERE vendor_id = %s AND invoice_number = %s AND duplicate_of_invoice_id IS NULL
                    LIMIT 1
                    """,
                    (result["vendor_id"], extraction["invoice_number"]),
                )
                hit = cursor.fetchone()
                if hit:
                    duplicate_of = hit[0]
                    result["warnings"].append(
                        f"Invoice number {extraction['invoice_number']} already exists for this vendor "
                        f"(invoice #{hit[0]}); it will be flagged as a duplicate.")
        conn.commit()

        agent = result.get("agent") or None
        _finish(
            conn, item_id, result["status"],
            vendor_facts=_json(public_facts(facts)),
            matched_vendor_id=result["vendor_id"],
            match_method=result["method"],
            match_confidence=result["confidence"],
            match_evidence=_json({"reasons": result["evidence"], "warnings": result["warnings"]}),
            vendor_candidates=_json(result["candidates"]),
            new_vendor_draft=_json(result["draft"]),
            draft_group_key=result["group_key"],
            agent_trace=_json({k: agent.get(k) for k in ("decision", "trace", "error", "run_id")} if agent else None),
            duplicate_of_invoice_id=duplicate_of,
        )
        return result["status"]
    except Exception as e:
        logger.exception("Bulk upload item %s failed", item_id)
        conn.rollback()
        try:
            _finish(conn, item_id, "failed", error_message=f"Unexpected error: {type(e).__name__}")
        except Exception:
            conn.rollback()
        return "failed"
    finally:
        conn.close()


# ------------------------------------------------------------------
# Worker
# ------------------------------------------------------------------
class BulkUploadWorker:
    """Background dispatcher started with the app (see app/main.py)."""

    def __init__(self, workers: int | None = None, llm_concurrency: int | None = None):
        self.workers = max(1, workers or settings.BULK_WORKERS)
        self.llm_slot = threading.BoundedSemaphore(max(1, llm_concurrency or settings.BULK_LLM_CONCURRENCY))
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._active = 0
        self._lock = threading.Lock()
        self._pool: ThreadPoolExecutor | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="bulk-upload")
        self._thread = threading.Thread(target=self._run, name="bulk-upload-dispatcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)

    def notify(self) -> None:
        """New files were queued: wake up now instead of at the next poll."""
        self._wake.set()

    def _done(self, _future) -> None:
        with self._lock:
            self._active -= 1
        self._wake.set()

    def _run(self) -> None:
        last_sweep = 0.0
        while not self._stop.is_set():
            try:
                conn = get_connection_db()
                try:
                    if time.time() - last_sweep > 60:
                        requeued = requeue_stale(conn)
                        if requeued:
                            logger.info("Bulk upload: re-queued %s interrupted item(s)", requeued)
                        last_sweep = time.time()
                    with self._lock:
                        free = self.workers - self._active
                    ids = claim_items(conn, free) if free > 0 else []
                finally:
                    conn.close()
                for item_id in ids:
                    with self._lock:
                        self._active += 1
                    self._pool.submit(process_item, item_id, self.llm_slot).add_done_callback(self._done)
            except Exception:
                logger.exception("Bulk upload dispatcher error")
                ids = []
            if not ids:
                self._wake.wait(POLL_SECONDS)
                self._wake.clear()


worker = BulkUploadWorker()
