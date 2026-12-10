# LifeLens

LifeLens는 세미나에서 본 슬라이드와 들은 발언을 다시 찾기 위한 개인 기록 서비스입니다. 사진 앱, 녹취 앱, 행사 홈페이지에 흩어진 자료를 세션별로 연결해, 질문에 대한 답과 그 근거를 함께 보여주는 것이 목표입니다.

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
