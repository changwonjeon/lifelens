# 합성 자료로 설정과 검색 스트림 및 선택적 공급자 실호출을 검증한다.
import json
import os
from pathlib import Path

import httpx2 as httpx
import pytest
from PIL import Image, ImageDraw, ImageFont

from lifelens.autorag_client import AutoRAGClient, AutoRAGError, SearchError, SearchResult, parse_search
from lifelens.config import LifeLensConfig
from lifelens.qwen_client import AuthenticationFailed, QwenClient, QwenError


def test_config(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("QWEN_", "LIFELENS_")) or key == "AUTORAG_BIN":
            monkeypatch.delenv(key)
    config = LifeLensConfig.from_env()
    assert (config.input_dir, config.data_dir) == (Path("input"), Path("data"))
    assert not any((config.text_ready(), config.vision_ready(), config.embedding_ready()))
    monkeypatch.setenv("QWEN_API_KEY", "fixture-secret")
    monkeypatch.setenv("QWEN_BASE_URL", "https://fixture.invalid")
    monkeypatch.setenv("QWEN_MODEL", "test")
    config = LifeLensConfig.from_env()
    assert config.text_ready()
    assert "fixture" not in repr(config)


def test_search_stream():
    end = {"answer": "선택", "results": [{"path": "session.md"}]}
    data = ('{"type":"progress"}\n{"type":"preliminary","response":{}}\n'
            + json.dumps(end, ensure_ascii=False, indent=2)).encode()
    assert parse_search((bytes([b]) for b in data), 0) == SearchResult(**end)


@pytest.mark.parametrize("data,status", [
    (b'{"answer":"a","results":[]', 0),
    (b'{"answer":"a","results":[]}\n{', 0),
    (b'{"answer":"a","results":[]}', 1),
    (b'{"type":"preliminary","answer":"a","results":[]}', 0),
    (b'{"type":"progress"}', 0),
    (b'\xe2\x82', 0),
])
def test_invalid_stream(data, status):
    assert isinstance(parse_search([data], status), SearchError)


@pytest.mark.parametrize("status,expected,calls", [
    (401, AuthenticationFailed, 1), (400, QwenError, 1), (429, QwenError, 2), (503, QwenError, 2),
])
def test_retry_budget(status, expected, calls, monkeypatch):
    client = QwenClient(LifeLensConfig(api_key="dummy", base_url="https://fixture.invalid",
                                      model="fixture"))
    attempts = []

    def respond(request):
        attempts.append(request.method)
        return httpx.Response(status, json={"error": {"message": "private detail"}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as mock:
        monkeypatch.setattr(client.client, "_client", mock)
        with pytest.raises(expected) as error:
            client.chat_text("fixture")
    assert len(attempts) == calls
    assert "private detail" not in str(error.value)


def test_refresh_scope_and_status(tmp_path, monkeypatch):
    agent = AutoRAGClient(LifeLensConfig(api_key="fixture-secret", base_url="https://fixture.invalid/v1/",
                                         model="chat", embedding_model="vector"))
    (tmp_path / "page.md").write_text("public fixture")
    (tmp_path / "registry.json").write_text("{}")
    try:
        def incomplete(args, timeout):
            settings = (agent.root / "home/config.json").read_text()
            assert "fixture-secret" not in settings
            config = json.loads(settings)
            assert config["model"]["apiKeyEnv"] == "QWEN_API_KEY"
            assert config["minSync"]["embedder"]["baseUrl"] == "https://fixture.invalid"
            assert config["minSync"]["sparse"]["id"] == "none"
            assert config["minSync"]["autoInstall"] is False
            assert [p.name for p in agent.wiki.iterdir()] == ["page.md"]
            return b'{"ok":false,"minsync":{"ok":false}}'

        monkeypatch.setattr(agent, "_run", incomplete)
        with pytest.raises(AutoRAGError, match="MinSync"):
            agent.refresh(tmp_path)
        assert isinstance(agent.search("question"), SearchError)
        (tmp_path / "linked.md").symlink_to(tmp_path / "registry.json")
        with pytest.raises(AutoRAGError, match="Symlink"):
            agent.refresh(tmp_path)
    finally:
        agent.close()


@pytest.fixture
def live():
    if os.environ.get("LIFELENS_LIVE") != "1":
        pytest.skip("Set LIFELENS_LIVE=1 to run provider tests")
    config = LifeLensConfig.from_env()
    if not config.api_key or not config.base_url:
        pytest.skip("Qwen credentials are missing")
    return config


def test_live_text(live):
    assert live.model == "deepseek-v4.1-flash"
    assert "READY" in QwenClient(live).chat_text("Reply with exactly READY.")


def test_live_vision(live, tmp_path):
    image = Image.new("RGB", (1100, 340), "white")
    draw = ImageDraw.Draw(image)
    fonts = [Path("/System/Library/Fonts/AppleSDGothicNeo.ttc"),
             Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
             Path("C:/Windows/Fonts/malgun.ttf")]
    font = ImageFont.truetype(next(p for p in fonts if p.is_file()), 38)
    for i, line in enumerate(["Session 04: AI와 소비자 선택", "Choice Compression",
                              "• 후보 세 개를 비교한다", "• Compare three options"]):
        draw.text((24, 20 + 75 * i), line, font=font, fill="black")
    path = tmp_path / "synthetic.png"
    image.save(path)
    result = QwenClient(live).extract_slide_observation(path)
    assert result["model"] == live.vl_model
    assert "소비자 선택" in result["ocr_text"] and "Choice Compression" in result["ocr_text"]


def test_live_embedding(live):
    a, b = QwenClient(live).embed_texts(["선택", "volcano"])
    assert len(a) == len(b) > 0 and a != b


def test_live_search(live, tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "index.md").write_text('---\nokf_version: "0.3"\n---\n[Session](session.md)\n')
    (wiki / "session.md").write_text(
        "---\ntype: Session\ntitle: Synthetic session\n---\n"
        "The synthetic seminar attendance code is LANTERN-782.\n")
    agent = AutoRAGClient(live)
    try:
        agent.refresh(wiki)
        result = agent.search("What is the synthetic seminar attendance code?")
        assert isinstance(result, SearchResult), result
        assert result.results and "LANTERN-782" in result.answer
    finally:
        agent.close()
