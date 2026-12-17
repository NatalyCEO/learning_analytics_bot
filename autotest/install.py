"""Подготовка окружения перед автотестами: индекс регламентов сопровождения."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

ROOT = Path(__file__).resolve().parents[1]
REGULATIONS_PATH = ROOT / "data" / "regulations" / "student_support.md"
VECTOR_STORE_ID_PATH = ROOT / "autotest" / "vector_store_id.txt"
DATA_DIR = ROOT / "data"


def create_client() -> OpenAI:
    load_dotenv(ROOT / ".env")
    folder_id = os.environ.get("folder_id")
    api_key = os.environ.get("api_key")
    if not folder_id or not api_key:
        raise RuntimeError(
            "Нужны переменные окружения folder_id и api_key "
            "(или файл .env в корне репозитория)."
        )
    return OpenAI(
        base_url="https://ai.api.cloud.yandex.net/v1",
        api_key=api_key,
        project=folder_id,
    )


def wait_for_indexing(client: OpenAI, vector_store_id: str, file_id: str) -> None:
    timeout_seconds = 300
    deadline = time.time() + timeout_seconds
    while True:
        indexed_file = client.vector_stores.files.retrieve(
            vector_store_id=vector_store_id,
            file_id=file_id,
        )
        status = getattr(indexed_file, "status", None)
        if status == "completed":
            return
        if status in {"failed", "cancelled", "expired"}:
            raise RuntimeError(f"File indexing failed with status: {status}")
        if time.time() >= deadline:
            raise TimeoutError(f"Indexing timeout, last status: {status}")
        print(f"Indexing status: {status or 'unknown'}", flush=True)
        time.sleep(5)


def ensure_data_layout() -> None:
    required = [
        DATA_DIR / "students.json",
        DATA_DIR / "staff.json",
        DATA_DIR / "groups.json",
        REGULATIONS_PATH,
    ]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        raise FileNotFoundError(
            "В репозитории не хватает данных для агента:\n- " + "\n- ".join(missing)
        )


def main() -> None:
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    ensure_data_layout()
    print(f"Project root: {ROOT}", flush=True)

    force = os.environ.get("FORCE_REINDEX", "").strip().lower() in {"1", "true", "yes"}
    if VECTOR_STORE_ID_PATH.exists() and not force:
        existing = VECTOR_STORE_ID_PATH.read_text(encoding="utf-8").strip()
        if existing:
            print(
                f"Reuse existing vector store id: {existing}\n"
                "(set FORCE_REINDEX=1 to recreate)",
                flush=True,
            )
            return

    client = create_client()
    print(f"Uploading regulations: {REGULATIONS_PATH.name}", flush=True)
    with REGULATIONS_PATH.open("rb") as file:
        uploaded = client.files.create(file=file, purpose="assistants")
    print(f"Uploaded file id: {uploaded.id}", flush=True)

    vector_store = client.vector_stores.create(name="student_support_regulations")
    print(f"Created vector store id: {vector_store.id}", flush=True)

    indexed_file = client.vector_stores.files.create(
        vector_store_id=vector_store.id,
        file_id=uploaded.id,
        chunking_strategy={
            "type": "static",
            "static": {"max_chunk_size_tokens": 800, "chunk_overlap_tokens": 100},
        },
    )
    print(f"Started indexing file id: {indexed_file.id}", flush=True)
    wait_for_indexing(client, vector_store.id, uploaded.id)

    VECTOR_STORE_ID_PATH.write_text(vector_store.id + "\n", encoding="utf-8")
    print(f"Saved vector store id to: {VECTOR_STORE_ID_PATH}", flush=True)


if __name__ == "__main__":
    main()
