# 수집 자료와 시간 정렬, 위키 변경 및 검증된 답변의 자료형을 정의한다.
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal


@dataclass
class SourceRecord:
    source_id: str
    kind: str
    sha256: str
    locator: str


@dataclass
class PhotoItem(SourceRecord):
    captured_utc: datetime
    time_basis: str
    timezone_assumed: bool


@dataclass
class TranscriptParagraph:
    uuid: str
    text: str
    start_utc: datetime | None
    end_utc: datetime | None


@dataclass
class TranscriptRecord(SourceRecord):
    session_id: str
    title: str
    summary: str
    start_utc: datetime | None
    end_utc: datetime | None
    paragraphs: list[TranscriptParagraph]


@dataclass
class WebDocument(SourceRecord):
    paragraphs: list[str]


@dataclass
class SlideObservation:
    title: str
    ocr_text: str
    key_points: list[str]
    uncertainty: str
    model: str


@dataclass
class AlignedLink:
    photo_id: str
    session_id: str
    paragraph_id: str | None


@dataclass
class WikiUpdateReport:
    diff_text: str = ""
    pages_updated: int = 0
    sources_added: int = 0
    log_entries_added: int = 0
    skipped_duplicates: int = 0


@dataclass
class SessionSummary:
    title: str
    slides: int
    paragraphs: int
    pdf_pages: int
    slide_titles: list[str]


@dataclass
class IngestReport:
    wiki_update: WikiUpdateReport = field(default_factory=WikiUpdateReport)
    photos_scanned: int = 0
    photos_selected: int = 0
    transcript_paragraphs: int = 0
    pdf_pages: int = 0
    web_documents: int = 0
    errors: int = 0
    unsupported_count: int = 0
    vl_cache_hits: int = 0
    vl_calls: int = 0
    schedule_preview: list[str] = field(default_factory=list)
    sessions: list[SessionSummary] = field(default_factory=list)
    links: list[AlignedLink] = field(default_factory=list)
    status_notes: list[str] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)


@dataclass
class CitationRef:
    citation_key: str
    source: dict


@dataclass
class AnswerResult:
    answer: str
    abstained: bool
    citations: list[CitationRef]
    search_mode: Literal["autorag", "local_fallback", "cached"]
    latency_sec: float
    status_note: str
    trace: list[str] = field(default_factory=list)


@dataclass
class PdfPage:
    page_number: int
    text: str
    page_image_path: str
    page_image_sha256: str


@dataclass
class PdfDocument(SourceRecord):
    pages: list[PdfPage]
    vision_pages_requested: int = 0


@dataclass
class DraftResult:
    kind: str
    session_id: str
    markdown: str
    recommended_slides: list[CitationRef]
    citations: list[CitationRef]
    status_note: str
