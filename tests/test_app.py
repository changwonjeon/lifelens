# 외부 연결 없이 수집, 인용 선택과 두 초안의 화면 상태를 검증한다.
import os
import socket
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from test_pipeline import photo, text_pdf, tiro


def test_offline_user_flow(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("QWEN_", "LIFELENS_", "AUTORAG_")):
            monkeypatch.delenv(key)
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected external connection")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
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
    click("폴더 수집 실행")
    report = app.session_state["ingest_report"]
    assert (report.photos_selected, report.transcript_paragraphs, report.pdf_pages,
            report.web_documents, report.errors) == (1, 2, 1, 1, 0)
    assert app.session_state["last_diff"]
    app.text_input(key="question").set_value("Copper")
    click("질문하기")
    result = app.session_state["qa_result"]
    citation = result.citations[0].citation_key
    click(citation)
    assert app.session_state["selected_citation_key"] == citation
    assert app.session_state["qa_result"] == result
    app.selectbox[1].select("session-04").run()
    for kind, label in [("linkedin", "링크드인 행사 후기 초안"), ("business_report", "회사 출장보고서·회의록 초안")]:
        click(label)
        draft = app.session_state["draft_result"]
        assert draft.kind == kind and draft.recommended_slides and draft.citations
        assert draft.markdown and app.session_state["qa_result"] == result
    click("폴더 수집 실행")
    assert app.session_state["last_diff"] == ""
    click("Session 04에서 발표된 내년 분기 매출 목표 수치는 얼마인가요?")
    assert app.session_state["qa_result"].abstained
    app.text_input(key="question").set_value("orbital")
    click("질문하기")
    key = app.session_state["qa_result"].citations[0].citation_key
    assert key.endswith("#pdf-p1")
    click(key)
    assert app.session_state["selected_citation_key"] == key
    assert any(item.value == "원본 SHA-256 일치" for item in app.success)
