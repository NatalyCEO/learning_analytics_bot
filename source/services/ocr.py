import base64
import io
import os
from pathlib import Path

import requests
from PIL import Image


OCR_URL = "https://ocr.api.cloud.yandex.net/ocr/v1/recognizeText"


def _image_to_base64(image: Image.Image) -> str:
    image = image.convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def recognize_image_text(image_path: str | Path, api_key: str | None = None) -> str:
    api_key = api_key or os.environ.get("api_key")
    if not api_key:
        raise RuntimeError("api_key не задан для OCR")

    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Изображение не найдено: {path}")

    image = Image.open(path)
    body = {
        "mimeType": "image/png",
        "languageCodes": ["ru", "en"],
        "model": "page",
        "content": _image_to_base64(image),
    }
    response = requests.post(
        OCR_URL,
        headers={"Authorization": f"Api-Key {api_key}"},
        json=body,
        timeout=120,
    )
    response.raise_for_status()
    payload = response.json()

    lines = []
    for block in payload.get("result", {}).get("textAnnotation", {}).get("blocks", []):
        for line in block.get("lines", []):
            text = " ".join(word.get("text", "") for word in line.get("words", []))
            if text.strip():
                lines.append(text.strip())
    return "\n".join(lines)
