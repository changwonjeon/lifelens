# 세션별 수집 결과와 원본 인용, 실전 초안을 보존하는 Streamlit 화면이다.
import os
import re
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import streamlit as st
from PIL import Image

from lifelens.config import LifeLensConfig
from lifelens.event_context import EventContextGenerator, session_line
from lifelens.ingest import safe_path
from lifelens.pipeline import LifeLensPipeline, model_label
from lifelens.tiro_client import TiroMCPClient, TiroMCPError

st.set_page_config(page_title="LifeLens", layout="wide")
st.html("""
<style>
.stMainBlockContainer {max-width: 68rem; padding-top: 2.8rem;}
[data-testid="stSidebar"] h2, .stMain h2 {letter-spacing: -.03em;}
.stButton button, .stDownloadButton button {border-radius: .85rem;}
.st-key-prompts button {min-height: 4rem; text-align: left; justify-content: flex-start;}
.st-key-preview {padding: clamp(1rem, 3vw, 2.5rem); border-radius: 1rem;}
[data-testid="stChatMessage"] {border-radius: 1rem; padding: 1rem;}
</style>
""")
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


def visual_path(row):
    if row["kind"] == "pdf":
        root = data_dir.absolute() / "cache/pdf_pages" / row["sha256"]
        return safe_path(Path(row["page_image_path"]), root)
    root = Path(row["base_dir"])
    return safe_path(root / row["locator"], root)


def show_image(row, width="content"):
    try:
        path = visual_path(row)
        caption = f"PDF {row['page_number']}쪽" if row["kind"] == "pdf" else f"{path.name} · {row['captured_utc']}"
        with Image.open(path) as img:
            st.image(img.copy(), caption=clean(caption), width=width)
    except (OSError, ValueError):
        st.info("원본 이미지를 열 수 없습니다.")


def show_chat_previews(citations):
    seen = set()
    for citation in citations:
        if citation.source["kind"] not in {"photo", "pdf"}:
            continue
        row = store.resolve_citation(citation.citation_key)
        if not row:
            continue
        path = visual_path(row)
        if path in seen:
            continue
        try:
            with Image.open(path) as img:
                preview = img.copy()
        except (OSError, ValueError):
            continue
        if not seen:
            columns = st.columns(2)
        caption = f"📑 발표자료 · p.{row['page_number']}" if row["kind"] == "pdf" else f"📷 슬라이드 · {path.name}"
        columns[len(seen)].image(preview, caption=clean(caption), use_container_width=True)
        seen.add(path)
        if len(seen) == 2:
            break


demo_dir = Path(__file__).resolve().parents[2] / "samples/demo_session"
default_dir = demo_dir if "LIFELENS_INPUT_DIR" not in os.environ and demo_dir.is_dir() else base.input_dir
state.setdefault("input_path", compact(default_dir))


def apply_demo_folder():
    state.input_path = compact(demo_dir)


with st.sidebar:
    st.header("LifeLens")
    st.caption("세미나·회의 기록 AI 어시스턴트")
    st.subheader("폴더 설정")
    input_dir = Path(st.text_input("입력 폴더", key="input_path",
                          on_change=normalize_path, args=("input_path",))).expanduser()
    if demo_dir.is_dir():
        st.button("🎯 데모 샘플 폴더 적용", on_click=apply_demo_folder)
    data_dir = Path(st.text_input("데이터 폴더", compact(base.data_dir), key="data_path",
                         on_change=normalize_path, args=("data_path",))).expanduser()
    st.subheader("AI 엔진 설정")
    rag_configured = base.embedding_ready() and base.text_ready()
    use_rag = st.checkbox("AutoRAG Agent 사용", rag_configured, key="use_autorag")
    run_vl = st.checkbox("QWEN API 슬라이드 OCR 사용", base.vision_ready(), key="run_vl")
    allow_web = st.checkbox("공식 웹 페이지 함께 수집", False, key="allow_web")
    with st.expander("⚙️ 고급 설정"):
        margin = st.slider("녹음 전후 사진 포함 범위 (분)", 5, 240, 5, key="time_margin_minutes",
                           help="녹음 시작 전과 종료 후에 찍은 사진을 몇 분까지 포함할지 정합니다.")
        limit = st.slider("최대 슬라이드 분석 수", 1, 10, 6, key="max_vl_images")
    config = replace(base, data_dir=data_dir)
    if state.get("pipeline_config") != config:
        state.pop("tiro_notes", None)
        state.pipeline = LifeLensPipeline(config)
        state.pipeline_config = config
        state.pop("event_result", None)
        for name in ("ingest_report", "qa_result", "selected_citation_key", "draft_result", "last_diff"):
            state[name] = None
        state.chat_history = []
        state.last_ingest_trace = []
    pipe = state.pipeline
    store = pipe.wiki_store
    with st.container(border=True):
        st.caption("엔진 상태")
        qwen_ready = base.text_ready() or base.vision_ready()
        models = " · ".join(model_label(base, model) for model, ready in (
            (base.model, base.text_ready()), (base.vl_model, base.vision_ready())) if ready)
        for label, ready, detail in (
            ("QWEN API", qwen_ready, f"준비됨 ({models})" if qwen_ready else "미설정 (로컬 모드)"),
            ("AutoRAG Agent", rag_configured and use_rag,
             f"준비됨 (2.17.2 · {model_label(base, base.embedding_model)})" if rag_configured and use_rag else "로컬 폴백"),
            ("Tiro MCP", config.tiro_mcp_ready(), "준비됨" if config.tiro_mcp_ready() else "미설정 (로컬 JSON)"),
        ):
            st.markdown(f"**{label}**")
            st.badge(detail, color="green" if ready else "gray")

ingest, qa, drafting, pre_event = st.tabs(["📂 자료 수집 · 노트", "💬 AI 질의 · 인용 채팅", "✍️ 후기 · 출장보고서", "🗓️ 행사 준비 (Tiro 1000자)"])
with ingest:
    import_guid = None
    folder = input_dir if st.button("🚀 세션 자료 모으기 & AI 색인 실행", type="primary", use_container_width=True) else None
    st.caption("로컬 폴더의 사진·전사·PDF·공식 웹을 한 번에 수집해 개인 위키 정리 및 AutoRAG 색인을 실행합니다.")
    with st.expander("Tiro MCP에서 직접 불러오기"):
        if not config.tiro_mcp_ready():
            st.info("Tiro MCP 연결 전에는 입력 폴더에서 로컬 JSON 노트를 수집할 수 있습니다.")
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
                st.error(clean(exc))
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
                                            progress_cb=lambda msg: status.write(clean(msg)))
                state.ingest_report = report
                state.last_ingest_trace = (["Tiro MCP 노트 가져오기 완료"] if import_guid else []) + report.trace
                state.last_diff = report.wiki_update.diff_text
                status.update(label="수집·색인 완료", state="complete", expanded=False)
            except (OSError, ValueError, TiroMCPError):
                status.update(label="수집 실패", state="error")
                st.error("입력 폴더와 데이터 폴더의 접근 권한 및 수집 설정을 확인하세요.")
    elif state.last_ingest_trace:
        with st.expander("최근 수집·색인 진행 과정"):
            for line in state.last_ingest_trace:
                st.write(clean(line))
    report = state.ingest_report
    if report:
        st.subheader("📅 수집된 행사 일정 · 세션 요약")
        if report.schedule_preview:
            st.markdown("**행사 일정·안내 요약**")
            for line in report.schedule_preview:
                st.text("• " + clean(line))
        st.markdown("**수집된 세션 목록**")
        if not report.sessions:
            st.caption("수집된 세션이 없습니다.")
        for session in report.sessions:
            with st.container(border=True):
                st.text(clean(session.title))
                st.caption(f"슬라이드 {session.slides}장 · 전사 {session.paragraphs}문단 · PDF {session.pdf_pages}쪽")
                if session.slide_titles:
                    st.text("주요 슬라이드 · " + clean(" · ".join(session.slide_titles)))
        metrics = [("사진 선별 / 스캔", f"{report.photos_selected} / {report.photos_scanned}"),
                   ("슬라이드 분석 재사용 / 신규", f"{report.vl_cache_hits} / {report.vl_calls}"),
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
        with st.expander("정리된 세션 노트 보기"):
            st.code(clean((store.wiki_dir / prefix).read_text()), language="markdown")
        timeline = []
        for key, row in rows.items():
            if key.startswith(prefix + "#") and row["kind"] == "photo":
                para = rows.get(prefix + "#" + str(row.get("paragraph_id")), {})
                timeline.append({"사진": clean(row["locator"]), "촬영 UTC": row["captured_utc"],
                                 "Tiro 문단": clean(para.get("uuid", "미정렬")), "시작 KST": para.get("start_kst")})
        if timeline:
            st.table(timeline)
    if state.last_diff is not None:
        st.subheader("세션 노트 변경 내역")
        if state.last_diff:
            st.code(clean(state.last_diff), language="diff")
        else:
            st.success("이미 반영된 자료입니다 (중복 추가 0건)")

with qa:
    presets = ["발표에서는 AI가 소비자의 선택을 어떻게 바꾼다고 설명했나요?",
               "해커톤에서 자유주제는 언제까지 마감이고, 제출물과 제출 절차는 무엇인가요?",
               "이정민 대표의 행사는 어느 세션에서 몇 시에 진행되나요?",
               "이번 Qwen 컨퍼런스에 어떤 행사들이 있고, AutoRAG 관련 세션은 무엇인가요?",
               "Session 04에서 발표된 내년 분기 매출 목표 수치는 얼마인가요?"]
    submitted = None
    st.header("기록에서 무엇을 찾아볼까요?" if not state.chat_history else "세션 대화")
    with st.expander("예시 질문", expanded=not state.chat_history):
        with st.container(key="prompts"):
            for index, question in enumerate(presets):
                if index % 2 == 0:
                    columns = st.columns(2)
                if columns[index % 2].button(question, width="stretch"):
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
                    with st.status("AutoRAG · QWEN API 실행 중...", expanded=True) as status:
                        result = pipe.ask(query, use_autorag=use_rag, history=context, progress_cb=lambda msg: status.write(clean(msg)))
                        status.update(label="질의 처리 완료", state="complete", expanded=False)
                    history.append({"query": query, "result": result})
                    state.qa_result = result
                    state.selected_citation_key = None
                else:
                    result = history[idx]["result"]
                with st.expander("⚙️ 진행 과정 (AutoRAG · QWEN API)"):
                    st.badge("AutoRAG Agent" if result.search_mode == "autorag" else "로컬 검색")
                    chat = model_label(config, config.model or "deepseek-v4.1-flash")
                    embedding = model_label(config, config.embedding_model or "qwen3.7-text-embedding")
                    st.caption(f"답변 {chat}{' (미설정)' if not config.model else ''} · "
                               f"임베딩 {embedding}{' (미설정)' if not config.embedding_model else ''} · {result.latency_sec:.2f}초")
                    for line in result.trace:
                        st.write(clean(line))
                if result.abstained:
                    st.warning(clean(result.answer))
                else:
                    st.markdown(clean(result.answer))
                    show_chat_previews(result.citations)
                for c_idx, citation in enumerate(result.citations):
                    if st.button(clean(citation.citation_key), key=f"cite_{idx}_{c_idx}"):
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
                    st.markdown("**원본 슬라이드 · PDF**")
                    if row["kind"] in {"photo", "pdf"}:
                        show_image(row)
                    elif aligned:
                        show_image(aligned)
                    else:
                        st.caption("연결된 슬라이드 없음")
                with right:
                    st.markdown("**근거 원문**")
                    excerpt = aligned if aligned and row["kind"] == "photo" else row
                    st.success("원본 SHA-256 일치")
                    st.caption(clean(excerpt.get("url") or excerpt["locator"]))
                    if excerpt.get("uuid"):
                        st.caption(clean(f"{excerpt['uuid']} · {excerpt['start_kst']} – {excerpt['end_kst']} KST"))
                    st.info(clean(excerpt["text"]))

with drafting:
    st.header("세션 기록으로 초안 쓰기")
    if sessions:
        sid = st.selectbox("초안 세션", sessions, format_func=lambda s: clean(titles[s]))
        actions = st.columns(2)
        for column, (label, kind) in zip(actions, [("링크드인 행사 후기 초안", "linkedin"), ("회사 출장보고서·회의록 초안", "business_report")]):
            if column.button(label, width="stretch"):
                state.draft_result = pipe.draft_output(sid, kind)
        draft = state.draft_result
        if draft and draft.session_id == sid:
            with st.container(border=True, key="preview"):
                st.caption(clean(draft.status_note))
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

with pre_event:
    st.header("Tiro에 붙여넣을 행사 일정 준비")
    event_url = st.text_input("행사 URL")
    event_name = st.text_input("행사명/검색어")
    event_text = st.text_area("안내 이메일·텍스트 붙여넣기", key="event_text")
    image_path = st.text_input("일정표 이미지 경로", help="입력 폴더 안의 이미지 경로")
    upload = st.file_uploader("일정표 이미지 업로드", type=["jpg", "jpeg", "png"])
    url_only = st.checkbox("제공 URL만 사용")
    preferred = st.text_input("선호 트랙", placeholder="Track A")
    excludes = st.text_input("해커톤 등 제외 키워드", placeholder="쉼표로 구분")
    event_limit = st.selectbox("목표 글자수", [500, 1000, 1500], index=1)
    event_config = replace(config, input_dir=input_dir)
    generator = EventContextGenerator(event_config)

    def run_event(action, **kwargs):
        try:
            with TemporaryDirectory() as directory:
                generator_for_input = generator
                path = image_path
                if upload:
                    root = Path(directory)
                    path = root / ("schedule" + Path(upload.name).suffix)
                    path.write_bytes(upload.getvalue())
                    generator_for_input = EventContextGenerator(replace(event_config, input_dir=root))
                state.event_result = getattr(generator_for_input, action)(
                    **kwargs, schedule_image_path=path or None, char_limit=event_limit)
        except (ValueError, OSError) as exc:
            st.error(clean(exc))

    if st.button("행사 정보 분석 & 일정 생성"):
        run_event("generate", url=event_url.strip(), event_name=event_name, email_text=event_text,
                  preferred_tracks=preferred, exclude_keywords=excludes, url_only=url_only)
    result = state.get("event_result")
    if result:
        event = result.state
        by_id = {s.session_id: s for s in event.sessions}
        for warning in event.warnings:
            st.warning(warning)
        for source in event.sources:
            if source.type == "candidate":
                st.text(" · ".join(filter(None, [source.note, source.url])))
        if result.question:
            st.info(result.question)
        for left, right in result.conflicts:
            st.warning(f"{by_id[left].title} ↔ {by_id[right].title}")
        selected = []
        if event.sessions:
            with st.expander("트랙별 참석 세션 선택", expanded=result.needs_selection):
                for group in dict.fromkeys(s.track_id for s in event.sessions):
                    st.write(group or "공통 · 개별 세션")
                    for s in event.sessions:
                        if s.track_id == group and st.checkbox(session_line(s),
                                value=s.session_id in event.attendance.selected_session_ids,
                                key=f"pick_{event.event_id}_{event.revision}_{s.session_id}"):
                            selected.append(s.session_id)
                if st.button(f"선택 확정 & {event_limit:,}자 생성"):
                    try:
                        state.event_result = generator.apply_followup(event, selected_session_ids=selected,
                                                                      char_limit=event_limit)
                        st.rerun()
                    except (OSError, ValueError) as exc:
                        st.error(clean(exc))
            instruction = st.text_input("후속 수정 요청", placeholder="Lang2SQL로 용어 정정, 해커톤 제외, 연사 이름 + 세션 추가")
            if st.button("변경 반영"):
                run_event("apply_followup", state=event, instruction=instruction)
                if state.event_result is not result:
                    st.rerun()
        if result.text and event_limit == result.char_limit:
            st.badge(f"{len(result.text)} / {result.char_limit}자")
            st.code(result.text, language=None)
            st.download_button("참석 일정 .txt 다운로드", result.text.encode("utf-8"),
                               file_name=event.event_id + ".txt", mime="text/plain")
        elif event_limit != result.char_limit and event.sessions:
            st.caption("선택 확정 버튼을 누르면 변경한 글자수를 적용합니다.")
