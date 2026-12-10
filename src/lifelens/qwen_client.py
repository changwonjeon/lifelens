# Qwen API로 텍스트 생성과 슬라이드 판독 및 임베딩을 수행한다.
import base64
import io
import json
import re
import time

from openai import APIError, APIStatusError, OpenAI
from PIL import Image, ImageOps

from .config import LifeLensConfig


def strip_codefence(text):
    return re.sub(r"^```(?:[a-zA-Z]+)?\s*\n?(.*?)\s*```$", r"\1", text.strip(), flags=re.S).strip()


class QwenError(RuntimeError):
    pass


class MissingConfig(QwenError):
    pass


class AuthenticationFailed(QwenError):
    pass


class QwenClient:
    def __init__(self, config: LifeLensConfig):
        self.config = config
        if not config.api_key or not config.base_url:
            raise MissingConfig("Qwen credentials are missing")
        self.client = OpenAI(api_key=config.api_key, base_url=config.base_url,
                             timeout=25.0, max_retries=0)

    def _call(self, method, model, **kwargs):
        if not model:
            raise MissingConfig("Qwen model is missing")
        deadline = time.monotonic() + 25
        for attempt in range(2):
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise QwenError("Qwen deadline exceeded")
                return method(model=model, timeout=remaining, **kwargs)
            except APIStatusError as exc:
                status = exc.status_code
                if status in (401, 403):
                    raise AuthenticationFailed("Qwen authentication failed") from None
                if attempt == 0 and (status == 429 or 500 <= status < 600):
                    continue
                raise QwenError(f"Qwen HTTP {status}") from None
            except APIError as exc:
                raise QwenError(type(exc).__name__) from None

    def _chat(self, messages, model):
        result = self._call(self.client.chat.completions.create, model, messages=messages,
                            extra_body={"enable_thinking": False})
        if not result.choices or not result.choices[0].message.content:
            raise QwenError("Empty chat response")
        return result.choices[0].message.content

    def chat_text(self, prompt, system="Answer using the supplied evidence.", model=None):
        return self._chat([{"role": "system", "content": system},
                           {"role": "user", "content": prompt}], model or self.config.model)

    def extract_slide_observation(self, image_path, model=None):
        model = model or self.config.vl_model
        buffer = io.BytesIO()
        with Image.open(image_path) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((1280, 1280))
            image.info.clear()
            image.save(buffer, "JPEG", quality=82)
        uri = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        prompt = ("Transcribe the slide in its original languages. Return only a JSON object "
                  "with strings title, ocr_text, uncertainty and a string array key_points. "
                  "Use empty strings for unreadable text.")
        response = self._chat([{"role": "user", "content": [
            {"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": uri}},
        ]}], model)
        try:
            data = json.loads(strip_codefence(response))
        except ValueError:
            data = dict(title="", ocr_text=strip_codefence(response), key_points=[], uncertainty="plain text")
        fields = ("title", "ocr_text", "uncertainty")
        if (not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in fields)
                or not isinstance(data.get("key_points"), list)
                or not all(isinstance(point, str) for point in data["key_points"])):
            raise QwenError("Invalid observation fields")
        return {k: data[k] for k in (*fields, "key_points")} | {"model": model}

    def embed_texts(self, texts, model=None):
        if not texts:
            return []
        data = self._call(self.client.embeddings.create, model or self.config.embedding_model,
                          input=texts, encoding_format="float").data
        ordered = sorted(data, key=lambda item: item.index)
        if [item.index for item in ordered] != list(range(len(texts))):
            raise QwenError("Incomplete embedding response")
        return [item.embedding for item in ordered]
