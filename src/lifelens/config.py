# 환경변수에서 LifeLens의 경로와 모델 준비 상태를 읽는다.
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class LifeLensConfig:
    api_key: str = field(default="", repr=False)
    base_url: str = field(default="", repr=False)
    model: str = ""
    vl_model: str = ""
    embedding_model: str = ""
    autorag_bin: str = ""
    input_dir: Path = Path("input")
    data_dir: Path = Path("data")

    @classmethod
    def from_env(cls):
        env = os.environ
        return cls(
            api_key=env.get("QWEN_API_KEY", ""),
            base_url=env.get("QWEN_BASE_URL", ""),
            model=env.get("QWEN_MODEL", ""),
            vl_model=env.get("QWEN_VL_MODEL", ""),
            embedding_model=env.get("QWEN_EMBEDDING_MODEL", ""),
            autorag_bin=env.get("AUTORAG_BIN", ""),
            input_dir=Path(env.get("LIFELENS_INPUT_DIR") or "input"),
            data_dir=Path(env.get("LIFELENS_DATA_DIR") or "data"),
        )

    def text_ready(self):
        return bool(self.api_key and self.base_url and self.model)

    def vision_ready(self):
        return bool(self.api_key and self.base_url and self.vl_model)

    def embedding_ready(self):
        return bool(self.api_key and self.base_url and self.embedding_model)
