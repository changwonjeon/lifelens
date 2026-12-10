# 선택한 폴더의 사진, Tiro 전사와 웹 본문을 출처 단위로 정규화한다.
import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from PIL import Image

from .models import PhotoItem, TranscriptParagraph, TranscriptRecord, WebDocument

KST = timezone(timedelta(hours=9))
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png"}


def safe_path(path: Path, base: Path) -> Path:
    base, path = base.absolute(), path.absolute()
    relative = path.relative_to(base)
    if ".." in relative.parts or base.is_symlink():
        raise ValueError("Unsafe input path")
    current = base
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Symlinked input")
    return path


def scan_folder(input_dir: Path, max_depth: int = 2):
    root = safe_path(Path(input_dir), Path(input_dir))
    for folder, dirs, files in os.walk(root):
        directory = Path(folder)
        depth = len(directory.relative_to(root).parts)
        dirs[:] = sorted(d for d in dirs if depth < max_depth and not (directory / d).is_symlink())
        for name in sorted(files):
            path = directory / name
            if not path.is_symlink() and path.is_file():
                yield path


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def load_photo(path: Path, base_dir: Path) -> PhotoItem:
    path = safe_path(path, base_dir)
    with Image.open(path) as image:
        exif = image.getexif()
        tags = dict(exif) | exif.get_ifd(34665)
    raw, offset = tags.get(36867), tags.get(36881)
    if not raw and shutil.which("exiftool"):
        try:
            proc = subprocess.run(["exiftool", "-j", "-DateTimeOriginal", "-OffsetTimeOriginal",
                                   str(path)], capture_output=True, timeout=5, check=True)
            meta = json.loads(proc.stdout)[0]
            raw, offset = meta.get("DateTimeOriginal"), meta.get("OffsetTimeOriginal")
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass
    try:
        captured = datetime.strptime(raw, "%Y:%m:%d %H:%M:%S")
        zone = datetime.strptime(offset, "%z").tzinfo if offset else KST
        captured = captured.replace(tzinfo=zone).astimezone(UTC)
        basis, assumed = "exif", not offset
    except (ValueError, TypeError):
        captured = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        basis, assumed = "mtime", False
    digest = file_hash(path)
    return PhotoItem("slide-" + digest, "photo", digest, str(path.relative_to(base_dir.absolute())),
                     captured, basis, assumed)


def _time(value, origin=None):
    if value is None or value == "":
        return None
    if isinstance(value, (float, int)) or re.fullmatch(r"\d+(\.\d+)?", str(value)):
        return origin + timedelta(seconds=float(value)) if origin else None
    parsed = datetime.fromisoformat(value)
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=KST)).astimezone(UTC)


def load_tiro_json(path: Path, base_dir: Path) -> TranscriptRecord:
    path = safe_path(path, base_dir)
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected Tiro object")
    note, transcript = data.get("note", data), data.get("transcript", data)
    if not isinstance(transcript, dict) or not isinstance(transcript.get("paragraphs"), list):
        raise ValueError("Missing Tiro paragraphs")
    start = _time(note.get("recordingStartAt") or note.get("start_utc") or note.get("start_time"))
    end = _time(note.get("recordingEndAt") or note.get("end_utc") or note.get("end_time"))
    paragraphs = []
    for i, row in enumerate(transcript["paragraphs"]):
        text = row.get("text") or " ".join(s.get("content", "") for s in row.get("segments", []))
        if not text.strip():
            continue
        a = _time(row.get("timeFrom", row.get("start_utc", row.get("start_offset"))), start)
        b = _time(row.get("timeTo", row.get("end_utc", row.get("end_offset"))), start)
        if a and b and b < a:
            raise ValueError("Invalid paragraph interval")
        paragraphs.append(TranscriptParagraph(row.get("uuid") or f"paragraph-{i+1}", text.strip(), a, b))
    start = start or min((p.start_utc for p in paragraphs if p.start_utc), default=None)
    end = end or max((p.end_utc or p.start_utc for p in paragraphs if p.end_utc or p.start_utc), default=start)
    if start and end and end < start:
        raise ValueError("Invalid recording interval")
    identity = str(data.get("session_id") or note.get("noteGuid") or transcript.get("noteGuid")
                   or data.get("record_id") or path.stem)
    session = identity if re.fullmatch(r"[\w-]+", identity) else "session-" + fingerprint(identity)[:20]
    summary = note.get("summary", "")
    if isinstance(summary, dict):
        summary = summary.get("content", "")
    return TranscriptRecord(identity, "transcript", hashlib.sha256(raw).hexdigest(),
                            str(path.relative_to(base_dir.absolute())), session,
                            note.get("title") or transcript.get("title") or session,
                            summary, start, end, paragraphs)


def window_distance(photo, transcript):
    if transcript is None or transcript.start_utc is None:
        return 0
    end = transcript.end_utc or transcript.start_utc
    return max(0, (transcript.start_utc - photo.captured_utc).total_seconds(),
               (photo.captured_utc - end).total_seconds())


def filter_photos_for_transcript(photos, transcript, margin_minutes=5, max_photos=5):
    ranked = sorted(photos, key=lambda p: (window_distance(p, transcript), p.captured_utc, p.locator))
    return [p for p in ranked if window_distance(p, transcript) <= margin_minutes * 60][:max(0, max_photos)]


class _Body(HTMLParser):
    blocks = {"p", "div", "br", "li", "section", "article", "h1", "h2", "h3", "tr"}
    hidden = {"script", "style", "head", "noscript"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        self.depth += tag in self.hidden
        if tag in self.blocks:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.hidden:
            self.depth = max(0, self.depth - 1)
        if tag in self.blocks:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.depth:
            self.parts.append(re.sub(r"\s+", " ", data))


class _HttpsRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc != urlsplit(req.full_url).netloc:
            raise ValueError("Redirect outside approved HTTPS host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def load_web_sources(input_dir: Path, allow_network: bool = True) -> tuple[list[WebDocument], list[str]]:
    docs, errors = [], []
    root = input_dir.absolute()
    def add(locator, body, digest):
        paragraphs = [s.strip() for s in body.splitlines() if s.strip()]
        if paragraphs:
            if locator.startswith("https://"):
                digest = fingerprint("\n".join(paragraphs))
            docs.append(WebDocument("web-" + fingerprint(locator + ":" + digest), "web",
                                    digest, locator, paragraphs))

    for path in scan_folder(root):
        rel = path.relative_to(root)
        if rel.parts[0] == "web" and path.suffix.lower() in {".txt", ".md"}:
            try:
                raw = path.read_bytes()
                add(str(rel), raw.decode(), hashlib.sha256(raw).hexdigest())
            except (OSError, ValueError) as exc:
                errors.append(f"Snapshot unavailable ({type(exc).__name__})")
    urls = root / "urls.txt"
    if allow_network and urls.exists():
        try:
            lines = safe_path(urls, root).read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError) as exc:
            return docs, errors + [f"URL list unavailable ({type(exc).__name__})"]
        for url in dict.fromkeys(s.strip() for s in lines if s.strip()):
            try:
                parsed = urlsplit(url)
                if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError("Expected HTTPS URL")
                with build_opener(_HttpsRedirect()).open(url, timeout=10) as response:
                    body = response.read().decode(response.headers.get_content_charset() or "utf-8")
                    if response.headers.get_content_type() == "text/html":
                        parser = _Body()
                        parser.feed(body)
                        parser.close()
                        body = "".join(parser.parts)
                add(url, body, None)
            except (OSError, ValueError, URLError, HTTPException, LookupError, EOFError) as exc:
                errors.append(f"Web source unavailable ({type(exc).__name__})")
    return docs, errors
