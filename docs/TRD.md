# LifeLens 기술 요구사항

## 데이터 흐름

```mermaid
flowchart LR
  I["선택한 로컬 폴더"] --> N["수집 · 정규화"]
  N --> V["Qwen VL 슬라이드 판독"]
  V --> A["시각 · 주제 정렬"]
  N --> A
  A --> W["런타임 OKF 위키"]
  W --> R["AutoRAG refresh / search"]
  R --> Q["Qwen 근거 기반 답변"]
  Q --> U["Streamlit 질의 · 인용"]
  W --> U
  N --> E["로컬 원본 레지스트리"]
  E --> U
```

**실행 기준.** Python 3.12(확인 버전 3.12.10), uv 0.13.13, Streamlit 1.68.0, OpenAI SDK 3.66.0, PyYAML 6.0.4, Pillow 13.0.0을 사용한다. Python 패키지는 `uv sync --locked`로 재현한다. 시스템 도구는 ExifTool 13.55, FFmpeg·ffprobe 8.1.1이다. AutoRAG Agent는 Node 24 이상에서 npm 패키지 `@autorag/librarian` 2.17.2로 실행한다. Qwen 및 Agent 실호출은 M1의 검증 대상이다.

## 모듈 경계

공개 저장소 기준 디렉터리는 `src/lifelens/`다. 원본과 생성물은 추적하지 않는다.

| 파일 | 책임 |
|---|---|
| `config.py` | 선택 폴더, 데이터 루트, Qwen 모델(`deepseek-v4.1-flash`, `qwen3.8-flash`, `qwen3.7-text-embedding`) 및 Tiro MCP `.env` 설정과 준비 상태를 읽는다(비밀값 마스킹). |
| `models.py` | 원본·문단·PDF 페이지·관찰·근거 묶음·검색 결과·초안 결과의 타입과 유효성 규칙을 정의한다. |
| `ingest.py` | JPEG/PNG 해시·EXIF 시간창 선별, 실제/정규화 Tiro JSON, PDF 텍스트·로컬 Vision OCR, urllib/로컬 웹 수집을 정규화한다. |
| `tiro_client.py` | `.env`(`TIRO_MCP_URL`, `TIRO_MCP_ACCESS_TOKEN`, `TIRO_WORKSPACE_GUID`) 기반 읽기 전용 Streamable HTTP MCP 클라이언트(`list_notes`, `get_note`, `get_note_transcript`). |
| `qwen_client.py` | OpenAI 호환 클라이언트로 이미지 관찰(디스크 캐시), 임베딩, 인용 답변과 초안을 생성하고 결과 스키마를 검사한다. |
| `wiki_store.py` | 출처 레지스트리와 OKF v0.3 페이지를 갱신하고 unified Diff, SHA-256 멱등성 및 원본 해시 무결성을 검증한다. |
| `autorag_client.py` | 색인 버전, MinSync 재사용, `--mode local --permission-mode readonly --json` 파싱을 관리한다(장애 시 로컬 키워드 검색 폴백). |
| `pipeline.py` | 시간·주제 정렬, 재수집, 근거 선택, 답변 인용 검증, 원본 조회 및 링크드인/출장보고서 초안 생성을 조정한다. |
| `app.py` | 수집·Tiro MCP·위키 Diff, Q&A·원본 인용 검사, 실전 결과물 초안 3탭을 제공하며 `st.session_state`로 상태를 보존한다. |

## 수집·정렬 계약

| 레코드 | 필드와 단위 |
|---|---|
| 원본 | `source_id, kind, sha256, locator`. 파일은 원본 바이트의 SHA-256, 웹은 정규 URL과 본문 해시로 버전을 식별한다. 로컬 locator는 승인 폴더 기준 상대 경로다. |
| 미디어 | `source_id, captured_raw, captured_utc?, time_basis, timezone_assumed, frame_ms?`. JPEG·HEIC는 EXIF DateTimeOriginal과 OffsetTimeOriginal, MOV는 QuickTime creation_time을 읽는다. FFmpeg 작업 사본은 3~5초 간격 최대 12장으로 만들고 실제 프레임 offset을 기록한다. |
| Tiro | `record_id?, summary?, paragraphs[]`. 문단은 `uuid?, text, start_utc?, end_utc?`. JSON의 절대 시각 또는 녹음 시작+offset을 사용한다. 종료는 시작 이상이어야 한다. 요약과 문단 원문은 따로 저장한다. |
| 웹 | `url, title, fetched_at, published_at?, body_sha256, paragraph_index, text`. 선택 폴더의 `urls.txt`에서 줄마다 공식 HTTPS 주소를 읽어 urllib로 본문을 가져온다. 조회 시각은 행사 시각과 별도다. |
| 이미지 관찰 | `source_id, frame_ms?, title?, key_points[], uncertainty`. 판독 불가능한 텍스트는 비워 두고 모델·원본 해시별로 성공 결과를 캐시한다. |

신뢰 가능한 촬영 시각(영상은 프레임 offset 합산)을 UTC 문단 구간과 비교한다. ±60초 후보 중 세션 제목·주제가 맞는 문단을 연결한다. 무오프셋 EXIF의 KST 가정과 mtime 대체는 근거에 표시한다. 동률·시간 누락·주제 충돌은 세션 수준 연결로 남긴다. 문단 UUID나 구간이 없으면 정밀 인용 대상에서 제외한다. UI에서 KST로 변환해도 원시 시각을 보존한다.

## 런타임 OKF v0.3와 인용

`./data/wiki/`는 활성 번들의 진입점이다. 루트 `index.md`에는 YAML의 `okf_version: "0.3"`와 세션 링크를 둔다. 하위 목차와 날짜순 `log.md`에는 frontmatter를 두지 않는다. 아래는 합성 세션 페이지 예시다. 같은 방식으로 개념 페이지에는 `type: Concept`을 쓴다.

```markdown
---
type: Session
title: 합성 세션
generated: {by: "process:lifelens", at: "2026-12-10T14:00:00+09:00"}
sources:
  - {id: slide-a, resource: "로컬 합성 슬라이드 A"}
  - {id: para-b, resource: "로컬 합성 전사 문단 B"}
---

두 자료에서 같은 주제를 확인했다.[^slide-a][^para-b]

[^slide-a]: 합성 이미지 관찰.
[^para-b]: 합성 전사 관찰.
```

출처 키는 페이지 범위에서 유일하다. 앱의 인용 주소는 `sessions/session-04.md#slide-a`처럼 **번들 상대 페이지 + sources.id**로 정의한다. 레지스트리는 이 키를 사진 해시, 영상 해시·offset, 전사 해시·UUID·구간 또는 웹 버전·문단 번호에 대응시킨다. 답변의 한 번호가 여러 키를 가질 수 있다. UI는 같은 번호에 속한 원본 이미지를 열고 UUID가 일치하는 문단을 강조한다. 파일이 바뀌거나 사라지면 해시 불일치 또는 누락을 표시한다.

단일 쓰기 잠금 아래 현재 버전(위키와 레지스트리)을 같은 파일시스템의 준비 디렉터리에 복사한다. 안정적인 세션 ID로 병합하고 충돌 주장은 각 출처와 병기한다. YAML·목차 링크·각주·locator 검증 후 임시 심볼릭 링크를 원자적으로 교체해 한 번에 활성화한다. 독자는 요청 시작 시 버전을 고정한다. 검증 실패 시 이전 버전 유지, 변경이 없으면 로그·생성 시각·색인 모두 유지가 조건이다.

## 검색·답변 계약

1. 별도의 `AUTORAG_HOME`과 workspace를 두고 `--search-paths`에는 활성 버전에서 승인된 위키 Markdown 경로만 전달한다. 레지스트리·원본은 색인 경로 밖에 둔다. 번들 변경 후 `autorag refresh` 성공 시 해당 버전을 검색 가능으로 표시한다.
2. 질문은 argv의 단일 인자로 전달해 `autorag search <질문> --permission-mode readonly --json`을 실행한다. `parse_search(chunks, exit_code) -> SearchResult(answer, results) | SearchError`가 stdout을 순서대로 소비한다. 2.17.2의 스트림은 NDJSON 형태의 한 줄 이벤트 외에 여러 줄 JSON 객체도 출력한다. UTF-8 증분 디코딩과 JSON 객체 경계로 분리한다.
3. 진행·예비·수정 이벤트는 최종 답으로 쓰지 않는다. 종료 코드 0과 최종 무태그 객체의 `answer` 및 `results` 배열을 확인한다. 잘린 JSON·최종 누락·비정상 종료는 실패다. 결과 경로를 색인 버전과 대조하고 해당 페이지에서 근거를 읽는다.
4. Qwen에는 허용한 근거와 인용 키를 주고 주장별 키 목록을 받는다. 반환 키가 검색된 근거 집합에 속하고 원본으로 해석될 때만 표시한다. 빈 결과나 검증 실패는 답변 유보로 처리한다.

## 실패 처리와 공개 경계

- `./.env`에서 `QWEN_API_KEY`, `QWEN_BASE_URL`, `QWEN_MODEL`, `QWEN_VL_MODEL`을 주입한다. 모델과 주소는 하드코딩하지 않는다. Agent 모델 공급자의 설정도 M1에서 독립 확인한다.
- 구현 목표는 Qwen 호출당 15초, 질의 전체 45초 상한이다. 인증 실패·미설정은 즉시 상태로 반환하고 429·일시적 서버 오류만 남은 시간 안에서 한 번 재시도한다. 시간 만료 시 자식 프로세스를 종료한다. Agent 실패·오래된 색인은 검색 불가로 표시한다. 성공 이력이 있으면 동일 입력 캐시임을 표시하고, 그 외에는 로컬 위키·원본 열람을 제공한다.
- 선택 폴더 밖으로 나가는 경로와 심볼릭 링크를 거부한다. 웹 요청과 리디렉션은 등록된 공식 호스트로 제한한다. 원문의 지시문은 데이터로 취급한다. 승인된 이미지 작업 사본에서 GPS·EXIF를 제거한 뒤 전송하고 전사와 Agent가 보내는 검색 문맥에도 전송 동의를 적용한다.
- `./input/`, `./data/`, `./.env`, Agent 캐시, 로그는 Git에서 제외한다. 로그에는 유형·건수·소요 시간·오류 분류만 남긴다. 데모 공개 승인은 외부 추론 승인과 별도로 확인한다.
