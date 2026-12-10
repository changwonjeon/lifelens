# 승인된 위키 사본을 격리된 AutoRAG로 색인하고 최종 검색 응답을 읽는다.
import codecs
import json
import os
import shutil
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .config import LifeLensConfig


@dataclass
class SearchResult:
    answer: str
    results: list


@dataclass
class SearchError:
    reason: str


def parse_search(chunks, exit_code):
    if exit_code:
        return SearchError(f"AutoRAG exited with status {exit_code}")
    decoder = codecs.getincrementaldecoder("utf-8")()
    parser = json.JSONDecoder()
    pending = ""
    last = None
    try:
        for chunk in chunks:
            pending += decoder.decode(chunk)
            pending = pending.lstrip()
            while pending:
                try:
                    last, end = parser.raw_decode(pending)
                except json.JSONDecodeError:
                    break
                if not isinstance(last, dict):
                    return SearchError("Unexpected search event")
                pending = pending[end:].lstrip()
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return SearchError("Invalid UTF-8")
    if pending or not last or "type" in last or "event" in last:
        return SearchError("Incomplete search stream")
    if not isinstance(last.get("answer"), str) or not isinstance(last.get("results"), list):
        return SearchError("Invalid final response")
    return SearchResult(last["answer"], last["results"])


class AutoRAGError(RuntimeError):
    pass


def _runtime(override):
    nvm = Path.home() / ".nvm/versions/node"
    installed = sorted(nvm.glob("v24.*/bin"), key=lambda p: tuple(
        int(n) for n in p.parent.name[1:].split(".")), reverse=True)
    candidates = [override] if override else [shutil.which("autorag"),
                                               *(p / "autorag" for p in installed)]
    for candidate in filter(None, candidates):
        binary = shutil.which(str(candidate))
        if not binary:
            continue
        for directory in [Path(binary).absolute().parent, *installed]:
            node = directory / "node"
            if node.is_file():
                version = subprocess.check_output([node, "-p", "process.versions.node"],
                                                  text=True, timeout=5)
                if int(version.split(".")[0]) >= 24:
                    return Path(binary).absolute(), directory
    raise AutoRAGError("AutoRAG requires an installed CLI and Node 24+")


class AutoRAGClient:
    def __init__(self, config: LifeLensConfig):
        self.config = config
        self.runtime = tempfile.TemporaryDirectory(prefix="lifelens-autorag-")
        self.root = Path(self.runtime.name)
        self.wiki = self.root / "wiki"
        self.ready = False

    def close(self):
        self.runtime.cleanup()
        self.ready = False

    def _run(self, args, timeout):
        binary, node_dir = _runtime(self.config.autorag_bin)
        env = {k: v for k, v in os.environ.items() if not k.startswith("AUTORAG_")}
        env.update(PATH=str(node_dir) + os.pathsep + env.get("PATH", ""),
                   AUTORAG_HOME=str(self.root / "home"),
                   AUTORAG_WORKSPACE=str(self.root / "workspace"),
                   AUTORAG_AUTH_MODE="environment", QWEN_API_KEY=self.config.api_key)
        if not shutil.which("minsync", path=env["PATH"]):
            raise AutoRAGError("Install MinSync on PATH before refreshing or searching")
        process = subprocess.Popen([binary, *args, "--search-paths", self.wiki],
                                   cwd=self.root, env=env, stdout=subprocess.PIPE,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                   start_new_session=True)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise AutoRAGError(f"AutoRAG {args[0]} exceeded {timeout}s") from None
        if process.returncode:
            # 원문에는 엔드포인트, 인증정보 또는 검색 자료가 포함될 수 있다.
            labels = ("auth_missing", "provider_unreachable", "model_resolution", "timeout",
                      "ECONNREFUSED", "ENOTFOUND", "ETIMEDOUT", "ConfigError", "Unauthorized")
            detail = next((label for label in labels if label.encode() in stderr), "CLI failure")
            raise AutoRAGError(f"AutoRAG {args[0]} exited with status {process.returncode} ({detail})")
        return stdout

    def refresh(self, wiki_dir):
        self.ready = False
        if not self.config.text_ready() or not self.config.embedding_ready():
            raise AutoRAGError("Qwen chat and embedding configuration required")
        source = Path(wiki_dir)
        if source.is_symlink() or not source.is_dir():
            raise AutoRAGError("Expected an approved wiki directory")
        if self.wiki.exists():
            shutil.rmtree(self.wiki)
        self.wiki.mkdir()
        for page in source.rglob("*.md"):
            if page.is_symlink():
                raise AutoRAGError("Symlinked wiki page")
            if page.is_file():
                dest = self.wiki / page.relative_to(source)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(page, dest)

        model = dict(provider="lifelens", id=self.config.model, api="openai-completions",
                     baseUrl=self.config.base_url, apiKeyEnv="QWEN_API_KEY")
        embedder = dict(id="openai:" + self.config.embedding_model,
                        baseUrl=self.config.base_url.rstrip("/").removesuffix("/v1"),
                        apiKeyEnv="QWEN_API_KEY", batchSize=8, maxRetries=1, timeoutMs=15000)
        minsync = {"embedder": embedder, "sparse": {"id": "none"}, "autoInstall": False}
        settings = dict(model=model, jev={"backend": "sllm", "sllm": {"model": model}},
                        queryDecomposition=False, minSync=minsync,
                        webSearch={"enabled": False}, lightfind=False)
        home = self.root / "home"
        home.mkdir(exist_ok=True)
        (home / "config.json").write_text(json.dumps(settings), encoding="utf-8")
        data = self._run(["refresh", "--method", "parsed,minsync", "--json", "--debug"], timeout=45)
        try:
            report = json.loads(data)
        except (ValueError, UnicodeError):
            raise AutoRAGError("Invalid refresh report") from None
        sync = report.get("minsync") if isinstance(report, dict) else None
        if (not isinstance(sync, dict) or report.get("ok") is not True
                or sync.get("ok") is not True or sync.get("filesSkippedCount", 0)):
            raise AutoRAGError("MinSync did not confirm a successful refresh")
        self.ready = True

    def search(self, query):
        if not self.ready:
            return SearchError("Wiki index is unavailable")
        try:
            data = self._run(["search", query, "--mode", "local", "--fast-thinking", "off",
                              "--final-thinking", "off", "--permission-mode", "readonly", "--json"],
                             timeout=75)
        except AutoRAGError as exc:
            return SearchError(str(exc))
        return parse_search([data], 0)
