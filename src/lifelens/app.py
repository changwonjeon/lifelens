# 세션별 수집 결과와 원본 인용, 실전 초안을 보존하는 Streamlit 화면이다.
import os
import re
from dataclasses import replace
from pathlib import Path

import streamlit as st
from PIL import Image

from lifelens.config import LifeLensConfig
from lifelens.ingest import safe_path
from lifelens.pipeline import LifeLensPipeline, model_label
from lifelens.tiro_client import TiroMCPClient, TiroMCPError

st.set_page_config(page_title="LifeLens", layout="wide")
st.title("LifeLens")
state = st.session_state
for name in ("ingest_report", "qa_result", "selected_citation_key", "draft_result", "last_diff"):
    state.setdefault(name, None)

base = LifeLensConfig.from_env()


def clean(value):
    text = str(value)
    for secret in (base.api_key, base.base_url, base.tiro_mcp_url, base.tiro_mcp_access_token, base.tiro_workspace_guid):
        if secret:
            text = text.replace(secret, "[비공개]")
    return re.sub(r"/Users/[^/\s]+(?:/[^\s)`]+)?", "[로컬 경로]", text)


def compact(path):
    return os.path.relpath(Path(path).expanduser()) if Path(path).is_absolute() else str(path)


def normalize_path(key):
    state[key] = compact(state[key])


def show_image(row, width="content"):
    try:
        if row["kind"] == "pdf":
            root = data_dir.absolute() / "cache/pdf_pages" / row["sha256"]
            path = safe_path(Path(row["page_image_path"]), root)
            caption = f"PDF {row['page_number']}쪽"
        else:
            root = Path(row["base_dir"])
            path = safe_path(root / row["locator"], root)
            caption = f"{path.name} · {row['captured_utc']}"
        with Image.open(path) as img:
            st.image(img.copy(), caption=clean(caption), width=width)
    except (OSError, ValueError):
        st.info("원본 이미지를 열 수 없습니다.")


with st.sidebar:
    st.header("수집 설정")
    input_dir = Path(st.text_input("입력 폴더", compact(base.input_dir), key="input_path",
                          on_change=normalize_path, args=("input_path",))).expanduser()
    data_dir = Path(st.text_input("데이터 폴더", compact(base.data_dir), key="data_path",
                         on_change=normalize_path, args=("data_path",))).expanduser()
    limit = st.number_input("최대 VL 이미지", 0, 100, 5)
    margin = st.slider("사진 시간창 여유 (분)", 5, 240, 5, key="time_margin_minutes")
    allow_web = st.checkbox("allow_web", False)
    run_vl = st.checkbox("run_vl", base.vision_ready())
    use_rag = st.checkbox("use_autorag", base.embedding_ready() and base.text_ready())
    config = replace(base, data_dir=data_dir)
    if state.get("pipeline_config") != config:
        state.pop("tiro_notes", None)
        state.pipeline = LifeLensPipeline(config)
        state.pipeline_config = config
        for name in ("ingest_report", "qa_result", "selected_citation_key", "draft_result", "last_diff"):
            state[name] = None
        state.chat_history = []
        state.last_ingest_trace = []
    pipe = state.pipeline
    store = pipe.wiki_store
    for label, ready in ((base.model or "deepseek-v4.1-flash", base.text_ready()),
                         (base.vl_model or "qwen3.8-flash", base.vision_ready()),
                         (base.embedding_model or "qwen3.7-text-embedding", base.embedding_ready())):
        st.badge(model_label(config, label) + (" · 설정됨" if ready else " · 미설정"))
    st.badge("Tiro MCP: 준비됨" if config.tiro_mcp_ready() else "Tiro MCP: .env 미설정 (로컬 JSON 폴백)")
    st.badge("AutoRAG Agent · " + ("색인됨" if pipe.indexed else "색인 대기" if use_rag else "비활성"))

ingest, qa, drafting = st.tabs(["수집 & 위키 Diff", "질의 & 원본 인용 (Q&A)", "실전 결과물 초안"])
with ingest:
    import_guid = None
    folder = input_dir if st.button("폴더 수집 실행") else None
    with st.expander("Tiro MCP에서 직접 불러오기"):
        if not config.tiro_mcp_ready():
            st.info(".env에 TIRO_MCP_URL과 TIRO_MCP_ACCESS_TOKEN을 설정하세요. 로컬 JSON은 입력 폴더에서 수집할 수 있습니다.")
        else:
            try:
                if st.button("Tiro 노트 목록 조회"):
                    state.pop("tiro_notes", None)
                    state.tiro_notes = TiroMCPClient(config).list_notes()
                notes = state.get("tiro_notes")
                if notes:
                    index = st.selectbox("Tiro 노트", range(len(notes)),
                                         format_func=lambda i: clean(notes[i].get("title") or f"노트 {i+1}"))
                    if st.button("선택한 노트 가져오기 & 수집"):
                        import_guid = notes[index]["noteGuid"]
                elif notes == []:
                    st.info("가져올 노트가 없습니다.")
            except TiroMCPError as exc:
                st.error(str(exc))
            except OSError:
                st.error("Tiro 노트를 저장할 폴더의 접근 권한을 확인하세요.")
    if folder is not None or import_guid is not None:
        with st.status("에이전트 수집 및 AutoRAG 색인 진행 중...", expanded=True) as status:
            try:
                if import_guid is not None:
                    status.write("Tiro MCP 노트 가져오는 중...")
                    folder = TiroMCPClient(config).import_note_to_folder(import_guid, data_dir / "tiro_imports").parent
                report = pipe.ingest_folder(folder, allow_web=allow_web, run_vl=run_vl, max_vl_images=limit,
                                            time_margin_minutes=margin, refresh_autorag=use_rag,
                                            progress_cb=status.write)
                state.ingest_report = report
                state.last_ingest_trace = (["Tiro MCP 노트 가져오기 완료"] if import_guid else []) + report.trace
                state.last_diff = report.wiki_update.diff_text
                status.update(label="수집·색인 완료", state="complete")
            except (OSError, ValueError, TiroMCPError):
                status.update(label="수집 실패", state="error")
                st.error("입력 폴더와 데이터 폴더의 접근 권한 및 수집 설정을 확인하세요.")
    elif state.last_ingest_trace:
        with st.expander("최근 수집·색인 진행 과정"):
            for line in state.last_ingest_trace:
                st.write(line)
    report = state.ingest_report
    if report:
        metrics = [("사진 선별 / 스캔", f"{report.photos_selected} / {report.photos_scanned}"),
                   ("VL 캐시 / 신규 호출", f"{report.vl_cache_hits} / {report.vl_calls}"),
                   ("Tiro 문단", report.transcript_paragraphs), ("PDF 페이지", report.pdf_pages),
                   ("웹 문서", report.web_documents), ("중복 건너뜀", report.wiki_update.skipped_duplicates),
                   ("오류", report.errors)]
        for index, (label, value) in enumerate(metrics):
            if index % 4 == 0:
                columns = st.columns(4)
            columns[index % 4].metric(label, value)
        for note in report.status_notes:
            st.caption(clean(note))
    rows = store.records()
    sessions = sorted({Path(key.split("#")[0]).stem for key in rows})
    titles = {sid: next((r["locator"] for k, r in rows.items() if
              k.startswith(f"sessions/{sid}.md#") and r["kind"] == "pdf"), sid) for sid in sessions}
    if sessions:
        sid = st.selectbox("위키 세션", sessions, format_func=lambda s: clean(titles[s]))
        prefix = f"sessions/{sid}.md"
        with st.expander("OKF v0.3 세션 Markdown"):
            st.code(clean((store.wiki_dir / prefix).read_text()), language="markdown")
        timeline = []
        for key, row in rows.items():
            if key.startswith(prefix + "#") and row["kind"] == "photo":
                para = rows.get(prefix + "#" + str(row.get("paragraph_id")), {})
                timeline.append({"사진": clean(row["locator"]), "촬영 UTC": row["captured_utc"],
                                 "Tiro 문단": para.get("uuid", "미정렬"), "시작 KST": para.get("start_kst")})
        if timeline:
            st.table(timeline)
    if state.last_diff is not None:
        st.subheader("위키 변경 Diff")
        if state.last_diff:
            st.code(clean(state.last_diff), language="diff")
        else:
            st.success("변경 없음 (멱등성 확인: 추가 0건)")

with qa:
    presets = ["발표에서는 AI가 소비자의 선택을 어떻게 바꾼다고 설명했나요?",
               "해커톤에서 자유주제는 언제까지 마감이고, 제출물과 제출 절차는 무엇인가요?",
               "이정민 대표의 행사는 어느 세션에서 몇 시에 진행되나요?",
               "이번 Qwen 컨퍼런스에 어떤 행사들이 있고, AutoRAG 관련 세션은 무엇인가요?",
               "Session 04에서 발표된 내년 분기 매출 목표 수치는 얼마인가요?"]
    submitted = None
    for question in presets:
        if st.button(question):
            state.question = question
            submitted = question
    if st.button("대화 초기화"):
        state.chat_history = []
        state.qa_result = None
        state.selected_citation_key = None

    history = state.chat_history
    conversation = st.container()
    inspector = st.container()
    typed = st.chat_input("세션 기록이나 후속 질문을 입력하세요...")
    submitted = submitted or typed
    with conversation:
        queries = [turn["query"] for turn in history]
        if submitted:
            queries.append(submitted)
        for idx, query in enumerate(queries):
            with st.chat_message("user"):
                st.write(clean(query))
            with st.chat_message("assistant"):
                if idx == len(history):
                    context = []
                    for turn in history[-2:]:
                        context.extend([{"role": "user", "content": turn["query"]},
                                        {"role": "assistant", "content": turn["result"].answer}])
                    with st.status("AutoRAG · Qwen API 실행 중...", expanded=True) as status:
                        result = pipe.ask(query, use_autorag=use_rag, history=context, progress_cb=status.write)
                        status.update(label="질의 처리 완료", state="complete", expanded=False)
                    history.append({"query": query, "result": result})
                    state.qa_result = result
                    state.selected_citation_key = None
                else:
                    result = history[idx]["result"]
                with st.expander("⚙️ 시스템 진행 과정 (AutoRAG · Qwen API)",
                                 expanded=(idx == len(queries) - 1)):
                    st.badge("AutoRAG Agent" if result.search_mode == "autorag" else "Local Fallback")
                    chat = model_label(config, config.model or "deepseek-v4.1-flash")
                    embedding = model_label(config, config.embedding_model or "qwen3.7-text-embedding")
                    st.caption(f"답변 {chat}{' (미설정)' if not config.model else ''} · "
                               f"임베딩 {embedding}{' (미설정)' if not config.embedding_model else ''} · {result.latency_sec:.2f}초")
                    for line in result.trace:
                        st.write(line)
                if result.abstained:
                    st.warning(clean(result.answer))
                else:
                    st.markdown(clean(result.answer))
                for c_idx, citation in enumerate(result.citations):
                    if st.button(citation.citation_key, key=f"cite_{idx}_{c_idx}"):
                        state.selected_citation_key = citation.citation_key
    with inspector:
        key = state.selected_citation_key
        if key:
            row = store.resolve_citation(key)
            if not row:
                st.warning("원본 무결성 확인 실패")
            else:
                prefix = key.split("#")[0] + "#"
                related = None
                if row["kind"] == "transcript":
                    related = next((k for k, r in rows.items() if k.startswith(prefix)
                                    and r.get("paragraph_id") == row["source_id"]), None)
                elif row.get("paragraph_id"):
                    related = prefix + row["paragraph_id"]
                aligned = store.resolve_citation(related) if related else None
                left, right = st.columns(2)
                with left:
                    if row["kind"] in {"photo", "pdf"}:
                        show_image(row)
                    elif aligned:
                        show_image(aligned)
                    else:
                        st.caption("연결된 슬라이드 없음")
                with right:
                    excerpt = aligned if aligned and row["kind"] == "photo" else row
                    st.success("원본 SHA-256 일치")
                    st.caption(clean(excerpt.get("url") or excerpt["locator"]))
                    if excerpt.get("uuid"):
                        st.caption(clean(f"{excerpt['uuid']} · {excerpt['start_kst']} – {excerpt['end_kst']} KST"))
                    st.info(clean(excerpt["text"]))

with drafting:
    if sessions:
        sid = st.selectbox("초안 세션", sessions, format_func=lambda s: clean(titles[s]))
        for label, kind in [("링크드인 행사 후기 초안", "linkedin"), ("회사 출장보고서·회의록 초안", "business_report")]:
            if st.button(label):
                state.draft_result = pipe.draft_output(sid, kind)
        draft = state.draft_result
        if draft and draft.session_id == sid:
            st.caption(draft.status_note)
            st.markdown(clean(draft.markdown))
            st.download_button("Markdown 다운로드", clean(draft.markdown), file_name=draft.kind + ".md")
            if draft.recommended_slides:
                columns = st.columns(len(draft.recommended_slides))
                for column, ref in zip(columns, draft.recommended_slides):
                    if row := store.resolve_citation(ref.citation_key):
                        with column:
                            show_image(row, width=220)
    else:
        st.info("폴더를 수집하면 세션별 초안을 작성할 수 있습니다.")
