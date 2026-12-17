import os
from pathlib import Path

from dotenv import load_dotenv

from source.multiagent import KotOrchestrator
from source.services.draft_confirm import (
    format_pending_draft_block,
    is_dialog_followup,
    try_handle_draft_reply,
    try_handle_proposal_reply,
)
from source.store import get_store

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_STAFF_BY_ROLE = {
    "teacher": "teacher_01",
    "curator": "curator_01",
    "deputy_dean": "deputy_01",
}


class MyAgent:
    """Кот-аналитик (мультиагентный оркестратор)."""

    def __init__(
        self,
        role: str = "teacher",
        staff_id: str | None = None,
        vector_store_id: str | None = None,
        verbose: bool = False,
    ):
        load_dotenv(PROJECT_ROOT / ".env")
        self.role = role
        self.staff_id = staff_id or DEFAULT_STAFF_BY_ROLE.get(role)
        self.folder_id = os.environ["folder_id"]
        self.vector_store_id = vector_store_id or self._load_vector_store_id()
        self.store = get_store()
        self.runtime = KotOrchestrator(
            role=role,
            vector_store_id=self.vector_store_id,
            verbose=verbose,
        )

    def _load_vector_store_id(self) -> str | None:
        env_value = os.environ.get("REGULATIONS_VECTOR_STORE_ID")
        if env_value:
            return env_value
        id_path = PROJECT_ROOT / "autotest" / "vector_store_id.txt"
        if id_path.exists():
            value = id_path.read_text(encoding="utf-8").strip()
            if value:
                return value
        return None

    def answer(self, text: str, session_id: str = "default") -> str:
        session = self.store.get_session(session_id)
        # Всегда подтягиваем профиль из staff_id (в т.ч. из TELEGRAM_DEFAULT_STAFF_ID)
        if self.staff_id and session.get("staff_id") != self.staff_id:
            self.store.apply_staff_scope(
                session_id,
                role=self.role,
                staff_id=self.staff_id,
            )
        elif not session.get("staff_id"):
            self.store.apply_staff_scope(
                session_id,
                role=self.role,
                staff_id=self.staff_id,
            )
        else:
            self.store.set_session_context(session_id, role=self.role)

        # «подтверждаю» / «отмена» при активном черновике — сразу, без уточнений LLM
        draft_reply = try_handle_draft_reply(self.store, session_id, text)
        if draft_reply is not None:
            return draft_reply

        # Продолжение ввода оценок/посещаемости после кнопки или запроса бота («Сидорова 4»)
        from source.services.voice_intake import try_handle_awaiting_lesson_input

        lesson_reply = try_handle_awaiting_lesson_input(self.store, session_id, text)
        if lesson_reply is not None:
            return lesson_reply

        from source.services.task_assign import try_handle_assign_task

        task_reply = try_handle_assign_task(self.store, session_id, text)
        if task_reply is not None:
            session = self.store.get_session(session_id)
            session["last_bot_reply"] = task_reply
            return task_reply

        # «нет» на текстовое «Подтвердить создание?» без formal draft
        proposal_reply = try_handle_proposal_reply(self.store, session_id, text)
        if proposal_reply is not None:
            return proposal_reply

        # «Да, сделай краткую версию» после отчёта — сразу PPTX/PDF, без зависания LLM
        from source.services.report_generator import try_handle_report_followup

        report_reply = try_handle_report_followup(self.store, session_id, text)
        if report_reply is not None:
            session = self.store.get_session(session_id)
            session["last_bot_reply"] = report_reply
            return report_reply

        session = self.store.get_session(session_id)
        scope_block = self.store.format_scope_block(session_id)
        draft_block = format_pending_draft_block(self.store, session_id)
        parts = [scope_block]
        if draft_block:
            parts.append(draft_block)
        pending_intake = self.store.get_pending_intake(session_id)
        if pending_intake:
            parts.append(
                "[НЕЗАКРЫТЫЙ ВВОД — продолжай его, не начинай новую тему]\n"
                f"Тип: {pending_intake.get('kind')}\n"
                f"Исходная фраза: {pending_intake.get('transcript')}\n"
                f"Ждём: {'; '.join(pending_intake.get('questions') or [])}\n"
                "Если пользователь указал дисциплину/группу — заверши этот ввод."
            )

        accept_proposal = bool(session.pop("pending_proposal_accept", False))
        # «Да, хочу» / «подтверждаю» на предложение агента — продолжение, не черновик
        if (
            (accept_proposal or is_dialog_followup(text))
            and not self.store.get_draft(session_id)
            and session.get("last_bot_reply")
        ):
            prev = str(session["last_bot_reply"])[:2500]
            parts.append(
                "[ПРОДОЛЖЕНИЕ ДИАЛОГА — пользователь согласился с вашим предложением]\n"
                f"Ваш предыдущий ответ:\n{prev}\n\n"
                "Выполни предложенное действие через инструменты "
                "(AssignTask, PrepareSupportSteps, SuggestInterventionPlan, GenerateReport и т.д.). "
                "НЕ спрашивай снова подтверждение и НЕ начинай с приветствия. "
                "Не выдумывай студентов: только из данных инструментов."
            )

        parts.append(f"Запрос пользователя:\n{text}")
        enriched = "\n\n".join(parts)
        reply = self.runtime.answer(enriched, session_id=session_id)
        if not (reply or "").strip():
            reply = (
                "Не удалось сформировать ответ. Попробуйте ещё раз, например: "
                "«кто в зоне риска?» или «мои задачи»."
            )
        session["last_bot_reply"] = reply
        return reply

    def __call__(self, text: str, session_id: str = "default") -> str:
        return self.answer(text, session_id=session_id)
