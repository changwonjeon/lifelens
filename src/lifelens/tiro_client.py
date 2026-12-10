# 읽기 전용 MCP 세션으로 Tiro 노트를 조회하고 로컬 수집용 JSON을 저장한다.
import json
import re
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import LifeLensConfig
from .storage import write_atomic


class TiroMCPError(Exception):
    """사용자에게 표시할 수 있는 Tiro 연결 및 응답 오류."""


_INVALID = "Tiro MCP 응답 형식이 올바르지 않습니다."
_VERSION = "2025-06-18"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _messages(response):
    mime = response.headers.get_content_type()
    if mime == "application/json":
        yield json.load(response)
    elif mime == "text/event-stream":
        lines = []
        for line in response:
            line = line.decode("utf-8").rstrip("\r\n")
            if line.startswith("data:"):
                lines.append(line[5:].lstrip(" "))
            elif not line and lines:
                yield json.loads("\n".join(lines))
                lines.clear()
        if lines:
            yield json.loads("\n".join(lines))
    else:
        raise TiroMCPError(_INVALID)


class TiroMCPClient:
    def __init__(self, config: LifeLensConfig):
        if not config.tiro_mcp_ready():
            raise TiroMCPError(".env에 Tiro MCP 연결 설정이 필요합니다.")
        self._config = config
        self._http = build_opener(_NoRedirect())
        self._session = None
        self._ready = False
        self._id = 0

    def _post(self, method, params=None, *, notification=False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notification:
            self._id += 1
            body["id"] = self._id
        headers = {"Authorization": "Bearer " + self._config.tiro_mcp_access_token,
                   "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if method != "initialize":
            headers["MCP-Protocol-Version"] = _VERSION
            if self._session:
                headers["Mcp-Session-Id"] = self._session
        try:
            request = Request(self._config.tiro_mcp_url, json.dumps(body).encode(), headers)
            with self._http.open(request, timeout=15) as response:
                if notification:
                    return
                for message in _messages(response):
                    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                        raise TiroMCPError(_INVALID)
                    if "method" in message and "id" not in message:
                        continue
                    if message.get("id") != self._id:
                        raise TiroMCPError(_INVALID)
                    if "error" in message:
                        raise TiroMCPError("Tiro MCP 요청이 거부되었습니다.")
                    if not isinstance(message.get("result"), dict):
                        raise TiroMCPError(_INVALID)
                    if method == "initialize":
                        self._session = response.headers.get("Mcp-Session-Id")
                    return message["result"]
                raise TiroMCPError(_INVALID)
        except HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                raise TiroMCPError(f"Tiro MCP 인증 또는 권한 오류 (HTTP {exc.code}).") from None
            raise TiroMCPError(f"Tiro MCP HTTP 오류 ({exc.code}).") from None
        except (TimeoutError, URLError) as exc:
            if isinstance(exc, TimeoutError) or isinstance(exc.reason, TimeoutError):
                raise TiroMCPError("Tiro MCP 응답 시간 초과 (15초).") from None
            raise TiroMCPError("Tiro MCP에 연결할 수 없습니다.") from None
        except (OSError, ValueError, HTTPException):
            raise TiroMCPError(_INVALID) from None

    def _call(self, name, arguments):
        if name not in {"list_notes", "get_note", "get_note_transcript"}:
            raise TiroMCPError("허용되지 않은 Tiro 도구입니다.")
        if not self._ready:
            init = self._post("initialize", {"protocolVersion": _VERSION, "capabilities": {},
                                             "clientInfo": {"name": "LifeLens", "version": "0.1"}})
            if init.get("protocolVersion") != _VERSION:
                raise TiroMCPError("Tiro MCP 프로토콜 버전을 확인하세요.")
            self._post("notifications/initialized", notification=True)
            self._ready = True
        result = self._post("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise TiroMCPError("Tiro 도구 호출에 실패했습니다.")
        data = result.get("structuredContent")
        if data is None:
            try:
                block, = result["content"]
                if block["type"] != "text":
                    raise TiroMCPError(_INVALID)
                data = json.loads(block["text"])
            except (KeyError, TypeError, ValueError):
                raise TiroMCPError(_INVALID) from None
        if not isinstance(data, dict):
            raise TiroMCPError(_INVALID)
        return data

    def list_notes(self, query="", limit=10):
        args = {"pagination": {"size": limit}}
        if query:
            args["query"] = {"keyword": query}
        if self._config.tiro_workspace_guid:
            args["workspaceGuid"] = self._config.tiro_workspace_guid
        data = self._call("list_notes", args)
        notes = data.get("content", data.get("notes"))
        if not isinstance(notes, list) or not all(
            isinstance(n, dict) and isinstance(n.get("noteGuid"), str) and n["noteGuid"] for n in notes
        ):
            raise TiroMCPError(_INVALID)
        return notes

    def fetch_note_bundle(self, note_guid: str) -> dict:
        note = self._call("get_note", {"noteGuid": note_guid, "include": ["summary"]})
        transcript = self._call("get_note_transcript", {"noteGuid": note_guid})
        if note.get("noteGuid") != note_guid or not isinstance(transcript.get("paragraphs"), list):
            raise TiroMCPError(_INVALID)
        return {"note": note, "transcript": transcript}

    def import_note_to_folder(self, note_guid: str, target_dir: Path) -> Path:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,200}", note_guid):
            raise TiroMCPError("Tiro 노트 식별자가 올바르지 않습니다.")
        bundle = self.fetch_note_bundle(note_guid)
        path = target_dir / f"tiro-mcp-{note_guid}.json"
        # write_atomic은 같은 폴더의 0600 임시 파일을 원자적으로 교체한다.
        write_atomic(path, json.dumps(bundle, ensure_ascii=False, sort_keys=True))
        return path
