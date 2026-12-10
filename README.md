# LifeLens

LifeLens는 세미나와 회의에서 찍은 슬라이드 사진, 녹취(Tiro), 발표자료 PDF, 공식 웹 자료를 하나의 **개인 위키**로 연결해 **원본 슬라이드·발화 문단 인용 대조**와 **링크드인 후기·4단 불릿 출장보고서 초안 생성**까지 자동화하는 개인 지식 에이전트입니다.

- **🎬 2분 10초 실제 동작 데모 영상**: [Google Drive 바로 보기](https://drive.google.com/file/d/1JE0EEBLEsVy8yjaT87rUTUvTxie12OOP/view?usp=sharing)

> **시작 동기**: Mac mini의 개인 에이전트(Hermes Agent)에 Tiro MCP를 연결해 녹취를 LLM-Wiki로 정리하던 중, 스마트 안경 사진과 발표자료 PDF를 매번 수작업으로 끼워 넣어야 하는 병목을 해결하기 위해 만들었습니다. 오늘 해커톤 MVP는 로컬 폴더 수집과 `.env` 기반 읽기 전용 Tiro MCP 연동을 지원하는 단독 앱으로 검증했으며, UI와 분리된 파이프라인을 향후 개인 에이전트용 MCP 서버(`lifelens-mcp`)와 iCloud/Apple Photos 자동 수집으로 확장할 수 있도록 설계했습니다.

## 심사위원 빠른 시연 (1분 실행 가이드)

공개 저장소에 [심사용 세션 자료](samples/demo_session/)(Session 04 14문단 전사 JSON · 슬라이드/시간표 사진 4장 · 안내 PDF 3쪽 · 공식 웹 스냅샷)가 포함되어 있습니다. Python 3.12, `uv`, Poppler(`pdfinfo`, `pdftotext`, `pdftoppm`)를 준비하고 아래 순서로 실행하세요.

```sh
uv sync --locked
cp .env.example .env   # QWEN_API_KEY, QWEN_BASE_URL, QWEN_MODEL=qwen3.8-flash, QWEN_VL_MODEL=qwen3.8-flash, QWEN_EMBEDDING_MODEL=qwen3.7-text-embedding 입력
PYTHONPATH=src uv run --locked --env-file .env streamlit run src/lifelens/app.py
```

1. **Tiro MCP 키(`TIRO_MCP_*`) 없이도 바로 시연 가능**: 저장소에 포함된 `samples/demo_session`의 14문단 전사 JSON과 현장 사진·PDF·웹 스냅샷으로 전체 기능을 즉시 테스트할 수 있습니다. (입력 폴더에 `samples/demo_session`이 기본 설정되며, 사이드바 **🎯 데모 샘플 폴더 적용**으로 언제든 복원할 수 있습니다.)
2. 탭 1에서 **🚀 세션 자료 모으기 & AI 색인 실행**을 누르면 정제된 현장 슬라이드·시간표 사진 4장, 14문단 전사, PDF 3쪽, 행사 웹 스냅샷이 수집되고 행사 일정·세션 요약 카드와 AutoRAG/QWEN 진행 로그가 바로 표시됩니다.
3. 탭 2(**💬 AI 질의 · 인용 채팅**)에서 5종 예시 질문(소비자 선택 압축 · 해커톤 마감/제출물 · 이정민 대표 세션 · Qwen 컨퍼런스/AutoRAG · 무근거 유보)을 클릭해 모바일 불릿 답변과 인라인 슬라이드/PDF·발화 원문을 대조하세요.
4. 탭 3(**✍️ 후기 · 출장보고서**)에서 **링크드인 행사 후기 초안**과 **4단 불릿 출장보고서 초안**을 원클릭 생성할 수 있습니다. *(참고: Qwen API 키가 없는 환경에서는 `--env-file .env`를 생략해 로컬 발췌 모드로 기본 동작과 `PYTHONPATH=src uv run --locked pytest -q` 78개 오프라인 테스트를 확인할 수 있습니다.)*

## 🗺️ 전체 시스템 구성도

```mermaid
flowchart LR
  subgraph PRE["🗓️ Pre-event (행사 전)"]
    P1["행사 URL · 이메일 · 시간표 사진"] --> P2["Event Context Generator<br/>트랙 선택 · 충돌 감지 · 1000자 압축"]
    P2 --> P3["Tiro 사전 컨텍스트<br/>(1000자 Plain Text 복사)"]
  end

  subgraph IN["📥 입력 소스 (로컬 폴더 · Tiro MCP)"]
    I1["스마트 안경 슬라이드<br/>& 행사 시간표 사진"]
    I2["Tiro 녹취<br/>(읽기 전용 MCP / JSON)"]
    I3["발표자료 PDF<br/>(Poppler + Vision OCR)"]
    I4["공식 행사 웹<br/>(HTTPS / 스냅샷)"]
  end

  subgraph CORE["⚙️ LifeLens Core Engine"]
    C1["EXIF 시간창 필터<br/>+ qwen3.8-flash VL OCR<br/>(SHA-256 디스크 캐시)"]
    C2["개인 위키 병합 & Diff<br/>(중복 추가 0건 · 원본 해시 검증)"]
    C3["AutoRAG Agent 2.17.2<br/>MinSync 0.7.10<br/>(qwen3.7-text-embedding)"]
  end

  subgraph OUT["💻 Streamlit UI & 결과물"]
    O1["📂 자료 수집 · 노트<br/>실시간 진행 창 & 요약 카드"]
    O2["💬 멀티턴 인용 채팅<br/>모바일 불릿 + 인라인 슬라이드/PDF"]
    O3["✍️ 실전 결과물 초안<br/>개인 문체 링크드인 · 4단 출장보고서"]
  end

  I1 --> C1 --> C2
  I2 --> C2
  I3 --> C2
  I4 --> C2
  P2 -. "행사·세션 메타 연계" .-> C2
  C2 --> C3
  C2 --> O1
  C3 --> O2
  C2 --> O3
```

## 향후 해커톤 이후 로드맵 (Phase 2)

1. **클라우드 사진 폴더 연계 작업**: 현재 해커톤 MVP는 로컬 폴더 입력으로 핵심 파이프라인을 검증했으며, 이후 iCloud / Apple Photos 등 클라우드 사진 폴더를 자동 감지·증분 동기화하도록 확장합니다.
2. **MCP 서버 구현 및 개인 에이전트(Hermes Agent 등) 연계**: UI와 분리된 `LifeLensPipeline`을 독립 MCP 서버(`lifelens-mcp`)로 구현해 Mac mini의 **Hermes Agent** 등 개인 AI 에이전트가 수집·검색·후기/보고서 초안 생성을 직접 호출할 수 있도록 연계합니다.

네 번째 **🗓️ 행사 준비 (Tiro 1000자)** 탭은 행사 URL·등록 이메일·시간표에서 참석 일정을 만듭니다. 키 없이 시연하려면 다음 합성 일정을 붙여넣고 **행사 정보 분석 & 일정 생성**을 누르세요. 트랙을 선택해 확정하면 글자수를 확인하고 Tiro에 복사하거나 평문 파일로 내려받을 수 있습니다. 일정표 사진 판독에는 VL 모델 설정이 필요합니다.

```text
행사명: 예시 기술 포럼
09:00~10:00 공통 키노트
13:00~14:00 [Track A] 검색 실습 | 예시 연사(연구소) | A홀
13:00~14:00 [Track B] 문서 분석 | 예시 발표자 | B홀
```

## 사용 모델 및 에이전트 구성

| 구성 요소 | 모델 / 버전 | 용도 |
|---|---|---|
| **텍스트·멀티모달** | `qwen3.8-flash` (Alibaba Cloud MaaS OpenAI 호환) | AutoRAG Agent 검색 추론, 모바일 불릿 멀티턴 인용 답변, 링크드인·출장보고서 초안 생성, 슬라이드 이미지 OCR (1280px 리사이즈 + SHA-256 디스크 캐시) |
| **임베딩** | `qwen3.7-text-embedding` | AutoRAG MinSync 밀집 임베딩(1024차원) + BM25 하이브리드 색인 |
| **검색 에이전트** | AutoRAG Agent (`@autorag/librarian 2.17.2`, MinSync `0.7.10`) | 런타임 OKF 위키 색인(`refresh`) 및 읽기 전용 모델 검색(`search --mode local --permission-mode readonly --json`) |
| **PDF 로컬 OCR** | Poppler + macOS Vision (`VNRecognizeTextRequest`) | 이미지형 발표자료 PDF 페이지별 무료 온디바이스 OCR 및 페이지 이미지 인용 |
| **녹취 연동** | `tiro_client.py` (`.env` 기반 읽기 전용 MCP) | `list_notes` / `get_note` / `get_note_transcript` 직접 불러오기 (+ 로컬 JSON 폴백) |

## 첫 데모 시나리오

Qwen Conference Korea 2026의 Session 04가 첫 사례입니다. 참가자가 **“발표에서는 AI가 소비자의 선택을 어떻게 바꾼다고 설명했나요?”**라고 물으면, 답변에서 당시 슬라이드 사진과 해당 시각의 전사 문단을 열어 맥락을 확인할 수 있도록 개발합니다.

- **Qwen 멀티모달 API**로 Meta 안경 사진 속 슬라이드의 제목과 내용을 읽습니다.
- **LifeLens**가 촬영 시각과 발표 주제를 바탕으로 사진, Tiro 전사, 공식 웹 자료를 연결하고 각 근거의 원본 위치를 보존합니다.
- **AutoRAG Agent**가 서비스 내부에서 세션 자료를 색인하고 질문에 맞는 근거를 검색합니다.

## 현재 상태

실제 Session 04 사진 한 장의 촬영 시각을 읽고, Tiro MCP로 시간 정보가 있는 전사 14개 문단과 요약을 가져왔습니다. 공식 행사 페이지 수집과 Python 환경도 검증했습니다. 앱에서 세션 위키 변경을 확인하고, 답변의 인용을 열어 사진·전사·PDF 페이지를 검토하거나 링크드인 후기와 출장보고서 초안을 작성할 수 있습니다.

## 개발환경 재현

Build with Qwen: AutoRAG Hackathon 2026 자유 아이디어 트랙 제출 저장소입니다. Python 3.12와 uv를 사용합니다. 저장소를 클론한 뒤 루트에서 실행하세요.

```sh
uv sync --locked
uv run --locked python -c "import streamlit, openai, yaml, PIL; print('LIFELENS_ENV_OK')"
```

`LIFELENS_ENV_OK`가 출력되면 개발환경이 준비됐습니다. 이 검증은 API 키 없이 실행할 수 있습니다. Qwen 연결을 준비할 때는 `cp .env.example .env`로 로컬 설정 파일을 만들고 발급받은 키, API 주소와 모델 이름을 입력하세요.

Agent 검색에는 Node.js 24 이상과 AutoRAG CLI, PATH에 설치한 MinSync가 필요합니다. 검증한 조합은 AutoRAG 2.17.2와 MinSync 0.7.10입니다. MinSync를 한 번 설치하면 각 임시 위키가 같은 실행 파일을 사용합니다.

## 설계 문서

- [제품 요구사항](docs/PRD.md)에서 Session 04 시연 흐름과 인수 기준을 확인할 수 있습니다.
- [기술 요구사항](docs/TRD.md)은 수집·정렬·검색과 원본 인용의 데이터 계약을 설명합니다.
- [구현 계획서](docs/IMPLEMENTATION_PLAN.md)는 단계별 대상 파일, 검증 명령과 동결·제출 일정을 정리합니다.

## Streamlit 실행

```sh
PYTHONPATH=src uv run --locked streamlit run src/lifelens/app.py
```

로컬 모델 설정을 읽으려면 `uv run --locked` 뒤에 `--env-file .env`를 추가합니다. 설정 없이도 폴더 수집, 원문 발췌 답변, 인용 확인과 두 종류의 초안을 사용할 수 있습니다. 웹 스냅샷은 입력 폴더의 `web/`에 둡니다.

PDF에는 Poppler의 `pdfinfo`, `pdftotext`, `pdftoppm`이 필요합니다. macOS에서는 `brew install poppler`로 설치할 수 있습니다. 텍스트가 부족한 페이지는 Swift와 Vision으로 기기에서 판독합니다. Vision을 사용할 수 없는 환경에서는 내장 텍스트와 페이지 이미지를 보관합니다. 수집 결과와 OCR 캐시는 데이터 폴더에 저장됩니다.
