import os

from dotenv import load_dotenv
from openai import OpenAI


def create_client() -> OpenAI:
    load_dotenv()
    folder_id = os.environ["folder_id"]
    api_key = os.environ["api_key"]
    return OpenAI(
        base_url="https://ai.api.cloud.yandex.net/v1",
        api_key=api_key,
        project=folder_id,
    )


def get_model_uri(model: str = "qwen3-235b-a22b-fp8/latest") -> str:
    folder_id = os.environ.get("folder_id")
    if not folder_id:
        load_dotenv()
        folder_id = os.environ["folder_id"]
    return f"gpt://{folder_id}/{model}"
