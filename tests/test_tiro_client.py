# 모의 HTTP 응답으로 MCP 연결, 비밀값 보호, 로컬 재수집을 검증한다.
import io
import json
import secrets
import stat
from email.message import Message
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest

from lifelens.config import LifeLensConfig
from lifelens.ingest import load_tiro_json
from lifelens.pipeline import LifeLensPipeline
from lifelens.tiro_client import TiroMCPClient, TiroMCPError


@pytest.fixture
def config(tmp_path, monkeypatch):
    for name, value in [("TIRO_MCP_URL", "https://" + secrets.token_hex(8) + ".invalid"),
                        ("TIRO_MCP_ACCESS_TOKEN", secrets.token_hex()),
                        ("TIRO_WORKSPACE_GUID", secrets.token_hex(8)),
                        ("LIFELENS_DATA_DIR", str(tmp_path / "data"))]:
        monkeypatch.setenv(name, value)
    return LifeLensConfig.from_env()


def response(payload, mime="application/json"):
    stream = io.BytesIO(payload)
    stream.headers = Message()
    stream.headers["Content-Type"] = mime
    return stream


def test_import_roundtrip(config, tmp_path, monkeypatch):
    client = TiroMCPClient(config)
    guid = secrets.token_hex(12)
    note = {"noteGuid": guid, "title": "Lab", "summary": {"content": "Experiment"}}
    transcript = {"paragraphs": [{"text": "Observation"}]}
    methods = []

    def serve(request, timeout):
        assert timeout == 15 and request.full_url == config.tiro_mcp_url
        assert request.get_header("Authorization") == "Bearer " + config.tiro_mcp_access_token
        body = json.loads(request.data)
        method = body["method"]
        methods.append(method)
        assert body["jsonrpc"] == "2.0"
        if method == "initialize":
            result = {"protocolVersion": body["params"]["protocolVersion"]}
            reply = response(json.dumps(dict(jsonrpc="2.0", id=body["id"], result=result)).encode())
            reply.headers["Mcp-Session-Id"] = "test-session"
            return reply
        assert request.get_header("Mcp-session-id") == "test-session"
        assert request.get_header("Mcp-protocol-version") == "2025-06-18"
        if method == "notifications/initialized":
            assert "id" not in body
            return response(b"")
        assert method == "tools/call"
        name, args = body["params"]["name"], body["params"]["arguments"]
        if name == "list_notes":
            assert args == {"query": {"keyword": "lab"}, "pagination": {"size": 7},
                            "workspaceGuid": config.tiro_workspace_guid}
            result = {"structuredContent": {"content": [note]}}
        else:
            expected = {"noteGuid": guid}
            if name == "get_note":
                expected["include"] = ["summary"]
                data = note
            else:
                assert name == "get_note_transcript"
                data = transcript
            assert args == expected
            result = {"content": [{"type": "text", "text": json.dumps(data)}]}
        payload = json.dumps(dict(jsonrpc="2.0", id=body["id"], result=result))
        return response((": ping\n\nevent: message\ndata: " + payload + "\n\n").encode(), "text/event-stream")

    monkeypatch.setattr(client._http, "open", serve)
    assert client.list_notes("lab", 7) == [note]
    assert client.fetch_note_bundle(guid) == {"note": note, "transcript": transcript}
    folder = tmp_path / "import"
    pipe = LifeLensPipeline(LifeLensConfig(data_dir=tmp_path / "wiki-data"))
    for attempt in range(2):
        path = client.import_note_to_folder(guid, folder)
        assert path == folder / f"tiro-mcp-{guid}.json"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        record = load_tiro_json(path, folder)
        assert record.summary == "Experiment" and record.paragraphs[0].text == "Observation"
        report = pipe.ingest_folder(folder, allow_web=False, run_vl=False, refresh_autorag=False)
        assert report.transcript_paragraphs == 1 and report.errors == 0
        assert bool(report.wiki_update.diff_text) == (attempt == 0)
        if attempt:
            assert report.wiki_update.skipped_duplicates
    assert methods[:2] == ["initialize", "notifications/initialized"]
    assert methods.count("initialize") == 1


@pytest.mark.parametrize("failure", [401, 403, "timeout", "json", "id"])
def test_redacted_errors(config, monkeypatch, failure):
    client = TiroMCPClient(config)
    if isinstance(failure, int):
        transport = Mock(side_effect=HTTPError(config.tiro_mcp_url, failure, config.tiro_mcp_access_token, {}, None))
    elif failure == "timeout":
        transport = Mock(side_effect=URLError(TimeoutError(config.tiro_mcp_url)))
    else:
        raw = config.tiro_mcp_access_token if failure == "json" else '{"jsonrpc":"2.0","id":2,"result":{}}'
        transport = Mock(return_value=response(raw.encode()))
    monkeypatch.setattr(client._http, "open", transport)
    with pytest.raises(TiroMCPError) as error:
        client.list_notes()
    for value in (config.tiro_mcp_url, config.tiro_mcp_access_token, config.tiro_workspace_guid):
        assert value not in str(error.value) and value not in repr(config)
    if isinstance(failure, int):
        assert str(failure) in str(error.value)


def test_missing_config_and_read_only(config):
    with pytest.raises(TiroMCPError):
        TiroMCPClient(LifeLensConfig())
    with pytest.raises(TiroMCPError, match="허용"):
        TiroMCPClient(config)._call("update_note", {})
