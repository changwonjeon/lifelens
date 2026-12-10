# 수집 데이터의 동시 갱신을 조정하고 JSON과 텍스트 파일을 원자적으로 저장한다.
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

try:
    from fcntl import LOCK_EX, flock
except ImportError:
    flock = None

_thread_lock = RLock()


@contextmanager
def update_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if flock is None:
        with _thread_lock:
            yield
    else:
        with path.open("ab") as stream:
            flock(stream, LOCK_EX)
            yield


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
