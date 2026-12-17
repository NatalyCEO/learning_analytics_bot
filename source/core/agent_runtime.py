import json
from typing import Any, Dict, List, Union

from openai import OpenAI
from pydantic import BaseModel

from source.core.client import get_model_uri


def extract_response_text(response: Any) -> str:
    """Достать текст ответа из Responses API (output_text или message items)."""
    text = getattr(response, "output_text", None)
    if isinstance(text, str) and text.strip():
        return text.strip()

    chunks: list[str] = []
    for item in getattr(response, "output", None) or []:
        item_type = getattr(item, "type", None)
        if item_type == "message":
            for part in getattr(item, "content", None) or []:
                part_type = getattr(part, "type", None)
                if part_type in {"output_text", "text"}:
                    value = getattr(part, "text", None)
                    if value:
                        chunks.append(str(value))
                elif isinstance(part, dict):
                    value = part.get("text") or part.get("output_text")
                    if value:
                        chunks.append(str(value))
        elif item_type in {"output_text", "text"}:
            value = getattr(item, "text", None)
            if value:
                chunks.append(str(value))
    return "\n".join(chunks).strip()


class Agent:
    """Универсальный агент Responses API с function calling."""

    def __init__(
        self,
        client: OpenAI,
        instruction: str,
        tools: List[Union[type, Dict[str, Any]]] | None = None,
        model: str | None = None,
        tool_choice: str = "auto",
        verbose: bool = False,
    ):
        self.client = client
        self.instruction = instruction
        self.model = model or get_model_uri()
        self.tool_choice = tool_choice
        self.verbose = verbose
        self.tools: List[Dict[str, Any]] = []
        self.tool_map: Dict[str, type] = {}

        for tool in tools or []:
            if isinstance(tool, dict):
                self.tools.append(tool)
            elif isinstance(tool, type) and issubclass(tool, BaseModel):
                self.tool_map[tool.__name__] = tool
                self.tools.append(
                    {
                        "type": "function",
                        "name": tool.__name__,
                        "description": (tool.__doc__ or "").strip(),
                        "parameters": tool.model_json_schema(),
                    }
                )

        self.user_sessions: Dict[str, Dict[str, Any]] = {}

    def _log(self, message: str) -> None:
        if self.verbose:
            print(message)

    def __call__(self, message: str, session_id: str = "default") -> Any:
        session = self.user_sessions.get(session_id, {"last_reply_id": None, "history": []})
        session["history"].append({"role": "user", "content": message})

        try:
            response = self._create_response(
                input=message,
                previous_response_id=session["last_reply_id"],
            )
            response = self._run_tool_loop(response, session_id)
            text = extract_response_text(response)

            # После инструментов модель иногда не пишет текст — попросим явно
            if not text and getattr(response, "id", None) and not self._is_failed(response):
                self._log("empty output_text — forcing summary turn")
                response = self._create_response(
                    input=(
                        "Сформулируй пользователю понятный ответ на русском по результатам "
                        "уже вызванных инструментов. Не вызывай инструменты снова, если данных достаточно. "
                        "Не оставляй ответ пустым."
                    ),
                    previous_response_id=getattr(response, "id", None),
                    tool_choice="none",
                )
                text = extract_response_text(response)

            if not text and session.get("last_reply_id"):
                self._log("empty after force — retry without previous_response_id")
                session["last_reply_id"] = None
                response = self._create_response(input=message, previous_response_id=None)
                response = self._run_tool_loop(response, session_id)
                text = extract_response_text(response)
                if not text and getattr(response, "id", None) and not self._is_failed(response):
                    response = self._create_response(
                        input=(
                            "Кратко ответь пользователю на русском по данным инструментов. "
                            "Ответ не должен быть пустым."
                        ),
                        previous_response_id=getattr(response, "id", None),
                        tool_choice="none",
                    )
                    text = extract_response_text(response)
        except Exception:
            # Цепочка диалога битая — начинаем заново
            session["last_reply_id"] = None
            self.user_sessions[session_id] = session
            raise

        # Не цеплять следующий ход к failed/cancelled ответу
        if self._is_failed(response):
            session["last_reply_id"] = None
            if not text:
                text = (
                    "Не удалось завершить ответ модели. Напишите запрос ещё раз "
                    "(например: «расписание на сегодня»)."
                )
        else:
            session["last_reply_id"] = getattr(response, "id", None)

        try:
            response.output_text = text or ""
        except Exception:
            pass
        session["history"].append({"role": "assistant", "content": text or ""})
        self.user_sessions[session_id] = session
        return response

    @staticmethod
    def _is_failed(response: Any) -> bool:
        status = str(getattr(response, "status", "") or "").lower()
        return status in {"failed", "cancelled", "expired"}

    @staticmethod
    def _is_stale_previous_error(exc: BaseException) -> bool:
        msg = str(exc).lower()
        return (
            "previous response" in msg
            or "status failed" in msg
            or "expected one of" in msg
            or "incomplete, completed" in msg
        )

    def _create_response(
        self,
        *,
        input: Any,
        previous_response_id: str | None,
        tool_choice: str | None = None,
    ) -> Any:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "store": True,
            "instructions": self.instruction,
            "input": input,
        }
        if previous_response_id:
            kwargs["previous_response_id"] = previous_response_id
        if self.tools:
            kwargs["tools"] = self.tools
            kwargs["tool_choice"] = tool_choice or self.tool_choice
        try:
            return self.client.responses.create(**kwargs)
        except Exception as exc:
            if previous_response_id and self._is_stale_previous_error(exc):
                self._log(
                    f"stale previous_response_id={previous_response_id} — retry without chain"
                )
                kwargs.pop("previous_response_id", None)
                return self.client.responses.create(**kwargs)
            raise

    def _run_tool_loop(self, response: Any, session_id: str) -> Any:
        for _ in range(12):
            if self._is_failed(response):
                self._log(f"response status={getattr(response, 'status', None)} — stop tool loop")
                break
            tool_calls = [
                item
                for item in (getattr(response, "output", None) or [])
                if getattr(item, "type", None) == "function_call"
            ]
            if tool_calls:
                outputs = []
                for call in tool_calls:
                    if call.name not in self.tool_map:
                        outputs.append(
                            {
                                "type": "function_call_output",
                                "call_id": call.call_id,
                                "output": f"Ошибка: инструмент {call.name} недоступен этому агенту",
                            }
                        )
                        continue
                    self._log(f"  tool: {call.name}")
                    try:
                        fn = self.tool_map[call.name]
                        if call.arguments:
                            obj = fn.model_validate(json.loads(call.arguments))
                        else:
                            obj = fn()
                        result = obj.process(session_id)
                    except Exception as exc:
                        result = f"Ошибка: {exc}"
                    outputs.append(
                        {
                            "type": "function_call_output",
                            "call_id": call.call_id,
                            "output": str(result),
                        }
                    )
                try:
                    response = self.client.responses.create(
                        model=self.model,
                        input=outputs,
                        tools=self.tools if self.tools else None,
                        previous_response_id=response.id,
                        store=True,
                    )
                except Exception as exc:
                    if self._is_stale_previous_error(exc):
                        self._log("tool-loop chain broken — abort tools, caller may retry")
                        break
                    raise
                continue

            mcp_approve = [
                item
                for item in (getattr(response, "output", None) or [])
                if getattr(item, "type", None) == "mcp_approval_request"
            ]
            if mcp_approve:
                try:
                    response = self.client.responses.create(
                        model=self.model,
                        previous_response_id=response.id,
                        tools=self.tools if self.tools else None,
                        input=[
                            {
                                "type": "mcp_approval_response",
                                "approve": True,
                                "approval_request_id": item.id,
                            }
                            for item in mcp_approve
                        ],
                    )
                except Exception as exc:
                    if self._is_stale_previous_error(exc):
                        break
                    raise
                continue
            break
        return response

    def reset(self, session_id: str = "default") -> None:
        self.user_sessions.pop(session_id, None)
