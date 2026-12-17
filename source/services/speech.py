"""Распознавание аудио через Yandex SpeechKit STT (REST API v1).

Короткий STT принимает до ~30 секунд. Более длинные голосовые режем на куски
и склеиваем расшифровку (без Object Storage / deferred API).
"""

from __future__ import annotations

import math
import os
import subprocess
import tempfile
import wave
from pathlib import Path

import requests

STT_URL = "https://stt.api.cloud.yandex.net/speech/v1/stt:recognize"
# SpeechKit short STT: лимит 30 с — берём с запасом
MAX_CHUNK_SEC = 28.0
SAMPLE_RATE = 16000


def transcribe_short_audio(audio_path: str | Path) -> str:
    """Распознать OGG/WAV (и длиннее 30 с — кусками). Вернуть текст."""
    path = Path(audio_path)
    if not path.exists():
        raise FileNotFoundError(f"Аудиофайл не найден: {path}")

    api_key = os.environ.get("api_key")
    folder_id = os.environ.get("folder_id")
    if not api_key or not folder_id:
        raise RuntimeError("Для STT нужны api_key и folder_id в .env")

    # Единый формат: mono PCM 16 kHz — удобно мерить длительность и резать
    pcm = _to_pcm16_mono(path, target_rate=SAMPLE_RATE)
    if not pcm:
        raise RuntimeError("Аудиофайл пустой")

    duration = len(pcm) / (2 * SAMPLE_RATE)  # s16le mono
    if duration <= MAX_CHUNK_SEC:
        return _recognize_pcm(pcm, api_key=api_key, folder_id=folder_id)

    chunk_bytes = int(MAX_CHUNK_SEC * SAMPLE_RATE) * 2  # align to sample
    chunk_bytes -= chunk_bytes % 2
    parts: list[str] = []
    total_chunks = math.ceil(len(pcm) / chunk_bytes)
    for idx in range(total_chunks):
        start = idx * chunk_bytes
        piece = pcm[start : start + chunk_bytes]
        if len(piece) < SAMPLE_RATE:  # меньше ~0.5 с — пропускаем
            continue
        text = _recognize_pcm(piece, api_key=api_key, folder_id=folder_id)
        if text:
            parts.append(text)

    joined = " ".join(parts).strip()
    if not joined:
        raise RuntimeError(
            f"SpeechKit STT: пустой результат для аудио {duration:.1f} с "
            f"({total_chunks} фрагментов)"
        )
    return joined


def _recognize_pcm(pcm: bytes, *, api_key: str, folder_id: str) -> str:
    params = {
        "folderId": folder_id,
        "lang": "ru-RU",
        "format": "lpcm",
        "sampleRateHertz": str(SAMPLE_RATE),
    }
    response = requests.post(
        STT_URL,
        params=params,
        headers={"Authorization": f"Api-Key {api_key}"},
        data=pcm,
        timeout=90,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"SpeechKit STT ошибка {response.status_code}: {response.text[:500]}"
        )

    payload = response.json()
    if isinstance(payload, dict):
        if payload.get("error_code") or payload.get("error_message"):
            raise RuntimeError(
                f"SpeechKit STT: {payload.get('error_message') or payload}"
            )
        return (payload.get("result") or "").strip()
    raise RuntimeError(f"SpeechKit STT вернул пустой результат: {payload}")


def _ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError(
            "Нужен imageio-ffmpeg для конвертации аудио (pip install imageio-ffmpeg)"
        ) from exc


def _to_pcm16_mono(path: Path, target_rate: int = SAMPLE_RATE) -> bytes:
    """Любой контейнер → raw PCM s16le mono через ffmpeg (или WAV без ресемпла)."""
    suffix = path.suffix.lower()
    if suffix == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                if (
                    wf.getsampwidth() == 2
                    and wf.getnchannels() == 1
                    and wf.getframerate() == target_rate
                ):
                    return wf.readframes(wf.getnframes())
        except wave.Error:
            pass

    ffmpeg = _ffmpeg_exe()
    with tempfile.NamedTemporaryFile(suffix=".pcm", delete=False) as tmp:
        out_path = Path(tmp.name)
    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(path),
                "-ac",
                "1",
                "-ar",
                str(target_rate),
                "-f",
                "s16le",
                str(out_path),
            ],
            check=True,
            capture_output=True,
        )
        return out_path.read_bytes()
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr or b"").decode("utf-8", errors="ignore")[:400]
        raise RuntimeError(f"Не удалось декодировать аудио через ffmpeg: {err}") from exc
    finally:
        out_path.unlink(missing_ok=True)
