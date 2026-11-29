"""
Generate scanned / photographed versions of sample invoices (Phase 5 OCR tests).

Writes sample_data/scans/ with a manifest.json of the values each file must
yield (invoice number, total, PO number, bank account).

    s01  clean image-only PDF scan (no text layer)            -> OCR
    s02  phone photo JPG: tilted, uneven light, noise, JPEG    -> OCR
    s03  poor fax-quality copy: low dpi, binarised, specks     -> low OCR confidence
    s04  PNG of the bank-mismatch invoice                      -> OCR + vendor checks
    s05  sideways photo with an EXIF rotation tag              -> EXIF fix + OCR

Run (from the backend folder):
    python sample_data/create_scanned_samples.py
"""
import io
import json
import random
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import pymupdf  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

from sample_data.create_procurement_samples import build  # noqa: E402
from sample_data.procurement_data import SCENARIOS  # noqa: E402

SRC = Path(__file__).parent / "pdfs" / "procurement"
OUT = Path(__file__).parent / "scans"
BY_FILE = {s["file"][:3]: s for s in SCENARIOS}


def render(pdf: Path, dpi: int) -> Image.Image:
    with pymupdf.open(pdf) as doc:
        pix = doc[0].get_pixmap(dpi=dpi)
        return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")


def add_noise(img: Image.Image, amount: int, rng: random.Random) -> Image.Image:
    img = img.copy()
    draw = ImageDraw.Draw(img)
    w, h = img.size
    for _ in range(amount):
        x, y = rng.randrange(w), rng.randrange(h)
        shade = rng.randrange(0, 120)
        draw.point((x, y), fill=(shade, shade, shade))
    return img


def uneven_light(img: Image.Image) -> Image.Image:
    w, h = img.size
    gradient = Image.linear_gradient("L").resize((w, h)).point(lambda v: 255 - v // 4)
    shaded = Image.composite(img, Image.new("RGB", img.size, (170, 165, 150)), gradient)
    return shaded


def image_only_pdf(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=buf.getvalue())
    doc.set_metadata({"producer": "Canon iR-ADV C5535 scanner", "creator": "Scan"})
    data = doc.tobytes()
    doc.close()
    return data


def expected(code: str) -> dict:
    sc = BY_FILE[code]
    inv = build(sc)
    return {
        "invoice_number": sc["number"],
        "total": f"{inv['total']:.2f}",
        "po_number": sc["po"],
        "bank_account_digits": "".join(ch for ch in (sc.get("bank") or "") if ch.isdigit()) or None,
        "source_pdf": sc["file"],
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rng = random.Random(7)
    manifest = []

    # s01: clean scan, image-only PDF
    (OUT / "s01_clean_scan_abc.pdf").write_bytes(image_only_pdf(render(SRC / BY_FILE["p01"]["file"], 200)))
    manifest.append({"file": "s01_clean_scan_abc.pdf", "kind": "image-only PDF, 200 dpi", **expected("p01")})

    # s02: phone photo, tilted with uneven light and noise
    img = render(SRC / BY_FILE["p02"]["file"], 170)
    img = uneven_light(img).rotate(2.2, expand=True, fillcolor=(120, 118, 110))
    img = add_noise(img, 6000, rng).filter(ImageFilter.GaussianBlur(0.6))
    img.save(OUT / "s02_phone_photo_bright.jpg", format="JPEG", quality=60)
    manifest.append({"file": "s02_phone_photo_bright.jpg", "kind": "phone photo: 2.2 deg tilt, shading, noise, JPEG q60", **expected("p02")})

    # s03: fax-quality copy
    img = render(SRC / BY_FILE["p06"]["file"], 90).convert("L")
    img = img.point(lambda v: 0 if v < 150 else 255).convert("RGB")
    img = add_noise(img, 9000, rng).resize((img.width * 2, img.height * 2))
    (OUT / "s03_fax_copy_bright.pdf").write_bytes(image_only_pdf(img))
    manifest.append({"file": "s03_fax_copy_bright.pdf", "kind": "fax quality: 90 dpi, binarised, specks", **expected("p06")})

    # s04: PNG of the bank-mismatch invoice
    render(SRC / BY_FILE["p08"]["file"], 200).save(OUT / "s04_bank_mismatch_nimbus.png", format="PNG")
    manifest.append({"file": "s04_bank_mismatch_nimbus.png", "kind": "PNG screenshot/scan, 200 dpi", **expected("p08")})

    # s05: sideways photo with EXIF orientation 6 (rotate 90 CW to view)
    img = render(SRC / BY_FILE["p09"]["file"], 170).rotate(90, expand=True)
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x0131] = "Phone Camera 2.1"
    img.save(OUT / "s05_sideways_photo_greenleaf.jpg", format="JPEG", quality=80, exif=exif.tobytes())
    manifest.append({"file": "s05_sideways_photo_greenleaf.jpg", "kind": "photo stored sideways, EXIF orientation 6", **expected("p09")})

    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Wrote {len(manifest)} scanned samples to {OUT}")


if __name__ == "__main__":
    main()
