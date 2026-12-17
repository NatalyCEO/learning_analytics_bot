"""маршрутизация запросов к субагентам."""

import json

from source.core.agent_runtime import Agent, extract_response_text
from source.core.client import create_client, get_model_uri
from source.multi_tools import (
    ADVISOR_TOOLS,
    ANALYTICS_TOOLS,
    DATA_QUALITY_TOOLS,
    INTAKE_TOOLS as QUICK_INTAKE_TOOLS,
    REPORTER_TOOLS,
    WATCHDOG_TOOLS,
)
from source.multiagent.prompts import AGENT_INSTRUCTIONS, ORCHESTRATOR_INSTRUCTION, ROUTING_HINTS
from source.prompts import BASE_INSTRUCTION, ROLE_EXTENSIONS
from source.services.draft_confirm import is_dialog_followup
from source.store import get_store
from source.tools import (
    ALL_TOOLS as BASE_TOOLS,
    ConfirmAttendanceDraft,
    ConfirmGradesDraft,
    ConfirmPendingDraft,
    ConfirmSupportNotesDraft,
    PrepareAttendanceFromAudio,
    PrepareAttendanceFromPhoto,
    PrepareAttendanceFromText,
    PrepareGradesFromInput,
    PrepareGradesFromPhoto,
    PrepareGradesFromText,
    PrepareSupportFromInput,
    PrepareSupportNotesBatch,
    PrepareSupportSteps,
)


# Аналитика «на чтение» 
READ_ANALYTICS_TOOLS = [
    t
    for t in BASE_TOOLS
    if t.__name__
    in {
        "ExplainStudentRisk",
        "GetHighRiskStudents",
        "GetLaggingStudents",
        "GetLowGradeStudents",
        "GetStudentGrades",
        "GetGroupRiskSummary",
        "GetWeeklyDigest",
        "GetSupportHistory",
        "GetCuratorTasks",
    }
]

# Полный набор записи: Prepare* + Confirm* + QuickSession
INTAKE_TOOLS = [
    *QUICK_INTAKE_TOOLS,
    ConfirmPendingDraft,
    PrepareAttendanceFromText,
    PrepareAttendanceFromPhoto,
    PrepareAttendanceFromAudio,
    ConfirmAttendanceDraft,
    PrepareGradesFromText,
    PrepareGradesFromPhoto,
    PrepareGradesFromInput,
    ConfirmGradesDraft,
    PrepareSupportSteps,
    PrepareSupportFromInput,
    PrepareSupportNotesBatch,
    ConfirmSupportNotesDraft,
]


class KotOrchestrator:
    """Мультиагентная система с маршрутизацией по намерению."""

    def __init__(self, role: str = "teacher", vector_store_id: str | None = None, verbose: bool = False):
        self.role = role
        self.verbose = verbose
        self.client = create_client()
        self.model = get_model_uri()
        self.vector_store_id = vector_store_id
        self.store = get_store()

        shared_base = BASE_INSTRUCTION + "\n\n" + ROLE_EXTENSIONS.get(role, ROLE_EXTENSIONS["teacher"])
        self._file_search = []
        if vector_store_id:
            self._file_search = [
                {
                    "type": "file_search",
                    "vector_store_ids": [vector_store_id],
                    "max_num_results": 5,
                }
            ]

        self.subagents = {
            "intake": Agent(
                client=self.client,
                instruction=shared_base + "\n\n" + AGENT_INSTRUCTIONS["intake"],
                tools=INTAKE_TOOLS,
                model=self.model,
                verbose=verbose,
            ),
            "analytics": Agent(
                client=self.client,
                instruction=shared_base + "\n\n" + AGENT_INSTRUCTIONS["analytics"],
                tools=READ_ANALYTICS_TOOLS + ANALYTICS_TOOLS,
                model=self.model,
                verbose=verbose,
            ),
            "advisor": Agent(
                client=self.client,
                instruction=shared_base + "\n\n" + AGENT_INSTRUCTIONS["advisor"],
                tools=ADVISOR_TOOLS
                + [
                    t
                    for t in READ_ANALYTICS_TOOLS
                    if t.__name__
                    in {
                        "GetCuratorTasks",
                        "ExplainStudentRisk",
                        "GetHighRiskStudents",
                        "GetSupportHistory",
                    }
                ]
                + self._file_search,
                model=self.model,
                verbose=verbose,
            ),
            "reporter": Agent(
                client=self.client,
                instruction=shared_base + "\n\n" + AGENT_INSTRUCTIONS["reporter"],
                tools=REPORTER_TOOLS + READ_ANALYTICS_TOOLS,
                model=self.model,
                verbose=verbose,
            ),
            "watchdog": Agent(
                client=self.client,
                instruction=shared_base + "\n\n" + AGENT_INSTRUCTIONS["watchdog"],
                tools=WATCHDOG_TOOLS + ANALYTICS_TOOLS,
                model=self.model,
                verbose=verbose,
            ),
            "data_quality": Agent(
                client=self.client,
                instruction=shared_base + "\n\n" + AGENT_INSTRUCTIONS["data_quality"],
                tools=DATA_QUALITY_TOOLS,
                model=self.model,
                verbose=verbose,
            ),
            "general": Agent(
                client=self.client,
                instruction=ORCHESTRATOR_INSTRUCTION + "\n\n" + shared_base,
                tools=BASE_TOOLS + self._file_search,
                model=self.model,
                verbose=verbose,
            ),
        }

    def _has_any(self, text: str, needles: list[str]) -> bool:
        return any(n in text for n in needles)

    def _is_write_intake(self, text: str) -> bool:
        """Реальная запись/загрузка данных, а не вопрос про посещаемость."""
        return self._has_any(
            text,
            [
                "после пары",
                "быстро занеси",
                "отметь",
                "отметить",
                "загрузи",
                "загрузить",
                "занеси",
                "внеси",
                "зафиксируй",
                "сохрани",
                "подтверд",
                "ведомост",
                "фото",
                "скан",
                "xlsx",
                "файл",
                "голосов",
                "аудио",
                "отсутствуют",
                "присутствуют",
                "absent:",
                "present_except",
                "image_path",
                "file_path",
                "audio_path",
                ".jpg",
                ".png",
                ".xlsx",
                ".docx",
                ".pdf",
                ".wav",
            ],
        )

    def _is_read_analytics(self, text: str) -> bool:
        return self._has_any(
            text,
            [
                "сводк",
                "динамик",
                "тренд",
                "прогноз",
                "сравни",
                "аналит",
                "риск",
                "отста",
                "кто",
                "покажи",
                "расскажи",
                "как дела",
                "посещаемост",
                "успеваем",
                "оценк",
                "дайджест",
                "статистик",
                "картин",
                "обзор",
                "итог",
            ],
        ) and not self._is_write_intake(text)

    def _score_intents(self, text: str) -> dict[str, int]:
        lowered = text.lower()
        scores = {key: 0 for key in ROUTING_HINTS}
        for agent_name, hints in ROUTING_HINTS.items():
            for hint in hints:
                if hint in lowered:
                    scores[agent_name] += 1

        # Сильные сигналы записи → только intake
        if self._is_write_intake(lowered):
            scores["intake"] += 5
            scores["analytics"] = max(0, scores["analytics"] - 2)

        # Вопрос/сводка про посещаемость → analytics, не intake
        if self._is_read_analytics(lowered):
            scores["analytics"] += 5
            scores["intake"] = 0

        explicit_boosts: dict[str, list[str]] = {
            "reporter": ["сделай отчет", "собери отчет", "сформируй отчет", "pdf", "pptx"],
            "analytics": ["проанализируй", "динамика", "тренд", "прогноз", "сводка"],
            "advisor": ["что делать", "дай план", "рекомендации", "поставь задачу"],
            "intake": ["после пары", "отметь", "загрузи посещаемость", "загрузи оценки"],
            "watchdog": ["ранние предупреждения", "сигналы риска"],
            "data_quality": ["проверь качество данных", "проверь данные"],
        }
        for agent_name, triggers in explicit_boosts.items():
            if any(trigger in lowered for trigger in triggers):
                scores[agent_name] += 2
        return scores

    def route_plan(self, text: str, session_id: str | None = None) -> list[str]:
        # Убираем служебный блок зоны ответственности из маршрутизации
        routing_text = text
        if "Запрос пользователя:" in routing_text:
            routing_text = routing_text.split("Запрос пользователя:", 1)[-1]
        # Не маршрутизируем по служебным блокам продолжения
        if "[ПРОДОЛЖЕНИЕ ДИАЛОГА" in routing_text:
            # берём только хвост после метки запроса, уже вырезан выше
            pass
        lowered = routing_text.lower().strip()

        # Короткое «да / хочу» — тот же агент, что отвечал в прошлый раз
        if session_id and is_dialog_followup(routing_text):
            session = self.store.get_session(session_id)
            last_agent = session.get("last_agent")
            if last_agent in self.subagents:
                return [last_agent]
            return ["advisor"]

        wants_report = self._has_any(
            lowered,
            ["pdf", "pptx", "презентац", "дайджест", "отчет", "отчёт", "сгенерируй отчет"],
        )
        wants_advice = self._has_any(
            lowered,
            [
                "что делать",
                "что мне делать",
                "скажи что делать",
                "дай план",
                "рекоменд",
                "поставь задачу",
                "совет",
                "план сопровожд",
                "как поступить",
                "что предпринять",
            ],
        )
        wants_tasks = self._has_any(
            lowered,
            ["мои задачи", "открытые задачи", "задачи сопровожд", "список задач"],
        )
        wants_schedule = self._has_any(
            lowered,
            ["расписан", "моя пара", "мои пары", "что у меня сегодня", "пары на"],
        )
        wants_note_write = self._has_any(
            lowered,
            ["заметк", "оставь замет", "добавь замет", "запиши замет"],
        )
        wants_watchdog = self._has_any(lowered, ["ранние предупреждения", "сигнал", "watchdog", "предупрежд"])
        wants_quality = self._has_any(
            lowered, ["качество данных", "проверь данные", "дыры в данных", "проверь качество"]
        )
        wants_confirm = self._has_any(
            lowered, ["подтверд", "сохрани", "сохранить", "зафиксируй", "внеси"]
        )
        write_intake = self._is_write_intake(lowered) or wants_note_write
        read_analytics = self._is_read_analytics(lowered)

        if wants_quality:
            return ["data_quality"]

        if wants_note_write and not wants_report:
            return ["intake"]

        if wants_schedule and not write_intake and not wants_report and not wants_advice:
            return ["analytics"]

        if wants_tasks and not write_intake:
            return ["advisor"]

        # Обзор посещаемости / сводка — ОДИН агент analytics
        if read_analytics and not write_intake and not wants_report and not wants_advice:
            return ["analytics"]

        if write_intake and not wants_report and not wants_advice:
            return ["intake"]

        if read_analytics and wants_advice:
            return ["analytics", "advisor"]

        if wants_watchdog and wants_advice:
            return ["watchdog", "advisor"]

        if wants_report and read_analytics:
            return ["analytics", "reporter"]

        if wants_report and write_intake and wants_confirm:
            return ["intake", "reporter"]

        if wants_report and not write_intake:
            return ["reporter"]

        scores = self._score_intents(lowered)
        ranked = sorted(
            scores.items(),
            key=lambda item: item[1],
            reverse=True,
        )
        non_zero = [name for name, score in ranked if score > 0]
        if not non_zero:
            # Вопросы про занятия/посещаемость по умолчанию → analytics
            if any(w in lowered for w in ("занят", "посеща", "групп", "дисциплин", "предмет")):
                return ["analytics"]
            return ["general"]

        # По умолчанию — ОДИН лучший агент
        return [non_zero[0]]

    def _compose_chained_prompt(self, original_text: str, previous_outputs: list[dict[str, str]]) -> str:
        if not previous_outputs:
            return original_text
        blocks = []
        for item in previous_outputs:
            blocks.append(f"[{item['agent']}]\n{item['output']}")
        context = "\n\n".join(blocks)
        return (
            f"Исходный запрос пользователя:\n{original_text}\n\n"
            f"Контекст от уже выполненных субагентов:\n{context}\n\n"
            "Используй этот контекст и продолжи решение по своему профилю. "
            "Кратко дополняй, не дублируй длинные списки. "
            "Ответ пользователю обязателен — не оставляй сообщение пустым."
        )

    def answer(self, text: str, session_id: str = "default") -> str:
        self.store.set_session_context(session_id, role=self.role)
        plan = self.route_plan(text, session_id=session_id)
        if self.verbose:
            print(f"[orchestrator] plan -> {plan}")

        if plan == ["general"]:
            response = self.subagents["general"](text, session_id=session_id)
            reply = extract_response_text(response) or (getattr(response, "output_text", None) or "")
            if not reply.strip():
                reply = self._fallback_risk_reply(session_id)
            session = self.store.get_session(session_id)
            session["last_agent"] = "general"
            session["last_bot_reply"] = reply
            return reply

        outputs: list[dict[str, str]] = []
        for agent_name in plan:
            prompt = self._compose_chained_prompt(text, outputs)
            response = self.subagents[agent_name](prompt, session_id=session_id)
            body = extract_response_text(response) or (getattr(response, "output_text", None) or "")
            outputs.append(
                {
                    "agent": agent_name,
                    "output": body,
                }
            )

        if len(outputs) == 1:
            reply = outputs[0]["output"]
        else:
            # Цепочка только для явно разных ролей 
            labels = {
                "intake": "Ввод данных",
                "analytics": "Аналитика",
                "advisor": "Рекомендации",
                "reporter": "Отчёт",
                "watchdog": "Предупреждения",
                "data_quality": "Качество данных",
            }
            final_lines = []
            for item in outputs:
                body = (item["output"] or "").strip()
                if not body:
                    continue
                title = labels.get(item["agent"], item["agent"])
                final_lines.append(f"**{title}**\n{body}")
            reply = "\n\n".join(final_lines)

        if not (reply or "").strip():
            reply = self._fallback_risk_reply(session_id)

        session = self.store.get_session(session_id)
        session["last_agent"] = plan[-1]
        session["last_bot_reply"] = reply
        return reply

    def _fallback_risk_reply(self, session_id: str) -> str:
        """Если LLM вернул пусто — собрать краткий ответ из инструментов."""
        from source.tools import GetHighRiskStudents, GetCuratorTasks

        try:
            high = json.loads(GetHighRiskStudents(min_risk=50.0).process(session_id))
            tasks = json.loads(GetCuratorTasks().process(session_id))
        except Exception as exc:
            return (
                "Не удалось получить ответ модели. Попробуйте ещё раз или спросите: "
                f"«кто в зоне риска?». ({exc})"
            )

        students = high.get("students") or []
        lines = [
            "Кратко по рискам (запасной ответ без LLM):",
            f"• Студентов с риском ≥50: {len(students)}",
        ]
        for item in students[:5]:
            lines.append(
                f"  — {item.get('full_name')}: {item.get('risk_score')} "
                f"({item.get('risk_category')}), фактор: {item.get('main_factor')}"
            )
        if not students:
            lines.append("  — высокого риска сейчас нет.")
        lines.append(f"• Активных задач сопровождения: {tasks.get('tasks_count', 0)}")
        lines.append(
            "Что делать: разберите студентов с наивысшим риском "
            "(история + план сопровождения), закройте просроченные задачи."
        )
        return "\n".join(lines)
