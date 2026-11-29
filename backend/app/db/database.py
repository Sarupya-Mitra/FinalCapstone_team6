import psycopg2
from app.core.config import settings

def get_connection_db():
    conn = psycopg2.connect(
        host = settings.DB_HOST,
        port = settings.DB_PORT,
        dbname = settings.DB_NAME,
        user = settings.DB_USER,
        password = settings.DB_PASSWORD,
    )
    return conn



def rows_to_dicts(cursor, rows) -> list[dict]:
    """Map fetched rows to dicts keyed by the cursor's column names."""
    columns = [desc[0] for desc in cursor.description]
    return [dict(zip(columns, row)) for row in rows]


def fetch_one_dict(cursor) -> dict | None:
    row = cursor.fetchone()
    return rows_to_dicts(cursor, [row])[0] if row else None


def fetch_all_dicts(cursor) -> list[dict]:
    return rows_to_dicts(cursor, cursor.fetchall())


if __name__ == "__main__":
    conn = get_connection_db()
    print("Connected to PostgreSQL")
