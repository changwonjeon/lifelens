# LifeLens 구현 계획서

**기준 시각은 2026-12-10 13:33 KST다.** 아래 경로와 명령은 공개 저장소 루트(작업공간의 `code/`) 기준이다. 테스트 파일과 앱 엔트리는 각 단계에서 작성할 산출물이다. 우선순위는 [제품 인수 기준](PRD.md)의 FR-1~6이며 자료 형식과 예외 처리는 [기술 계약](TRD.md)을 따른다.

## M1 · 13:33–13:45 · Qwen과 AutoRAG 실호출

- **대상** — `src/lifelens/config.py`, `qwen_client.py`, `autorag_client.py`(같은 패키지), `tests/test_live.py`. 테스트는 공개 합성 이미지·텍스트와 임시 합성 위키만 사용한다. 실호출은 명시적으로 선택하며 키가 없으면 사유와 함께 건너뛴다.
- **작업** — pytest를 개발 의존성에 추가하고 잠금 파일을 갱신한다. pyproject.toml의 pytest 설정에 `pythonpath = ["src"]`를 지정한다. `.gitignore`에 기본 입력 폴더를 추가한 뒤 개인 자료를 넣는다. Node 24 이상과 Agent 2.17.2, Agent 모델 공급자 인증을 준비한다. 라이브 테스트에서 임시 홈과 workspace를 지정해 합성 페이지 하나를 색인하고 모델 기반 검색 결과를 파싱한다.
- **검증 명령** — 아래 순서로 실행한다. 마지막 명령은 로컬 설정 준비 후 실행한다.

```sh
uv add --dev pytest
uv sync --locked
git check-ignore input/sample.jpg data/wiki/index.md .env
node -p 'process.versions.node'
autorag --version
LIFELENS_LIVE=1 uv run --locked --env-file .env pytest -q -rs tests/test_live.py
```

- **완료 기준** — Qwen 텍스트 답변과 이미지 관찰, Agent refresh와 readonly search를 각각 실제 성공으로 기록한다. skip은 미검증이다. 막힌 경로는 원인과 재검증 시각을 남기고 M2에 착수한다.

## M2 · 13:45–14:20 · 수집과 타임라인

- **대상** — `src/lifelens/{models,ingest,pipeline,qwen_client}.py`, `tests/test_ingest.py`, `tests/test_alignment.py`.
- **작업** — 선택 폴더에서 JPEG·HEIC·MOV, Tiro JSON, urls.txt를 읽는다. 합성 시계와 문단 UUID를 고정해 EXIF 시간대 추정, 프레임 offset, 웹 실패, SHA-256 중복, ±60초 경계와 주제 충돌을 검증한다.
- **검증 명령** — `uv run --locked pytest -q tests/test_ingest.py tests/test_alignment.py`.
- **완료 기준** — 사진과 일치 후보 문단을 재현할 수 있고, 시간 단서가 없는 문단과 다른 세션은 정밀 재생에 섞이지 않는다. 웹 하나가 실패해도 사진과 전사 수집은 완료된다.

## M3 · 14:20–14:40 · 런타임 위키와 멱등성

- **대상** — `src/lifelens/{wiki_store,pipeline}.py`, `tests/test_wiki_store.py`.
- **작업** — 사진·전사만으로 첫 버전을 만든 뒤 웹 출처를 추가한다. 같은 입력 재수집, 충돌 출처, 깨진 출처로 인한 준비본 검증 실패와 동시 쓰기를 각각 시험한다.
- **검증 명령** — `uv run --locked pytest -q tests/test_wiki_store.py`.
- **완료 기준** — 웹 추가로 기존 페이지가 한 번 갱신된다. 재실행 전후 페이지·레지스트리·로그가 바이트 단위로 같고, 충돌은 양쪽에 출처가 남는다. 실패·재시작 후에도 마지막 유효 버전 전체를 읽는다.

## M4 · 14:40–15:12 · 검색과 인용 엔진

- **대상** — `src/lifelens/{autorag_client,pipeline,qwen_client}.py`, `tests/test_autorag.py`, `tests/test_citations.py`.
- **작업** — M1의 CLI를 활성 위키에 연결한다. 진행 이벤트, 여러 줄 최종 JSON, 중간 절단, 비정상 종료를 합성 스트림으로 시험한다. 같은 세션에 유사한 사진 두 장과 문단 두 개를 두어 잘못된 원본 매칭을 검출한다.
- **검증 명령** — `uv run --locked pytest -q tests/test_autorag.py tests/test_citations.py`. 아래 실검색은 승인된 자료와 공급자 설정을 준비하고, 각 환경변수를 같은 셸에서 적용한 뒤 실행한다.

```sh
export AUTORAG_HOME="$PWD/data/autorag-home"
export AUTORAG_SEARCH_PATHS="$PWD/data/wiki"
export AUTORAG_WORKSPACE="$PWD/data/autorag-workspace"
autorag refresh
autorag search '발표에서는 AI가 소비자의 선택을 어떻게 바꾼다고 설명했나요?' --permission-mode readonly --json
```

- **완료 기준** — 검색 결과에서 세션 페이지로, 답변의 인용 번호에서 지정한 사진 해시와 문단 UUID·구간으로 역추적된다. 미색인 버전·존재하지 않는 키·근거 없는 질문은 유보한다.

## M5 · 15:12–15:40 · Streamlit 초안 동결

- **대상** — `src/lifelens/{app,pipeline}.py`, `tests/test_app.py`. 앱 스크립트 실행을 위해 저장소의 src 디렉터리를 import 경로로 지정한다.
- **작업** — 수집, 세션 위키·타임라인, Q&A 탭을 연결한다. 자료별 진행 상태와 재수집 결과를 표시하고 인용을 펼쳤을 때 이미지와 강조 문단을 동시에 렌더링한다.
- **검증 명령** — `PYTHONPATH=src uv run --locked pytest -q tests/test_app.py`. 수동 시연은 `PYTHONPATH=src uv run --locked --env-file .env streamlit run src/lifelens/app.py`로 시작한다. 미설정 시나리오는 동일 명령에서 `--env-file .env`를 생략해 실행한다.
- **완료 기준** — 새 앱에서 대표 질문 → 인용 열기 → 정확한 사진·문단·시간 확인 → 웹 추가 → 같은 폴더 재수집까지 FR-1~6을 대조한다. **15:40에 동결**하고 미통과 항목은 버그 목록에 남긴다.

## M6 · 15:40–17:30 · 평가·버그 수정·제출

- **대상** — `src/lifelens/{pipeline,app}.py` 등 재현된 결함의 모듈, `tests/test_eval.py`, 해당 단계의 회귀 테스트. 공개 테스트에는 합성 자료만 넣는다.
- **검증 명령** — `uv run --locked pytest -q tests/test_eval.py`, `PYTHONPATH=src uv run --locked pytest -q -rs tests/`. 실측 평가는 M5 앱에서 고정 질문을 원본 검색과 위키 포함 검색에 같은 설정으로 실행하고 정확도·인용 적중·지연을 기록한다.
- **완료 기준** — **16:40**까지 버그 수정과 평가를 마치고 실측·미측정을 분리한다. **17:25**까지 3분 이내 영상을 올려 로그아웃 상태에서 재생과 원본 강조의 가독성을 확인한다. **17:30**까지 공개 저장소와 영상 링크를 제출하고 접수 확인을 보관한다. **17:40**은 최종 마감이다.

모든 구간에서 매시 **:50–다음 정각**은 휴식·발표 준비 시간이다. 예를 들어 M4는 14:50에 멈추고 15:00에 재개한다.

## 위험과 대응

| 징후 | 즉시 대응 | 재검증 |
|---|---|---|
| Qwen 설정 지연·시간 초과 | 로컬 근거 탐색을 열어 두고 상태를 표시한다. 기존 승인 캐시는 처리 시점을 붙인다. | 공개 샘플로 텍스트와 VL을 따로 재호출한다. |
| Node 24 미만 또는 CLI 누락 | 지원 Node와 지정 npm 패키지를 준비한다. 그동안 위키와 인용 UI를 합성 결과로 검증한다. | M1 실검색 통과 전 화면에 Agent 미검증을 표시한다. |
| 행사 MOV 미확보 | 실제 시연은 승인된 사진·전사·웹으로 진행하고 합성 MOV로 offset을 시험한다. | 실영상 평가는 N/A로 남긴다. |
| 429·쿼터 소진 | 중복 추론을 캐시로 줄이고 남은 질의 제한 시간 내 한 번만 재시도한다. | 제한 해제 후 단일 질문으로 확인하고 지연을 기록한다. |
