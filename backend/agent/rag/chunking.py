"""
Split a policy document into clause-sized chunks.

Policies are written as numbered clauses ("4.2 Invoices above ..."), so a
chunk is one clause with its section heading. That keeps citations exact
("AP-POL 4.2"). Unnumbered text falls back to paragraph packing.
"""
import re
from dataclasses import dataclass

MAX_CHARS = 1200
MIN_CHARS = 80

_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")                     # markdown heading
_CLAUSE = re.compile(r"^\s*(?:§\s*)?(\d{1,2}(?:\.\d{1,2}){0,3})[.)]?\s+(.+)$")  # "4.2 Text" / "4. Text"


@dataclass
class Chunk:
    index: int
    clause_ref: str | None
    heading: str | None
    content: str


def _section_number(heading: str | None) -> str | None:
    m = re.match(r"\s*(\d{1,2})[.)]?\s", heading or "")
    return m.group(1) if m else None


def _pack(paragraphs: list[str]) -> list[str]:
    """Join paragraphs into pieces of at most MAX_CHARS."""
    pieces, current = [], ""
    for para in paragraphs:
        while len(para) > MAX_CHARS:  # very long paragraph: hard split on a space
            cut = para.rfind(" ", 0, MAX_CHARS)
            cut = cut if cut > MAX_CHARS // 2 else MAX_CHARS
            if current:
                pieces.append(current)
                current = ""
            pieces.append(para[:cut].strip())
            para = para[cut:].strip()
        if current and len(current) + len(para) + 2 > MAX_CHARS:
            pieces.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current:
        pieces.append(current)
    return pieces


def chunk_policy(text: str) -> list[Chunk]:
    heading = None
    clauses: list[tuple[str | None, str | None, list[str]]] = []  # (ref, heading, lines)

    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            if clauses and clauses[-1][2] and clauses[-1][2][-1] != "":
                clauses[-1][2].append("")
            continue
        h = _HEADING.match(line)
        if h:
            heading = h.group(1).strip()
            continue
        c = _CLAUSE.match(line)
        if c:
            ref = c.group(1)
            # "4. Payment" with no sub-number inside section 4 is a heading-like line
            clauses.append((ref, heading, [line.strip()]))
            continue
        if not clauses:
            clauses.append((None, heading, []))
        clauses[-1][2].append(line.strip())

    chunks: list[Chunk] = []
    for ref, head, lines in clauses:
        body = "\n".join(lines).strip()
        if not body:
            continue
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        for piece in _pack(paragraphs):
            # Merge tiny unnumbered fragments into the previous chunk
            if chunks and ref is None and len(piece) < MIN_CHARS and chunks[-1].clause_ref is None:
                chunks[-1].content += "\n\n" + piece
                continue
            chunks.append(Chunk(len(chunks), ref or _section_number(head), head, piece))
    return chunks


def embedding_text(chunk: Chunk, document_title: str) -> str:
    """What gets embedded: document + heading give the clause its context."""
    parts = [document_title]
    if chunk.heading:
        parts.append(chunk.heading)
    parts.append(chunk.content)
    return "\n".join(parts)
