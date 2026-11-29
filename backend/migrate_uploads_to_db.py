"""
One-time move of original invoice files from backend/uploads/ into the database.

Before migration 010 the untouched upload was saved on disk and only its
path was kept in invoice_original_files.original_file_location. This copies
each file into invoice_original_files.file_data (checking its SHA-256),
clears the path, and then deletes the uploads folder.

Usage (from the backend folder, after `python migrate.py`):
    python migrate_uploads_to_db.py            # move files, then delete backend/uploads
    python migrate_uploads_to_db.py --keep     # move files, keep the folder
    python migrate_uploads_to_db.py --dry-run  # only report what would happen

Safe to run more than once.
"""
import argparse
import hashlib
import shutil
from pathlib import Path

from app.db.database import get_connection_db

BASE_DIR = Path(__file__).resolve().parent
LEGACY_UPLOAD_ROOT = BASE_DIR / "uploads"

MIME_BY_SUFFIX = {
    ".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".png": "image/png", ".tif": "image/tiff", ".tiff": "image/tiff",
}


def move_files(conn, dry_run: bool = False) -> dict:
    report = {"moved": 0, "missing": [], "hash_mismatch": []}
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT original_file_id, invoice_id, original_file_location, sha256
            FROM invoice_original_files
            WHERE file_data IS NULL AND original_file_location IS NOT NULL
            ORDER BY original_file_id
            """
        )
        rows = cursor.fetchall()
        for file_id, invoice_id, location, sha256 in rows:
            path = (BASE_DIR / location).resolve()
            if not path.is_relative_to(LEGACY_UPLOAD_ROOT.resolve()) or not path.is_file():
                report["missing"].append((invoice_id, location))
                continue
            data = path.read_bytes()
            # sha256 is the hash of the upload itself; for images it was taken
            # of the image, for PDFs of the PDF. Either way it must match.
            if hashlib.sha256(data).hexdigest() != sha256:
                report["hash_mismatch"].append((invoice_id, location))
                continue
            if not dry_run:
                cursor.execute(
                    """
                    UPDATE invoice_original_files
                    SET file_data = %s, mime_type = %s, original_file_location = NULL
                    WHERE original_file_id = %s
                    """,
                    (data, MIME_BY_SUFFIX.get(path.suffix.lower(), "application/octet-stream"), file_id),
                )
            report["moved"] += 1
    if dry_run:
        conn.rollback()
    else:
        conn.commit()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", action="store_true", help="keep backend/uploads after moving")
    parser.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    args = parser.parse_args()

    conn = get_connection_db()
    try:
        report = move_files(conn, dry_run=args.dry_run)
    finally:
        conn.close()

    verb = "Would move" if args.dry_run else "Moved"
    print(f"{verb} {report['moved']} original file(s) into invoice_original_files.file_data")
    for invoice_id, location in report["missing"]:
        print(f"  ! invoice #{invoice_id}: {location} not found on disk (row left as is)")
    for invoice_id, location in report["hash_mismatch"]:
        print(f"  ! invoice #{invoice_id}: {location} does not match its stored SHA-256 (skipped)")

    problems = report["missing"] or report["hash_mismatch"]
    if args.dry_run or args.keep or not LEGACY_UPLOAD_ROOT.exists():
        return
    if problems:
        print(f"Kept {LEGACY_UPLOAD_ROOT} because some files could not be moved.")
        return
    shutil.rmtree(LEGACY_UPLOAD_ROOT)
    print(f"Deleted {LEGACY_UPLOAD_ROOT}")


if __name__ == "__main__":
    main()
