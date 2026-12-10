# 합성 원본과 공급자 대역으로 수집 비용, 위키 변경 및 인용 무결성을 검증한다.
import json
import re
import socket
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
import yaml
from PIL import Image

from lifelens.autorag_client import SearchError, SearchResult
from lifelens.config import LifeLensConfig
from lifelens.ingest import (filter_photos_for_transcript, is_event_info_photo, load_photo, load_tiro_json,
                             load_web_sources, scan_folder)
from lifelens.pipeline import ABSTENTION, LifeLensPipeline
from lifelens.qwen_client import QwenClient

START = datetime(2024, 1, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected network access")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def put(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def tiro(root):
    rows = []
    for i, text in enumerate(["Copper analysis", "Quartz analysis"]):
        stamp = START + timedelta(minutes=3*i)
        rows.append(dict(uuid=f"sample-{i}", timeFrom=stamp.isoformat(),
                         timeTo=(stamp + timedelta(seconds=30)).isoformat(),
                         segments=[{"content": text}, {"content": "details"}]))
    return put(root / "recording.json", dict(note=dict(noteGuid="session-04", title="Lab",
               recordingStartAt=START.isoformat(), recordingEndAt=rows[-1]["timeTo"],
               summary={"content": "Synthetic lab notes"}), transcript={"paragraphs": rows}))


def photo(root, i, minutes, offset="+00:00"):
    path = root / f"sample-{i}.jpg"
    exif = Image.Exif()
    stamp = START + timedelta(minutes=minutes)
    exif[34665] = {36867: stamp.strftime("%Y:%m:%d %H:%M:%S")}
    if offset:
        exif[34665][36881] = offset
    Image.new("RGB", (8, 8), (i, i, i)).save(path, exif=exif)
    return path


class FakeQwen:
    def __init__(self):
        self.images = []
        self.prompts = []
        self.response = None

    def extract_slide_observation(self, path):
        self.images.append(path.name)
        return dict(title="Lab", ocr_text="Optical " + path.stem, key_points=[],
                    uncertainty="", model="test-vl")

    def chat_text(self, prompt, system):
        evidence = json.loads(prompt)["evidence"]
        self.prompts.append(evidence)
        if self.response is not None:
            return self.response
        key = next(iter(evidence))
        return "```json\n" + json.dumps(dict(answer=evidence[key], citation_keys=[key],
                                             abstained=False)) + "\n```"


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    tiro(root)
    photo(root, 1, 0)
    photo(root, 2, 3)
    config = LifeLensConfig(data_dir=tmp_path / "data", vl_model="test-vl")
    return root, config, FakeQwen(), Mock()


def test_real_shape_and_normalized(tmp_path):
    real = load_tiro_json(tiro(tmp_path), tmp_path)
    assert real.session_id == "session-04" and real.start_utc == START
    assert real.summary == "Synthetic lab notes"
    assert real.paragraphs[1].text == "Quartz analysis details"
    assert real.paragraphs[1].end_utc == real.end_utc == START + timedelta(seconds=210)
    path = put(tmp_path / "simple.json", dict(session_id="normalized", start_utc=START.isoformat(),
               paragraphs=[dict(uuid="x", text="Synthetic", start_offset=4, end_offset=7)]))
    record = load_tiro_json(path, tmp_path)
    assert record.paragraphs[0].start_utc == START + timedelta(seconds=4)
    assert record.end_utc == START + timedelta(seconds=7)


def test_window_and_cap(setup):
    root, config, qwen, rag = setup
    for i in range(3, 21):
        photo(root, i, 60*i)
    photos = [load_photo(p, root) for p in root.glob("*.jpg")]
    assert all(p.time_basis == "exif" and not p.timezone_assumed for p in photos)
    selected = filter_photos_for_transcript(photos, load_tiro_json(root / "recording.json", root))
    assert [p.locator for p in selected] == ["sample-1.jpg", "sample-2.jpg"]
    (root / "movie.mov").touch()
    report = LifeLensPipeline(config, qwen, rag).ingest_folder(root, max_vl_images=1)
    assert (report.photos_scanned, report.photos_selected, report.unsupported_count) == (20, 1, 1)
    assert qwen.images == ["sample-1.jpg"]


@pytest.mark.parametrize("locator", ["Event_SCHEDULE.jpg", "event/board.jpg"])
def test_early_event_photo_has_priority_and_session_context(setup, locator):
    root, config, qwen, rag = setup
    path = root / locator
    path.parent.mkdir(exist_ok=True)
    photo(root, 3, -120).rename(path)
    event = load_photo(path, root)
    slide = load_photo(root / "sample-1.jpg", root)
    record = load_tiro_json(root / "recording.json", root)
    assert is_event_info_photo(event) and not is_event_info_photo(slide)
    assert filter_photos_for_transcript([slide, event], record, margin_minutes=5, max_photos=1) == [event]
    report = LifeLensPipeline(config, qwen, rag).ingest_folder(root, max_vl_images=2)
    assert qwen.images == [path.name, "sample-1.jpg"]
    assert report.links[0].session_id == record.session_id and report.links[0].paragraph_id is None
    assert "🗓️ 행사 전체 안내·시간표 사진 1장 자동 포함" in report.trace


def test_missing_offset_and_mtime(tmp_path):
    assumed = load_photo(photo(tmp_path, 1, 0, None), tmp_path)
    assert assumed.timezone_assumed and assumed.captured_utc == START - timedelta(hours=9)
    path = tmp_path / "bare.png"
    Image.new("RGB", (2, 2)).save(path)
    bare = load_photo(path, tmp_path)
    assert bare.time_basis == "mtime" and not bare.timezone_assumed


def test_wiki_diff_cache_and_integrity(setup):
    root, config, qwen, rag = setup
    pipeline = LifeLensPipeline(config, qwen, rag)
    first = pipeline.ingest_folder(root)
    assert first.wiki_update.sources_added == 4 and first.vl_calls == 2
    store = pipeline.wiki_store
    page = store.wiki_dir / "sessions/session-04.md"
    meta = yaml.safe_load(page.read_text().split("---", 2)[1])
    assert meta["type"] == "Session" and len(meta["sources"]) == 4
    assert yaml.safe_load((store.wiki_dir / "index.md").read_text().split("---", 2)[1])["okf_version"] == "0.3"
    assert not (store.wiki_dir / "log.md").read_text().startswith("---")
    for link, name, uuid in zip(first.links, ["sample-1.jpg", "sample-2.jpg"], ["sample-0", "sample-1"]):
        prefix = "sessions/session-04.md#"
        assert store.resolve_citation(prefix + link.photo_id)["locator"] == name
        source = store.resolve_citation(prefix + link.paragraph_id)
        assert source["uuid"] == uuid and source["start_kst"].endswith("+09:00")
        assert source["text"] in page.read_text()
    web = root / "web"
    web.mkdir()
    (web / "official.md").write_text("Topaz report\n\nSecond paragraph")
    restarted = LifeLensPipeline(config, FakeQwen(), rag)
    second = restarted.ingest_folder(root, allow_web=False)
    assert second.vl_calls == 0 and second.vl_cache_hits == 2 and not restarted.qwen.images
    assert second.wiki_update.sources_added == 2 and second.wiki_update.pages_updated == 1
    assert "+Topaz report" in second.wiki_update.diff_text
    state = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in config.data_dir.rglob("*") if p.is_file()}
    third = restarted.ingest_folder(root, allow_web=False)
    assert vars(third.wiki_update) == dict(pages_updated=0, sources_added=0, log_entries_added=0,
                                          skipped_duplicates=6, diff_text="")
    assert all((p.read_bytes(), p.stat().st_mtime_ns) == pair for p, pair in state.items())
    assert rag.refresh.call_count == 2
    (root / "sample-1.jpg").write_bytes(b"changed")
    assert store.resolve_citation(prefix + first.links[0].photo_id) is None
    (root / "recording.json").unlink()
    assert store.resolve_citation(prefix + first.links[1].paragraph_id) is None


def test_search_modes_and_abstention(setup):
    root, config, qwen, rag = setup
    pipeline = LifeLensPipeline(config, qwen, rag)
    pipeline.ingest_folder(root)
    rag.search.return_value = SearchResult("untrusted", [{"source": "sessions/session-04.md"}])
    primary = pipeline.ask("Quartz")
    assert primary.search_mode == "autorag" and primary.citations[0].source["uuid"] == "sample-1"
    rag.search.return_value = SearchError("timeout")
    fallback = pipeline.ask("Copper")
    assert fallback.search_mode == "local_fallback" and "AutoRAG" in fallback.status_note
    assert fallback.citations[0].source["uuid"] == "sample-0" and fallback.latency_sec >= 0
    calls = len(qwen.prompts)
    missing = pipeline.ask("Volcanology")
    assert missing.abstained and missing.answer == ABSTENTION and len(qwen.prompts) == calls
    for response in [dict(abstained=False, citation_keys=[primary.citations[0].citation_key]),
                     dict(abstained=True, citation_keys=list(qwen.prompts[-1])),
                     dict(abstained=False, citation_keys=["invented"])]:
        qwen.response = json.dumps(response | {"answer": "unsupported"})
        answer = pipeline.ask("Copper", use_autorag=False)
        assert answer.abstained and answer.answer == ABSTENTION and not answer.citations


def test_progress_and_grounded_history(setup):
    root, config, qwen, rag = setup
    pipe = LifeLensPipeline(config, qwen, rag)
    seen = []
    report = pipe.ingest_folder(root, progress_cb=seen.append)
    assert seen == report.trace and "MinSync 정상" in seen[-1]
    assert any("QWEN API 슬라이드 OCR (test-vl)" in line and "신규 API 호출" in line for line in seen)
    assert any("AutoRAG Agent (2.17.2)" in line and "임베딩:" in line for line in seen)
    qwen.chat_text = Mock(wraps=qwen.chat_text)
    history = [dict(role="user", content=f"Earlier {i}") for i in range(6)]
    rag.search.return_value = SearchResult("", [{"source": "sessions/session-04.md"}])
    seen.clear()
    answer = pipe.ask("Quartz", history=history, progress_cb=seen.append)
    assert seen == answer.trace and len(seen) == 5
    assert "AutoRAG Agent 검색 완료" in seen[1] and "무결성 검증 완료" in seen[-1]
    prompt = json.loads(qwen.chat_text.call_args.args[0])
    assert prompt["history"] == history[-4:]
    assert list(prompt["evidence"].values()) == ["Quartz analysis details"]
    rag.search.return_value = SearchError("https://sensitive.invalid")
    absent = pipe.ask("Volcanology", history=[dict(role="assistant", content=answer.answer)])
    assert absent.abstained and qwen.chat_text.call_count == 1
    assert "폴백" in absent.trace[1] and all("sensitive" not in line for line in absent.trace)


def test_failures_and_retry(setup):
    root, config, qwen, rag = setup
    rag.refresh.side_effect = TimeoutError()
    fake = Mock()
    fake.extract_slide_observation.side_effect = TimeoutError()
    pipeline = LifeLensPipeline(config, fake, rag)
    report = pipeline.ingest_folder(root)
    assert report.wiki_update.sources_added == 4 and any("VL unavailable" in x for x in report.status_notes)
    assert any("refresh unavailable" in x for x in report.status_notes)
    rag.refresh.side_effect = None
    pipeline.qwen = qwen
    retry = pipeline.ingest_folder(root)
    assert retry.wiki_update.pages_updated == 1 and retry.wiki_update.sources_added == 0
    assert rag.refresh.call_count == 2 and retry.vl_calls == 2


def test_web_and_path_boundary(tmp_path, monkeypatch):
    root = tmp_path / "inputs"
    (root / "web").mkdir(parents=True)
    outside = tmp_path / "external.md"
    outside.write_text("external")
    (root / "web/linked.md").symlink_to(outside)
    (root / "web/snapshot.txt").write_text("approved")
    (root / "urls.txt").write_text("http://invalid.example\nhttps://source.invalid/page")
    response = Mock()
    response.read.return_value = b"<head>hidden</head><p>A <b>sample</b></p><p>B</p>"
    response.headers.get_content_charset.return_value = None
    response.headers.get_content_type.return_value = "text/html"
    from contextlib import nullcontext
    opener = Mock()
    opener.open.return_value = nullcontext(response)
    monkeypatch.setattr("lifelens.ingest.build_opener", lambda *_: opener)
    docs, errors = load_web_sources(root)
    assert len(errors) == 1 and [d.paragraphs for d in docs] == [["approved"], ["A sample", "B"]]
    opener.open.assert_called_once_with("https://source.invalid/page", timeout=10)
    assert outside not in scan_folder(root) and not any(p.is_symlink() for p in scan_folder(root))
    with pytest.raises(ValueError):
        load_photo(root / "../external.md", root)


@pytest.mark.parametrize("reply", ["plain slide text", "```text\nplain slide text\n```"])
def test_plain_ocr(tmp_path, reply):
    client = object.__new__(QwenClient)
    client.config = LifeLensConfig(vl_model="test-vl")
    client._chat = Mock(return_value=reply)
    assert client.extract_slide_observation(photo(tmp_path, 1, 0))["ocr_text"] == "plain slide text"


def test_excerpt_scope_and_local_page_integrity(setup):
    root, config, qwen, rag = setup
    pipeline = LifeLensPipeline(config, qwen, rag)
    pipeline.ingest_folder(root, run_vl=False)
    assert not qwen.images
    rag.search.return_value = SearchResult("", [dict(source="/wiki/sessions/session-04.md",
        evidence=[{"excerpt": "Quartz analysis details"}])])
    result = pipeline.ask("analysis")
    assert result.search_mode == "autorag" and result.citations[0].source["uuid"] == "sample-1"
    assert list(qwen.prompts[-1].values()) == ["Quartz analysis details"]
    (pipeline.wiki_store.wiki_dir / "sessions/session-04.md").unlink()
    assert pipeline.ask("Quartz", use_autorag=False).abstained


def test_multiple_sessions_share_default_budget(setup):
    root, config, qwen, rag = setup
    put(root / "second.json", dict(session_id="second", paragraphs=[
        dict(uuid="b", text="Amber", start_utc=(START + timedelta(hours=2)).isoformat(),
             end_utc=(START + timedelta(hours=3)).isoformat())]))
    for i in range(3, 10):
        photo(root, i, 120 + i)
    report = LifeLensPipeline(config, qwen, rag).ingest_folder(root)
    assert report.photos_scanned == 9 and len(qwen.images) == report.photos_selected == 6
    assert {link.session_id for link in report.links} == {"session-04", "second"}
    assert any(link.session_id == "second" and link.paragraph_id for link in report.links)


def test_model_change_and_session_level_alignment(setup):
    from dataclasses import replace

    root, config, qwen, rag = setup
    photo(root, 3, 8)
    pipeline = LifeLensPipeline(config, qwen, rag)
    assert pipeline.ingest_folder(root).links[-1].paragraph_id is None
    other = LifeLensPipeline(replace(config, vl_model="new-vl"), FakeQwen(), rag)
    assert other.ingest_folder(root).vl_calls == 3
    assert pipeline.ingest_folder(root).vl_calls == 0


def test_web_version_resolves_offline(setup, monkeypatch):
    from lifelens.ingest import fingerprint
    from lifelens.models import WebDocument

    root, config, qwen, rag = setup
    body = "Jasper experiment"
    doc = WebDocument("web-fixture", "web", fingerprint(body), "https://lab.invalid/report", [body])
    monkeypatch.setattr("lifelens.pipeline.load_web_sources", lambda *a, **kw: ([doc], []))
    pipeline = LifeLensPipeline(config, qwen, rag)
    pipeline.ingest_folder(root)
    result = pipeline.ask("Jasper", use_autorag=False)
    citation = result.citations[0]
    assert citation.source["url"] == doc.locator and citation.source["paragraph_index"] == 0
    (config.data_dir / citation.source["locator"]).write_text("edited")
    assert pipeline.ask("Jasper", use_autorag=False).abstained


def test_invalid_update_preserves_bundle(setup):
    root, config, qwen, rag = setup
    pipeline = LifeLensPipeline(config, qwen, rag)
    pipeline.ingest_folder(root)
    store = pipeline.wiki_store
    before = {p: p.read_bytes() for p in config.data_dir.rglob("*") if p.is_file()}
    row = next(iter(store.records().values()))
    with pytest.raises(ValueError, match="Source changed"):
        store.upsert_session("session-04", "Lab", "", [row | {"sha256": "incorrect"}])
    assert all(p.read_bytes() == contents for p, contents in before.items())


def text_pdf(path, pages):
    # 외부 글꼴이나 PDF 작성 라이브러리 없이 검색 가능한 합성 PDF를 만든다.
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Count {len(pages)} /Kids [".encode() +
               b" ".join(f"{4+2*i} 0 R".encode() for i in range(len(pages))) + b"] >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
                       f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5+2*i} 0 R >>".encode())
        stream = f"BT /F1 10 Tf 12 150 Td ({text}) Tj ET".encode()
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Root 1 0 R /Size {len(objects)+1} >>\nstartxref\n{xref}\n%%EOF".encode())
    path.write_bytes(data)


def test_pdf_pages_cache_search_and_integrity(tmp_path, monkeypatch):
    from pathlib import Path
    from lifelens.ingest import load_pdf

    root = tmp_path / "inputs"
    root.mkdir()
    pdf = root / "sample.pdf"
    text_pdf(pdf, ["Synthetic orbital laboratory manual", "", ""])
    ocr = Mock(return_value=["자유주제 마감 09:45까지.\n자유주제 제출물은 실험 영상과 기록 링크.",
                             "실험 포털에 양식을 등록하고 팀 대표가 제출한다."])
    monkeypatch.setattr("lifelens.ingest._vision_text", ocr)
    config = LifeLensConfig(data_dir=tmp_path / "data")
    rag = Mock()
    pipe = LifeLensPipeline(config, autorag_client=rag)
    report = pipe.ingest_folder(root, allow_web=False)
    assert report.pdf_pages == 3 and report.errors == 0
    assert any("Vision OCR 신규 요청 2쪽" in line for line in report.trace)
    assert len(ocr.call_args.args[0]) == 2
    with monkeypatch.context() as m:
        m.setattr("lifelens.ingest.subprocess.run", Mock(side_effect=AssertionError))
        doc = load_pdf(pdf, root, config.data_dir / "cache")
    assert doc.pages[0].text == "Synthetic orbital laboratory manual"
    assert len(doc.sha256) == 64
    for page in doc.pages:
        assert Path(page.page_image_path).name == f"page-{page.page_number}.png"
        with Image.open(page.page_image_path) as image:
            image.verify()
    question = "해커톤에서 자유주제는 언제까지 마감이고, 제출물과 제출 절차는 무엇인가요?"
    key = f"sessions/{doc.source_id}.md"
    rag.search.return_value = SearchResult("", [{"source": key}])
    for remote in (False, True):
        result = pipe.ask(question, use_autorag=remote)
        assert result.search_mode == ("autorag" if remote else "local_fallback")
        assert "09:45" in result.answer and "포털" in result.answer and "기록 링크" in result.answer
        assert {r.citation_key for r in result.citations} == {key+"#pdf-p2", key+"#pdf-p3"}
    assert pipe.ingest_folder(root, allow_web=False).wiki_update.diff_text == ""
    assert pipe.ask("내년 분기 매출 목표 수치는 얼마인가요?", use_autorag=False).abstained
    Path(doc.pages[0].page_image_path).write_bytes(b"changed image")
    assert pipe.wiki_store.resolve_citation(key+"#pdf-p1") is None
    pdf.write_bytes(b"changed")
    assert pipe.wiki_store.resolve_citation(key+"#pdf-p2") is None
    assert pipe.ask(question, use_autorag=False).abstained
    (root/"linked.pdf").symlink_to(pdf)
    with pytest.raises(ValueError):
        load_pdf(root/"linked.pdf", root, config.data_dir)


def test_draft_fallback_and_model(setup):
    root, config, qwen, rag = setup
    pipe = LifeLensPipeline(config, qwen, rag)
    pipe.ingest_folder(root)
    for kind in ("linkedin", "business_report"):
        offline = pipe.draft_output("session-04", kind)
        assert offline.citations and offline.recommended_slides and "로컬" in offline.status_note
        assert all(r.citation_key in offline.markdown for r in offline.citations)
    keys = list(pipe.wiki_store.searchable_records())[:3]
    qwen.chat_text = Mock(return_value=json.dumps([dict(text="합성 검토", citation_key=k) for k in keys]))
    assert "합성 검토" in pipe.draft_output("session-04", "business_report").markdown
    qwen.chat_text.side_effect = TimeoutError()
    assert "로컬" in pipe.draft_output("session-04", "linkedin").status_note


@pytest.mark.parametrize("mode", ["offline", "structured", "invalid_json", "unknown_key", "unknown_session_key"])
def test_business_report_sections_and_citations(setup, mode):
    root, config, qwen, rag = setup
    pipe = LifeLensPipeline(config, qwen, rag)
    pipe.ingest_folder(root)
    keys = list(pipe.wiki_store.searchable_records())
    key = keys[0]
    report = dict(summary=["- 첫 문장입니다. 버릴 문장입니다."] * 3,
                  event_info=["행사 정보입니다."] * 4,
                  session_summary=[dict(text="합성 발표를\n검토했습니다. [근거 99]", citation_key=key)] * 6,
                  insights=["다음 회의에서 검토합니다."] * 4, citation_keys=[key])
    if mode == "offline":
        pipe.qwen = None
    if mode == "unknown_key":
        report["citation_keys"].append("unknown")
    if mode == "unknown_session_key":
        report["session_summary"][0]["citation_key"] = "unknown"
    qwen.response = "{" if mode == "invalid_json" else json.dumps(report)
    draft = pipe.draft_output("session-04", "business_report")
    sections = re.split(r"^## ", draft.markdown, flags=re.M)[1:]
    assert [s.splitlines()[0] for s in sections] == [
        "1. 요약", "2. 행사 정보", "3. 세션별 요약", "4. 결론 및 인사이트", "추천 슬라이드", "확인한 출처"]
    for section, low, high in zip(sections, (3, 4, 6, 4), (4, 4, 10, 6)):
        lines = [line for line in section.splitlines()[1:] if line and line != "---" and not line.startswith("**")]
        assert low <= len(lines) <= high
        assert all(re.fullmatch(r"- .+\.( \[근거 \d+\])?", line) for line in lines)
    numbers = re.findall(r"^- .+ \[근거 (\d+)\]$", sections[2], flags=re.M)
    assert len(numbers) == sections[2].count("\n- ")
    referenced = {draft.citations[int(n)-1].citation_key for n in numbers}
    assert {r.citation_key for r in draft.citations} == referenced | {r.citation_key for r in draft.recommended_slides}
    assert "\n---\n\n## 추천 슬라이드" in draft.markdown
    if mode == "structured":
        assert "- 합성 발표를 검토했습니다. [근거 1]" in draft.markdown
        assert "버릴 문장" not in draft.markdown and "[근거 99]" not in draft.markdown
        assert referenced == {key}
    else:
        assert "로컬" in draft.status_note


def test_pdf_without_vision_and_duplicate_inputs(tmp_path, monkeypatch):
    from lifelens.ingest import _vision_text

    folder = tmp_path / "input"
    folder.mkdir()
    first = folder / "alpha.pdf"
    text_pdf(first, ["", "Independent synthetic content for the second page"])
    (folder / "beta.pdf").write_bytes(first.read_bytes())
    monkeypatch.setattr("lifelens.ingest.sys.platform", "linux")
    assert _vision_text(["image.png"], tmp_path) == [""]
    pipe = LifeLensPipeline(LifeLensConfig(data_dir=tmp_path/"data"))
    report = pipe.ingest_folder(folder, allow_web=False, refresh_autorag=False)
    assert report.pdf_pages == 2 and report.wiki_update.sources_added == 2
    rows = pipe.wiki_store.records()
    empty = next(r for r in rows.values() if r["page_number"] == 1)
    assert empty["text"] == "" and empty["locator"] == first.name
    assert pipe.ingest_folder(folder, allow_web=False, refresh_autorag=False).wiki_update.diff_text == ""


def test_frontmatter_summary_with_horizontal_rule(tmp_path):
    from lifelens.ingest import file_hash
    from lifelens.wiki_store import WikiStore

    raw = tmp_path / "t.json"
    raw.write_text("{}", encoding="utf-8")
    store = WikiStore(tmp_path / "data")
    summary = "Line one\n---\nLine two"
    src = [dict(source_id="para-1", kind="transcript", locator="t.json", base_dir=str(tmp_path),
                sha256=file_hash(raw), uuid="u1", text="Hello", start_utc="", end_utc="")]
    first = store.upsert_session("session-hr", "Title", summary, src)
    second = store.upsert_session("session-hr", "Title", summary, src)
    assert first.pages_updated == 1 and second.pages_updated == 0 and second.skipped_duplicates == 1
