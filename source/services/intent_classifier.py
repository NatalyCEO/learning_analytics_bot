"""Классификация разговорных команд через LLM (Yandex / опционально OpenAI).

Responses API: один короткий запрос → структурированный JSON,
без длинного диалога. История/уточнения по-прежнему в pending_* сессии.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Literal

from openai import OpenAI

IntentName = Literal[
    "grades",
    "attendance",
    "support",
    "analytics",
    "confirm",
    "cancel",
    "clarify",
    "other",
]

CLASSIFIER_INSTRUCTION = """
Ты классификатор команд ассистента вуза «Кот-аналитик».
Пользователь пишет или говорит по-русски в свободной форме.
Верни ТОЛЬКО JSON без markdown:

{
  "intent": "grades|attendance|support|analytics|confirm|cancel|clarify|other",
  "confidence": 0.0,
  "discipline": null или строка,
  "group": null или строка вроде "ИВТ-301",
  "student": null или фамилия/ФИО,
  "grade": null или "4"/"четвёрка"/"5 баллов",
  "mode": null или "absent_list|present_list",
  "normalized_text": "краткая нормализованная формулировка на русском"
}

Правила intent:
- grades: поставить/добавить оценку, «четвёрку», «N баллов», ведомость оценок
- attendance: отметить присутствующих/отсутствующих, журнал посещаемости
- support: шаг сопровождения, беседа с студентом зоны риска
- analytics: кто отстаёт, риск, сводка, динамика, «расскажи»
- confirm: подтвердить/сохранить черновик
- cancel: отменить черновик
- clarify: пользователь уточняет дисциплину/группу/ФИО в ответ на вопрос системы
- other: приветствие и прочее

Не выдумывай сущности, которых нет во фразе. confidence от 0 до 1.
""".strip()


def _extract_json(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


def create_classifier_client() -> tuple[OpenAI, str]:
    """Yandex AI Studio по умолчанию; OpenAI — если задан OPENAI_API_KEY."""
    openai_key = os.environ.get("OPENAI_API_KEY")
    if openai_key:
        model = os.environ.get("OPENAI_CLASSIFIER_MODEL", "gpt-4o-mini")
        base_url = os.environ.get("OPENAI_BASE_URL")  # optional, e.g. proxy
        kwargs: dict[str, Any] = {"api_key": openai_key}
        if base_url:
            kwargs["base_url"] = base_url
        return OpenAI(**kwargs), model

    from source.core.client import create_client, get_model_uri

    # более быстрая/дешёвая модель для классификации, если доступна
    model = os.environ.get(
        "INTENT_CLASSIFIER_MODEL",
        get_model_uri("qwen3-235b-a22b-fp8/latest"),
    )
    return create_client(), model


def classify_utterance(
    text: str,
    *,
    context_hint: str | None = None,
    client: OpenAI | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Классифицировать фразу пользователя. При ошибке — эвристический fallback."""
    text = (text or "").strip()
    if not text:
        return {
            "intent": "other",
            "confidence": 0.0,
            "discipline": None,
            "group": None,
            "student": None,
            "grade": None,
            "mode": None,
            "normalized_text": "",
            "source": "empty",
        }

    hint = ""
    if context_hint:
        hint = f"\nКонтекст незакрытого диалога:\n{context_hint}\n"

    try:
        if client is None or model is None:
            client, model = create_classifier_client()
        response = client.responses.create(
            model=model,
            store=False,
            instructions=CLASSIFIER_INSTRUCTION,
            input=f"{hint}Фраза пользователя:\n{text}",
            temperature=0,
        )
        parsed = _extract_json(response.output_text or "")
        intent = str(parsed.get("intent") or "other").lower().strip()
        allowed = {
            "grades",
            "attendance",
            "support",
            "analytics",
            "confirm",
            "cancel",
            "clarify",
            "other",
        }
        if intent not in allowed:
            intent = "other"
        return {
            "intent": intent,
            "confidence": float(parsed.get("confidence") or 0.5),
            "discipline": parsed.get("discipline") or None,
            "group": parsed.get("group") or None,
            "student": parsed.get("student") or None,
            "grade": parsed.get("grade") or None,
            "mode": parsed.get("mode") or None,
            "normalized_text": parsed.get("normalized_text") or text,
            "source": "llm",
        }
    except Exception as exc:
        return {**_heuristic_classify(text), "source": "heuristic", "error": str(exc)}


def _heuristic_classify(text: str) -> dict[str, Any]:
    from source.services.draft_confirm import classify_draft_reply
    from source.services.voice_intake import looks_like_attendance, looks_like_grades

    action = classify_draft_reply(text)
    if action == "confirm":
        intent: IntentName = "confirm"
    elif action == "cancel":
        intent = "cancel"
    elif looks_like_grades(text):
        intent = "grades"
    elif looks_like_attendance(text):
        intent = "attendance"
    elif any(w in text.lower() for w in ("риск", "сводк", "отста", "динамик", "кто")):
        intent = "analytics"
    else:
        intent = "other"
    return {
        "intent": intent,
        "confidence": 0.55,
        "discipline": None,
        "group": None,
        "student": None,
        "grade": None,
        "mode": None,
        "normalized_text": text,
    }


def enrich_transcript_from_classification(text: str, classified: dict[str, Any]) -> str:
    """Собрать более однозначную фразу для парсеров оценок/посещаемости."""
    parts = [text.strip()]
    if classified.get("normalized_text") and classified["normalized_text"] != text:
        parts.append(str(classified["normalized_text"]))
    # для оценок допишем явные сущности, если LLM их вытащил
    if classified.get("intent") == "grades":
        student = classified.get("student")
        grade = classified.get("grade")
        if student and grade:
            parts.append(f"добавь {student} оценку {grade}")
        disc = classified.get("discipline")
        group = classified.get("group")
        extra = []
        if disc:
            extra.append(f"дисциплина {disc}")
        if group:
            extra.append(f"группа {group}")
        if extra:
            parts.append(", ".join(extra))
    return ". ".join(p for p in parts if p)
