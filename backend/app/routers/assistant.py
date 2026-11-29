"""Conversational assistant API (all roles; answers are scoped to the user)."""
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from agent.assistant import chat
from app.db.database import fetch_all_dicts, get_connection_db
from app.routers.auth import get_current_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/assistant", tags=["Assistant"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=2, max_length=1000)
    conversation_id: uuid.UUID | None = None


@router.post("/chat")
def assistant_chat(body: ChatRequest, current_user: dict = Depends(get_current_user)):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            # Read-only lookups; only the conversation itself is written
            cursor.execute("SET LOCAL statement_timeout = '15s'")
            result = chat(cursor, current_user, body.message.strip(),
                          str(body.conversation_id) if body.conversation_id else None)
        conn.commit()
        return result
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:  # model unreachable, timeout, bad output
        conn.rollback()
        logger.warning("Assistant failed: %s", e)
        raise HTTPException(status_code=503, detail="The assistant is unavailable right now. Please try again.")
    finally:
        conn.close()


@router.get("/conversations")
def list_conversations(current_user: dict = Depends(get_current_user)):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT conversation_id,
                       (ARRAY_AGG(content ORDER BY message_id) FILTER (WHERE sender = 'user'))[1] AS first_question,
                       COUNT(*) AS messages, MAX(created_at) AS last_at
                FROM assistant_messages
                WHERE user_role = %s AND user_id = %s
                GROUP BY conversation_id
                ORDER BY MAX(created_at) DESC
                LIMIT 20
                """,
                (current_user["role"], current_user["id"]),
            )
            return fetch_all_dicts(cursor)
    finally:
        conn.close()


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: uuid.UUID, current_user: dict = Depends(get_current_user)):
    conn = get_connection_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT sender, content, tool_calls, created_at
                FROM assistant_messages
                WHERE conversation_id = %s AND user_role = %s AND user_id = %s
                ORDER BY message_id
                """,
                (str(conversation_id), current_user["role"], current_user["id"]),
            )
            rows = fetch_all_dicts(cursor)
        if not rows:
            raise HTTPException(status_code=404, detail="Conversation not found")
        return rows
    finally:
        conn.close()
