"""Governed documents split into numbered sections, with search and section lookups.

Each document carries front matter naming its owner, source and review date, so every answer the
agent gives can say where a rule came from and who is responsible for it.
"""

from __future__ import annotations

import re
from datetime import date
from functools import cache
from pathlib import Path

import yaml
from pydantic import BaseModel

from claimhound.domain.plans import CONTEXT_DIR

DOCUMENT_FILES = {"policy_wording": "policy_wording.md", "claims_handbook": "claims_handbook.md"}
_HEADING = re.compile(r"^(#{2,3}) (\d+(?:\.\d+)?) (.+)$")
_WORD = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "which",
        "with",
        "you",
        "your",
        "our",
    ]
)


class Section(BaseModel):
    document: str
    id: str
    title: str
    text: str


class Document(BaseModel):
    name: str
    title: str
    owner: str
    source: str
    last_reviewed: date
    version: int
    sections: list[Section]

    def section(self, section_id: str) -> Section:
        for section in self.sections:
            if section.id == section_id:
                return section
        raise KeyError(f"{self.name} has no section {section_id!r}")


class SearchHit(BaseModel):
    document: str
    section: str
    title: str
    snippet: str
    score: float


def parse_document(name: str, raw: str) -> Document:
    _, front, body = raw.split("---\n", 2)
    meta = yaml.safe_load(front)
    sections: list[Section] = []
    current: tuple[str, str] | None = None
    lines: list[str] = []

    def flush() -> None:
        if current is not None:
            sections.append(
                Section(
                    document=name, id=current[0], title=current[1], text="\n".join(lines).strip()
                )
            )

    for line in body.splitlines():
        match = _HEADING.match(line)
        if match:
            flush()
            current, lines = (match.group(2), match.group(3)), []
        elif current is not None:
            lines.append(line)
    flush()
    return Document(name=name, sections=sections, **meta)


@cache
def documents(context_dir: Path = CONTEXT_DIR) -> dict[str, Document]:
    return {
        name: parse_document(name, (context_dir / filename).read_text())
        for name, filename in DOCUMENT_FILES.items()
    }


def read_section(document: str, section_id: str) -> Section:
    try:
        return documents()[document].section(section_id)
    except KeyError as missing:
        raise KeyError(f"No section {section_id!r} in {document!r}") from missing


def search(query: str, limit: int = 5) -> list[SearchHit]:
    """Rank sections by how many of the query's words they contain, weighting the title higher."""
    terms = _terms(query)
    if not terms:
        return []
    hits: list[SearchHit] = []
    for document in documents().values():
        for section in document.sections:
            title_terms, text_terms = _terms(section.title), _terms(section.text)
            score = sum(2.0 * (term in title_terms) + (term in text_terms) for term in terms)
            if score:
                hits.append(
                    SearchHit(
                        document=document.name,
                        section=section.id,
                        title=section.title,
                        snippet=_snippet(section.text, terms),
                        score=score / len(terms),
                    )
                )
    hits.sort(key=lambda hit: hit.score, reverse=True)
    return hits[:limit]


def clause_exists(clause: str) -> bool:
    return any(section.id == clause for section in documents()["policy_wording"].sections)


def _terms(text: str) -> set[str]:
    return {_stem(word) for word in _WORD.findall(text.lower()) if word not in _STOPWORDS}


def _stem(word: str) -> str:
    for suffix in ("ing", "ies", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def _snippet(text: str, terms: set[str], width: int = 240) -> str:
    flat = " ".join(text.split())
    lowered = flat.lower()
    starts = [lowered.find(term) for term in terms if term in lowered]
    start = max(0, min(starts) - 60) if starts else 0
    snippet = flat[start : start + width]
    return ("…" if start else "") + snippet + ("…" if start + width < len(flat) else "")
