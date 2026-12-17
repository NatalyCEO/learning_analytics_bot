"""Reply-клавиатуры Telegram по ролям (удобство; без них бот тоже работает)."""

from __future__ import annotations

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove

# Подписи кнопок преподавателя
BTN_ATTENDANCE = "Посещаемость"
BTN_GRADES = "Оценки"
BTN_SCHEDULE = "Расписание"

# Кнопка → текст запроса агенту
BUTTON_PROMPTS: dict[str, str] = {
    BTN_ATTENDANCE: (
        "Хочу отметить посещаемость по текущей или ближайшей паре из расписания. "
        "Если слот ясен — скажи контекст и попроси список отсутствующих "
        "(или фото/голос). Не спрашивай лишнего."
    ),
    BTN_GRADES: (
        "Хочу внести оценки по текущей или ближайшей паре из расписания. "
        "Если слот ясен — подтверди группу и дисциплину и попроси оценки "
        "(текст, фото или файл)."
    ),
    BTN_SCHEDULE: (
        "Покажи расписание на сегодня: мои пары из расписания групп "
        "(с заметками, если есть)."
    ),
}


def resolve_button_prompt(text: str | None) -> str | None:
    """Если текст — точная подпись кнопки, вернуть промпт для агента."""
    if not text:
        return None
    return BUTTON_PROMPTS.get(text.strip())


def keyboard_for_role(role: str) -> ReplyKeyboardMarkup | ReplyKeyboardRemove:
    """Клавиатура только у преподавателя; у куратора и замдекана — без кнопок."""
    role = (role or "teacher").strip().lower()
    if role != "teacher":
        return ReplyKeyboardRemove()
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text=BTN_ATTENDANCE),
                KeyboardButton(text=BTN_GRADES),
                KeyboardButton(text=BTN_SCHEDULE),
            ]
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Или напишите запрос текстом…",
    )


def remove_keyboard() -> ReplyKeyboardRemove:
    return ReplyKeyboardRemove()
