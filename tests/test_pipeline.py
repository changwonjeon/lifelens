# 합성 원본과 공급자 대역으로 수집 비용, 위키 변경 및 인용 무결성을 검증한다.
import json
import socket
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
import yaml
from PIL import Image

from lifelens.autorag_client import SearchError, SearchResult
from lifelens.config import LifeLensConfig
from lifelens.ingest import (filter_photos_for_transcript, load_photo, load_tiro_json,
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
    assert report.photos_scanned == 9 and len(qwen.images) == report.photos_selected == 5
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
