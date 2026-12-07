from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass
class Document:
    id: str
    kind: Literal["decision", "guideline"]
    type: str | None
    area: str | None
    language: str
    title: str
    date: str | None
    source_url: str
    rechtskraft: str | None
    status: Literal["ok", "no_text"] = "ok"


@dataclass
class Section:
    doc_id: str
    ordinal: int
    kind: str
    heading: str | None
    text: str

    @property
    def id(self) -> str:
        return f"{self.doc_id}#{self.ordinal}"


@dataclass
class Hit:
    section_id: str
    doc_id: str
    title: str
    language: str
    snippet: str
    source_url: str
    score: float
    # True when no section contained all query terms and the hit matched ANY term instead.
    widened: bool = False


@dataclass
class DocHit:
    """Best section of one document for a search (see Store.search_documents)."""

    section_id: str
    doc_id: str
    title: str
    language: str
    date: str | None
    rechtskraft: str | None
    snippet: str
    source_url: str
    score: float
    widened: bool = False
