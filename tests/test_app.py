# 외부 연결 없이 수집, 인용 선택과 두 초안의 화면 상태를 검증한다.
import os
import secrets
import socket
from unittest.mock import Mock
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from test_pipeline import photo, text_pdf, tiro


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("QWEN_", "LIFELENS_", "AUTORAG_", "TIRO_")):
            monkeypatch.delenv(key)
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected external connection")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def test_offline_user_flow(tmp_path, monkeypatch):
    root = tmp_path / "inputs"
    (root / "web").mkdir(parents=True)
    (root / "web/demo.md").write_text("Synthetic geode summary")
    tiro(root)
    photo(root, 1, 0)
    text_pdf(root / "manual.pdf", ["Synthetic orbital laboratory manual"])
    monkeypatch.setenv("LIFELENS_INPUT_DIR", str(root))
    monkeypatch.setenv("LIFELENS_DATA_DIR", str(tmp_path / "data"))
    app = AppTest.from_file(str(Path(__file__).parents[1] / "src/lifelens/app.py")).run()
    def click(label):
        next(button for button in app.button if button.label == label).click().run()
        assert not app.exception
    assert not app.exception
    assert any(item.label == "Tiro MCP에서 직접 불러오기" for item in app.expander)
    assert any("로컬 JSON" in item.value for item in app.info)
    assert [tab.label for tab in app.tabs[:3]] == ["📂 자료 수집 · 노트", "💬 AI 질의 · 인용 채팅", "✍️ 후기 · 출장보고서"]
    assert [box.label for box in app.sidebar.checkbox] == ["AutoRAG Agent 사용", "QWEN API 슬라이드 OCR 사용", "공식 웹 페이지 함께 수집"]
    assert app.slider(key="max_vl_images").max == 10
    assert app.slider(key="max_vl_images").value == 6
    assert app.slider(key="time_margin_minutes").value == 5
    for question in ["발표에서는 AI가 소비자의 선택을 어떻게 바꾼다고 설명했나요?",
                     "해커톤에서 자유주제는 언제까지 마감이고, 제출물과 제출 절차는 무엇인가요?",
                     "이정민 대표의 행사는 어느 세션에서 몇 시에 진행되나요?",
                     "이번 Qwen 컨퍼런스에 어떤 행사들이 있고, AutoRAG 관련 세션은 무엇인가요?"]:
        click(question)
        assert app.session_state["question"] == question
    photo(root, 2, -100)
    app.slider(key="time_margin_minutes").set_value(120)
    click("🚀 세션 자료 모으기 & AI 색인 실행")
    report = app.session_state["ingest_report"]
    assert (report.photos_selected, report.transcript_paragraphs, report.pdf_pages,
            report.web_documents, report.errors) == (2, 2, 1, 1, 0)
    assert app.session_state["last_diff"]
    assert app.session_state["last_ingest_trace"] == report.trace
    app.chat_input[0].set_value("Copper").run()
    assert not app.exception
    history = list(app.session_state["chat_history"])
    assert len(history) == 5 and history[-1]["query"] == "Copper"
    assert len(app.chat_message) == 2 * len(history)
    assert sum(e.label == "⚙️ 진행 과정 (AutoRAG · QWEN API)" for e in app.expander) == len(history)
    assert any(m.value == history[-1]["result"].trace[-1] for m in app.markdown)
    assert any(m.value == report.trace[-1] for m in app.markdown)
    result = app.session_state["qa_result"]
    citation = result.citations[0].citation_key
    click(citation)
    assert app.session_state["selected_citation_key"] == citation
    assert app.session_state["qa_result"] == result
    assert app.session_state["chat_history"] == history
    app.selectbox[1].select("session-04").run()
    for kind, label in [("linkedin", "링크드인 행사 후기 초안"), ("business_report", "회사 출장보고서·회의록 초안")]:
        click(label)
        draft = app.session_state["draft_result"]
        assert draft.kind == kind and draft.recommended_slides and draft.citations
        assert draft.markdown and app.session_state["qa_result"] == result
    click("🚀 세션 자료 모으기 & AI 색인 실행")
    assert app.session_state["last_diff"] == ""
    click("Session 04에서 발표된 내년 분기 매출 목표 수치는 얼마인가요?")
    assert app.session_state["qa_result"].abstained
    app.chat_input[0].set_value("orbital").run()
    key = app.session_state["qa_result"].citations[0].citation_key
    assert key.endswith("#pdf-p1")
    click(key)
    assert app.session_state["selected_citation_key"] == key
    assert any(item.value == "원본 SHA-256 일치" for item in app.success)
    app.button(key="cite_4_0").click().run()
    assert app.session_state["selected_citation_key"] == citation and len(app.chat_message) == 14
    app.chat_input[0].set_value("Photo at").run()
    assert not app.exception
    assert {img.captions[0] for img in app.chat_message[-1].image} == {
        "📷 슬라이드 · sample-1.jpg", "📷 슬라이드 · sample-2.jpg"}
    (root / "sample-2.jpg").write_bytes(b"changed")
    app.run()
    assert not app.exception
    assert [img.captions for img in app.chat_message[-1].image] == [["📷 슬라이드 · sample-1.jpg"], ["📑 발표자료 · p.1"]]
    click("대화 초기화")
    assert not app.chat_message and app.session_state["chat_history"] == []
    assert app.session_state["selected_citation_key"] is None and app.session_state["qa_result"] is None


def test_configured_import(tmp_path, monkeypatch):
    guid = secrets.token_hex(8)
    notes = [{"noteGuid": guid, "title": "Lab"}]
    client = Mock()
    client.list_notes.return_value = notes

    def save(selected, folder):
        assert selected == guid and folder.resolve() == tmp_path / "tiro_imports"
        folder.mkdir(parents=True)
        return tiro(folder)

    client.import_note_to_folder.side_effect = save
    monkeypatch.setattr("lifelens.tiro_client.TiroMCPClient", lambda config: client)
    monkeypatch.setenv("TIRO_MCP_URL", "https://" + guid + ".invalid")
    monkeypatch.setenv("TIRO_MCP_ACCESS_TOKEN", secrets.token_hex())
    monkeypatch.setenv("LIFELENS_DATA_DIR", str(tmp_path))
    app = AppTest.from_file(str(Path(__file__).parents[1] / "src/lifelens/app.py")).run()
    next(b for b in app.button if b.label == "Tiro 노트 목록 조회").click().run()
    assert app.session_state["tiro_notes"] == notes
    assert next(s for s in app.selectbox if s.label == "Tiro 노트").options == ["Lab"]
    next(b for b in app.button if b.label == "선택한 노트 가져오기 & 수집").click().run()
    assert not app.exception and app.session_state["ingest_report"].transcript_paragraphs == 2
    client.list_notes.assert_called_once_with()


def test_bundled_demo_session(tmp_path, monkeypatch):
    repo = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(repo)
    monkeypatch.setenv("LIFELENS_DATA_DIR", str(tmp_path / "data"))
    app = AppTest.from_file(str(repo / "src/lifelens/app.py")).run()

    def click(label):
        next(button for button in app.button if button.label == label).click().run()
        assert not app.exception

    assert app.text_input(key="input_path").value == "samples/demo_session"
    app.text_input(key="input_path").set_value("input").run()
    click("🎯 데모 샘플 폴더 적용")
    assert app.text_input(key="input_path").value == "samples/demo_session"
    click("🚀 세션 자료 모으기 & AI 색인 실행")
    report = app.session_state["ingest_report"]
    assert (report.photos_selected, report.transcript_paragraphs, report.pdf_pages,
            report.web_documents, report.errors, report.vl_calls) == (4, 14, 3, 1, 0, 0)
    assert any("📅 수집된 행사 일정 · 세션 요약" == h.value for h in app.tabs[0].subheader)
    assert any("14:55" in t.value for t in app.tabs[0].text)
    assert any("슬라이드 3장 · 전사 14문단 · PDF 0쪽" == c.value for c in app.tabs[0].caption)
    assert all(link.paragraph_id for link in report.links[1:3])
    assert report.links[-1].session_id == "demo-afternoon" and not report.links[-1].paragraph_id
    store = app.session_state["pipeline"].wiki_store

    assert [Path(store.resolve_citation(f"sessions/{link.session_id}.md#{link.photo_id}")["locator"]).name
            for link in report.links] == ["slide_03_event_schedule.jpg", "slide_01_choice_compression.jpg",
                                           "slide_02_trust_delegation.jpg", "slide_04_afternoon_session.jpg"]

    click("발표에서는 AI가 소비자의 선택을 어떻게 바꾼다고 설명했나요?")
    choice = app.session_state["qa_result"]
    assert all(fact in choice.answer for fact in ("수천 개", "다섯 개", "선택", "AI"))
    assert any(ref.source["kind"] == "transcript" for ref in choice.citations)
    click("해커톤에서 자유주제는 언제까지 마감이고, 제출물과 제출 절차는 무엇인가요?")
    submission = app.session_state["qa_result"]
    assert all(fact in submission.answer for fact in ("17:40", "팀 대표", "구글 폼", "1회", "GitHub", "3분 이하 YouTube"))
    assert {2, 3} <= {ref.source["page_number"] for ref in submission.citations if ref.source["kind"] == "pdf"}
    previews = app.chat_message[-1].image
    assert {img.captions[0] for img in previews} == {"📑 발표자료 · p.2", "📑 발표자료 · p.3"}
    assert len(previews) == 2
    click("이정민 대표의 행사는 어느 세션에서 몇 시에 진행되나요?")
    speaker = app.session_state["qa_result"]
    assert all(fact in speaker.answer for fact in ("이정민", "Track B", "14:55", "15:00", "Track A", "15:45"))
    click("이번 Qwen 컨퍼런스에 어떤 행사들이 있고, AutoRAG 관련 세션은 무엇인가요?")
    program = app.session_state["qa_result"]
    assert all(fact in program.answer for fact in ("AI Model", "AX & Agent", "AutoRAG Hackathon", "AutoRAG Agent 소개", "이경록"))
    for result in (speaker, program):
        assert any(ref.source["kind"] == "web" for ref in result.citations)
    for result in (choice, submission, speaker, program):
        assert not result.abstained
        assert all(store.resolve_citation(ref.citation_key) == ref.source for ref in result.citations)

    app.chat_input[0].set_value("Session 04 발표에서 강조된 핵심 변화 사례나 키워드는 무엇인가요?").run()
    change_case = app.session_state["qa_result"]
    assert not change_case.abstained and any(ref.source["kind"] == "transcript" for ref in change_case.citations)

    app.chat_input[0].set_value("Session 04에서 발표된 내년 분기 매출 목표 수치는 얼마인가요?").run()
    result = app.session_state["qa_result"]
    assert result.abstained and not result.citations

    next(box for box in app.selectbox if box.label == "초안 세션").select("demo-session-04").run()
    for kind, label in (("linkedin", "링크드인 행사 후기 초안"), ("business_report", "회사 출장보고서·회의록 초안")):
        click(label)
        draft = app.session_state["draft_result"]
        assert draft.kind == kind and draft.markdown and draft.citations and draft.recommended_slides
    for section in ("1. 요약", "2. 행사 정보", "3. 세션별 요약", "4. 결론 및 인사이트"):
        assert f"## {section}" in draft.markdown


def test_pre_event_preview_and_export(tmp_path, monkeypatch):
    download = Mock(wraps=st.download_button)
    monkeypatch.setattr(st, "download_button", download)
    monkeypatch.setenv("LIFELENS_DATA_DIR", str(tmp_path))
    app = AppTest.from_file(str(Path(__file__).parents[1] / "src/lifelens/app.py")).run()
    assert app.tabs[3].label == "🗓️ 행사 준비 (Tiro 1000자)"
    app.text_area(key="event_text").set_value("행사명: 합성 행사\n10:00~11:00 실습")
    next(b for b in app.button if b.label == "행사 정보 분석 & 일정 생성").click().run()
    assert not app.exception
    result = app.session_state["event_result"]
    assert app.tabs[3].code[0].value == result.text and "10:00~11:00 | 실습" in result.text
    assert app.tabs[3].get("download_button")[0].label == "참석 일정 .txt 다운로드"
    assert download.call_args.args[1] == result.text.encode("utf-8")
    assert download.call_args.kwargs["file_name"].endswith(".txt")
    app.text_area(key="event_text").set_value("13:00~14:00 [Track A] 실습 A\n13:00~14:00 [Track B] 실습 B")
    next(b for b in app.button if b.label == "행사 정보 분석 & 일정 생성").click().run()
    assert not app.tabs[3].code and not app.tabs[3].get("download_button")
    next(box for box in app.checkbox if "실습 B" in box.label).check()
    next(b for b in app.button if b.label == "선택 확정 & 1,000자 생성").click().run()
    assert not app.exception and "실습 B" in app.tabs[3].code[0].value
    assert "실습 A" not in app.tabs[3].code[0].value
