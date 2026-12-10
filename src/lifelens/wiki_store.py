# 런타임 OKF 세션과 출처 레지스트리를 병합하고 원본 인용을 검증한다.
import difflib
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

from .ingest import KST, file_hash, fingerprint, safe_path
from .models import WikiUpdateReport


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        try:
            tmp.write(text)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write_json(path, data):
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2))


class WikiStore:
    def __init__(self, data_dir):
        self.wiki_dir = Path(data_dir) / "wiki"
        self.registry_path = Path(data_dir) / "registry.json"

    def records(self):
        return read_json(self.registry_path)

    def searchable_records(self):
        records = self.records()
        bodies = {}
        searchable = {}
        for key, row in records.items():
            page, ref = key.split("#", 1)
            if page not in bodies:
                path = safe_path(self.wiki_dir / page, self.wiki_dir)
                bodies[page] = path.read_text(encoding="utf-8") if path.is_file() else ""
            if f'{row["text"]} [^{ref}]' in bodies[page]:
                searchable[key] = row
        return searchable

    def resolve_citation(self, citation_key: str) -> dict | None:
        record = self.records().get(citation_key)
        if not record:
            return None
        try:
            root = Path(record["base_dir"])
            path = safe_path(root / record["locator"], root)
            if path.is_file() and file_hash(path) == record["sha256"]:
                return record
        except (ValueError, OSError):
            pass
        return None

    def upsert_session(self, session_id, title, summary, sources) -> WikiUpdateReport:
        if not re.fullmatch(r"[\w-]+", session_id):
            raise ValueError("Invalid session identifier")
        page = f"sessions/{session_id}.md"
        path = self.wiki_dir / page
        registry = self.records()
        previous = path.read_text(encoding="utf-8") if path.exists() else ""
        old_meta = yaml.safe_load(previous.split("---\n", 2)[1]) if previous else {}
        additions = duplicates = 0
        changed = False
        for source in sources:
            sid = source["source_id"]
            if not re.fullmatch(r"(slide|para|web)-[\w-]+", sid):
                raise ValueError("Invalid source identifier")
            key = f"{page}#{sid}"
            old = registry.get(key)
            if old and old["kind"] == "photo" and old.get("observation") and not source.get("observation"):
                source = source | {k: old[k] for k in ("text", "observation")}
            if old == source:
                duplicates += 1
            else:
                registry[key] = source
                additions += old is None
                changed = True

        if not changed and (not sources or
                            (previous and old_meta["title"] == title and old_meta.get("summary", "") == summary)):
            return WikiUpdateReport(skipped_duplicates=duplicates)
        rows = [v for k, v in sorted(registry.items()) if k.startswith(page + "#")]
        ids = {row["source_id"] for row in rows}
        if any(row.get("paragraph_id") and row["paragraph_id"] not in ids for row in rows):
            raise ValueError("Unresolved timeline link")
        hashes = {}
        for source in sources:
            root = Path(source["base_dir"])
            original = safe_path(root / source["locator"], root)
            if original not in hashes:
                hashes[original] = file_hash(original)
            if hashes[original] != source["sha256"]:
                raise ValueError("Source changed before wiki update")
        now = datetime.now(KST)
        meta = dict(type="Session", title=title, summary=summary,
                    generated=dict(by="process:lifelens", at=now.isoformat()),
                    sources=[dict(id=r["source_id"], resource=r.get("url") or "Local source: " + r["locator"])
                             for r in rows])
        header = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
        if yaml.safe_load(header) != meta:
            raise ValueError("Invalid session metadata")
        lines = ["---", header.rstrip(), "---", "", f"# {title}", "", summary, ""]
        for row in rows:
            ref = row["source_id"]
            lines.extend([f'{row["text"]} [^{ref}]', ""])
            if row["kind"] == "photo":
                assumed = ", assumed KST" if row["timezone_assumed"] else ""
                lines.extend([f'Captured {row["captured_utc"]} ({row["time_basis"]}{assumed}).', ""])
            elif row["kind"] == "transcript" and row.get("start_kst"):
                lines.extend([f'{row["start_kst"]} – {row["end_kst"] or row["start_kst"]}', ""])
            if row.get("paragraph_id"):
                lines.extend([f'Aligned transcript [^{row["paragraph_id"]}]', ""])
        for row in rows:
            lines.append(f'[^{row["source_id"]}]: {row.get("url") or row["locator"]}')
        updated = "\n".join(lines) + "\n"
        diff = "".join(difflib.unified_diff(previous.splitlines(True), updated.splitlines(True),
                                            fromfile="a/" + page, tofile="b/" + page))
        pages = sorted({key.split("#", 1)[0] for key in registry})
        index = '---\nokf_version: "0.3"\n---\n\n# Sessions\n\n' + "".join(
            f"- [{Path(name).stem}]({name})\n" for name in pages)
        log_path = self.wiki_dir / "log.md"
        log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        heading = f"## {now.date()}\n\n"
        revision = fingerprint(json.dumps([title, summary, rows], sort_keys=True))[:16]
        marker = f"<!-- {session_id}/{revision} -->"
        entry = f"- [{session_id}]({page}) updated (+{additions} sources). {marker}\n"
        logged = log.startswith(heading + entry)
        if not logged:
            log = heading + entry + (log[len(heading):] if log.startswith(heading) else "\n" + log)
        # 레지스트리를 마지막에 교체하여 중단된 페이지 갱신을 다음 수집 때 재시도한다.
        write_atomic(path, updated)
        index_path = self.wiki_dir / "index.md"
        if not index_path.exists() or index_path.read_text(encoding="utf-8") != index:
            write_atomic(index_path, index)
        if not logged:
            write_atomic(log_path, log)
        write_json(self.registry_path, registry)
        return WikiUpdateReport(diff, 1, additions, int(not logged), duplicates)
