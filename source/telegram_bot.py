"""Telegram-бот «Кот-аналитик».

Поддерживает:
- текст
- фото (журналы посещаемости / ведомости оценок)
- документы (.xlsx, .docx, .pdf, .txt, …)
- голосовые (OGG → WAV → STT / агент)

Переменные окружения:
- TELEGRAM_BOT_TOKEN (обязательно)
- folder_id, api_key (как для агента)
- TELEGRAM_DEFAULT_ROLE (опционально: teacher|curator|deputy_dean)
- TELEGRAM_DEFAULT_STAFF_ID (опционально)
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import FSInputFile, Message

from source.agent import DEFAULT_STAFF_BY_ROLE, MyAgent
from source.services.telegram_keyboards import keyboard_for_role, resolve_button_prompt
from source.store import get_store

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("kot-telegram")

UPLOADS_DIR = ROOT / "data" / "telegram_uploads"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

ROLE_ALIASES = {
    "teacher": "teacher",
    "преподаватель": "teacher",
    "curator": "curator",
    "куратор": "curator",
    "deputy_dean": "deputy_dean",
    "зам": "deputy_dean",
    "замдекана": "deputy_dean",
    "заместитель": "deputy_dean",
}


class UserSession:
    def __init__(self, user_id: int):
        self.user_id = user_id
        self.role = os.environ.get("TELEGRAM_DEFAULT_ROLE", "teacher")
        self.staff_id = os.environ.get("TELEGRAM_DEFAULT_STAFF_ID") or DEFAULT_STAFF_BY_ROLE.get(
            self.role
        )
        self.agent = MyAgent(role=self.role, staff_id=self.staff_id, verbose=False)
        self.session_id = f"tg_{user_id}"
        self.agent.store.apply_staff_scope(
            self.session_id,
            role=self.role,
            staff_id=self.staff_id,
        )

    def reset_agent(self) -> None:
        self.agent = MyAgent(role=self.role, staff_id=self.staff_id, verbose=False)
        self.agent.store.apply_staff_scope(
            self.session_id,
            role=self.role,
            staff_id=self.staff_id,
        )


SESSIONS: dict[int, UserSession] = {}


def get_user_session(user_id: int) -> UserSession:
    if user_id not in SESSIONS:
        SESSIONS[user_id] = UserSession(user_id)
    return SESSIONS[user_id]


def _split_message(text: str, limit: int = 3800) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks = []
    while text:
        chunks.append(text[:limit])
        text = text[limit:]
    return chunks


async def _reply_long(message: Message, text: str) -> None:
    from source.services.telegram_format import format_for_telegram

    body = (text or "").strip() or "Пустой ответ от агента."
    formatted = format_for_telegram(body)
    for chunk in _split_message(formatted):
        try:
            await message.answer(chunk, parse_mode=ParseMode.HTML)
        except Exception:
            # если HTML битый — fallback без разметки
            logger.warning("HTML send failed, fallback to plain text")
            await message.answer(_strip_tags(chunk))


def _strip_tags(value: str) -> str:
    return re.sub(r"<[^>]+>", "", value or "")


async def _reply_with_outbound_files(
    message: Message,
    text: str,
    *,
    store,
    session_id: str,
) -> None:
    """Текст ответа + файлы из очереди (отчёты PDF/PPTX и т.п.)."""
    await _reply_long(message, text)
    for item in store.pop_outbound_files(session_id):
        raw = Path(item.get("path") or "")
        path = raw if raw.is_absolute() else ROOT / raw
        if not path.exists():
            logger.warning("Outbound file missing: %s", path)
            await message.answer(f"Файл отчёта не найден: {path.name}")
            continue
        caption = (item.get("caption") or path.name)[:1024]
        try:
            await message.answer_document(FSInputFile(path), caption=caption)
        except Exception as exc:
            logger.exception("Failed to send document %s", path)
            await message.answer(f"Не удалось отправить файл «{path.name}»: {exc}")


def _resolve_ffmpeg_exe() -> str:
    """Системный ffmpeg или бинарник из imageio-ffmpeg (pip)."""
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        logger.warning("imageio-ffmpeg unavailable: %s", exc)
    return "ffmpeg"


def convert_ogg_to_wav(ogg_path: Path) -> Path:
    """Конвертация Telegram voice (OGG/OPUS) в WAV 16 kHz mono."""
    wav_path = ogg_path.with_suffix(".wav")
    if wav_path.exists() and wav_path.stat().st_size > 0:
        return wav_path

    ffmpeg_exe = _resolve_ffmpeg_exe()
    # Сразу CLI: pydub на Windows часто падает без ffprobe в PATH
    try:
        completed = subprocess.run(
            [
                ffmpeg_exe,
                "-y",
                "-i",
                str(ogg_path),
                "-ar",
                "16000",
                "-ac",
                "1",
                str(wav_path),
            ],
            check=True,
            capture_output=True,
        )
        if wav_path.exists() and wav_path.stat().st_size > 0:
            return wav_path
        raise RuntimeError(completed.stderr.decode("utf-8", errors="replace")[:300])
    except Exception as ffmpeg_exc:
        raise RuntimeError(
            "Не удалось конвертировать голосовое в WAV. "
            "Установите: pip install -r autotest/requirements.txt "
            "(imageio-ffmpeg, pydub, audioop-lts)."
        ) from ffmpeg_exc


async def download_telegram_file(bot: Bot, file_id: str, dest: Path) -> Path:
    tg_file = await bot.get_file(file_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    await bot.download_file(tg_file.file_path, destination=dest)
    return dest


def build_media_prompt(*, kind: str, path: Path, caption: str | None) -> str:
    caption = (caption or "").strip()
    path_str = str(path.resolve())
    if kind == "photo":
        hint = (
            "Пользователь прислал фото/скан. "
            f"Путь к изображению: {path_str}. "
            "Если это журнал посещаемости — используй PrepareAttendanceFromPhoto "
            "или QuickSessionCapture(attendance_image_path=...). "
            "Если это ведомость с оценками — PrepareGradesFromPhoto "
            "или QuickSessionCapture(grades_image_path=...). "
            "Перед сохранением покажи черновик и спроси подтверждение."
        )
    elif kind == "document":
        hint = (
            "Пользователь прислал файл. "
            f"Путь к файлу: {path_str}. "
            "Для оценок используй PrepareGradesFromInput(file_path=...). "
            "Для шагов сопровождения — PrepareSupportFromInput(file_path=...). "
            "Для пакетного ввода — QuickSessionCapture с grades_file_path/support_file_path."
        )
    elif kind == "voice":
        hint = (
            "Пользователь прислал голосовое сообщение. "
            f"Путь к WAV: {path_str}. "
            "Если это фамилии для посещаемости — PrepareAttendanceFromAudio "
            "или QuickSessionCapture(attendance_audio_path=...). "
            "Если заметка сопровождения — PrepareSupportFromInput(audio_path=...). "
            "Можешь сначала распознать речь и показать расшифровку."
        )
    else:
        hint = f"Пользователь прислал медиафайл: {path_str}"

    if caption:
        return f"{caption}\n\n{hint}"
    return hint


dp = Dispatcher()


@dp.message(Command("start"))
async def cmd_start(message: Message) -> None:
    session = get_user_session(message.from_user.id)
    await message.answer(
        "Мяу! Привет — я «Кот-аналитик».\n\n"
        "Помогаю с посещаемостью, оценками, риском и сопровождением "
        "(текст, фото, файлы, голос).\n\n"
        "Команды:\n"
        "/role teacher|curator|deputy_dean — сменить роль\n"
        "/staff teacher_01|curator_01|curator_02|deputy_01|teacher_02 — профиль\n"
        "/help — справка",
        reply_markup=keyboard_for_role(session.role),
    )


@dp.message(Command("help"))
async def cmd_help(message: Message) -> None:
    session = get_user_session(message.from_user.id)
    await message.answer(
        "Примеры:\n"
        "• «Отсутствуют Петров и Козлов»\n"
        "• фото журнала + подпись «программирование» или «оценки, ИВТ-301»\n"
        "• файл grades.xlsx — «загрузи оценки»\n"
        "• голос: «отметь отсутствующих Иванов Петров»\n"
        "• «кто в зоне риска?»\n"
        "• «сделай PDF-отчёт по группе»\n"
        "• персональный план / рекомендации — просто опишите запрос текстом\n\n"
        "Перед записью в систему кот покажет черновик и спросит подтверждение.",
        reply_markup=keyboard_for_role(session.role),
    )


@dp.message(Command("role"))
async def cmd_role(message: Message, command: CommandObject) -> None:
    session = get_user_session(message.from_user.id)
    arg = (command.args or "").strip().lower()
    if not arg or arg not in ROLE_ALIASES:
        await message.answer(
            "Использование: /role teacher|curator|deputy_dean",
            reply_markup=keyboard_for_role(session.role),
        )
        return
    session.role = ROLE_ALIASES[arg]
    session.staff_id = DEFAULT_STAFF_BY_ROLE.get(session.role)
    session.reset_agent()
    await message.answer(
        f"Роль: {session.role}, профиль: {session.staff_id}",
        reply_markup=keyboard_for_role(session.role),
    )


@dp.message(Command("staff"))
async def cmd_staff(message: Message, command: CommandObject) -> None:
    session = get_user_session(message.from_user.id)
    staff_id = (command.args or "").strip()
    if not staff_id:
        await message.answer(
            "Использование: /staff teacher_01|teacher_02|curator_01|curator_02|deputy_01",
            reply_markup=keyboard_for_role(session.role),
        )
        return
    store = get_store()
    person = store.find_staff(staff_id=staff_id)
    if not person:
        await message.answer(
            f"Профиль не найден: {staff_id}",
            reply_markup=keyboard_for_role(session.role),
        )
        return
    session.role = person["role"]
    session.staff_id = person["id"]
    session.reset_agent()
    await message.answer(
        f"Профиль: {person['full_name']} ({person['role']})",
        reply_markup=keyboard_for_role(session.role),
    )


@dp.message(F.photo)
async def on_photo(message: Message, bot: Bot) -> None:
    session = get_user_session(message.from_user.id)
    photo = message.photo[-1]
    dest = UPLOADS_DIR / f"{message.from_user.id}_{photo.file_unique_id}.jpg"
    caption = (message.caption or "").strip() or None
    await message.answer("Смотрю фото…")
    await download_telegram_file(bot, photo.file_id, dest)

    from source.services.photo_intake import (
        format_grades_draft_reply,
        format_photo_attendance_reply,
        photo_result_ready,
        prepare_from_photo,
        remember_pending_photo,
    )

    image_path = str(dest.resolve())
    await message.answer("Распознаю (OCR)…")
    try:
        kind, result = await asyncio.to_thread(
            prepare_from_photo,
            session.agent.store,
            session.session_id,
            image_path,
            caption,
            prefer_vlm=False,
        )
    except Exception as exc:
        logger.exception("photo OCR intake failed")
        await message.answer(f"Ошибка при разборе фото: {exc}")
        return

    prefer_vlm_used = False
    if not photo_result_ready(result):
        needs_only_text = result.get("status") == "needs_clarification" and not result.get(
            "parsed_preview"
        )
        if not needs_only_text:
            await message.answer("OCR недостаточно, уточняю через Vision (до ~1 мин)…")
            prefer_vlm_used = True
            try:
                kind, result = await asyncio.to_thread(
                    prepare_from_photo,
                    session.agent.store,
                    session.session_id,
                    image_path,
                    caption,
                    prefer_vlm=True,
                )
            except Exception as exc:
                logger.exception("photo VLM intake failed")
                await message.answer(f"Vision не справился: {exc}")
                return

    if photo_result_ready(result):
        session.agent.store.clear_pending_photo(session.session_id)
    else:
        remember_pending_photo(
            session.agent.store,
            session.session_id,
            image_path=image_path,
            kind=kind,
            caption=caption,
            prefer_vlm=prefer_vlm_used or True,
            result=result,
        )

    if kind == "grades":
        await _reply_long(message, format_grades_draft_reply(result, caption=caption))
    else:
        await _reply_long(message, format_photo_attendance_reply(result))


@dp.message(F.document)
async def on_document(message: Message, bot: Bot) -> None:
    session = get_user_session(message.from_user.id)
    doc = message.document
    name = doc.file_name or f"{doc.file_unique_id}.bin"
    dest = UPLOADS_DIR / f"{message.from_user.id}_{name}"
    await message.answer(f"Принял файл «{name}», разбираю…")
    await download_telegram_file(bot, doc.file_id, dest)
    prompt = build_media_prompt(kind="document", path=dest, caption=message.caption)
    try:
        answer = await asyncio.to_thread(session.agent.answer, prompt, session.session_id)
    except Exception as exc:
        logger.exception("document handler failed")
        await message.answer(f"Ошибка при обработке файла: {exc}")
        return
    await _reply_with_outbound_files(
        message, answer, store=session.agent.store, session_id=session.session_id
    )


@dp.message(F.voice)
async def on_voice(message: Message, bot: Bot) -> None:
    session = get_user_session(message.from_user.id)
    voice = message.voice
    ogg_path = UPLOADS_DIR / f"{message.from_user.id}_{voice.file_unique_id}.ogg"
    await message.answer("Слушаю голосовое…")
    await download_telegram_file(bot, voice.file_id, ogg_path)

    # SpeechKit short STT: длинные ролики режем в speech.py; WAV удобен для длительности
    audio_for_stt = ogg_path
    try:
        wav_path = await asyncio.to_thread(convert_ogg_to_wav, ogg_path)
        audio_for_agent = wav_path
        audio_for_stt = wav_path
    except Exception as exc:
        logger.warning("ogg→wav failed, use ogg for STT: %s", exc)
        audio_for_agent = ogg_path

    transcript = ""
    try:
        from source.services.speech import transcribe_short_audio

        if voice.duration and voice.duration > 28:
            await message.answer(
                f"Голосовое ~{voice.duration} с — распознаю по частям, это чуть дольше…"
            )
        transcript = await asyncio.to_thread(transcribe_short_audio, audio_for_stt)
    except Exception as exc:
        logger.exception("STT failed")
        await message.answer(f"Не удалось распознать речь: {exc}")
        return

    # LLM-классификатор разговорных команд (+ эвристика при сбое)
    from source.services.intent_classifier import (
        classify_utterance,
        enrich_transcript_from_classification,
    )
    from source.services.voice_intake import (
        format_attendance_draft_reply,
        format_grades_draft_reply,
        looks_like_attendance,
        looks_like_grades,
        prepare_attendance_from_transcript,
        prepare_grades_from_transcript,
        remember_pending_intake,
    )

    pending = session.agent.store.get_pending_intake(session.session_id)
    context_hint = None
    if pending:
        context_hint = (
            f"Незакрытый ввод kind={pending.get('kind')}, "
            f"фраза: {pending.get('transcript')}, "
            f"ждём: {pending.get('questions')}"
        )

    classified = await asyncio.to_thread(
        classify_utterance, transcript, context_hint=context_hint
    )
    intent = classified.get("intent") or "other"
    enriched = enrich_transcript_from_classification(transcript, classified)

    # сущности из классификатора → в сессию
    updates = {}
    if classified.get("discipline"):
        updates["discipline_name"] = classified["discipline"]
    if classified.get("group"):
        updates["group_scope"] = classified["group"]
    if updates:
        session.agent.store.set_session_context(session.session_id, **updates)

    use_grades = intent == "grades" or (
        intent in {"other", "clarify"} and looks_like_grades(transcript)
    )
    use_attendance = intent == "attendance" or (
        intent in {"other", "clarify"} and looks_like_attendance(transcript)
    )

    if use_grades:
        try:
            result = await asyncio.to_thread(
                prepare_grades_from_transcript,
                session.agent.store,
                session.session_id,
                enriched,
            )
            if result.get("status") == "needs_clarification":
                remember_pending_intake(
                    session.agent.store,
                    session.session_id,
                    kind="grades",
                    transcript=enriched,
                    result=result,
                )
            else:
                session.agent.store.clear_pending_intake(session.session_id)
            await _reply_long(
                message,
                format_grades_draft_reply(result, transcript=transcript),
            )
            return
        except Exception as exc:
            logger.exception("voice grades intake failed")
            await message.answer(f"Не удалось собрать черновик оценок: {exc}")
            return

    if use_attendance:
        try:
            result = await asyncio.to_thread(
                prepare_attendance_from_transcript,
                session.agent.store,
                session.session_id,
                enriched,
            )
            if result.get("status") == "needs_clarification":
                remember_pending_intake(
                    session.agent.store,
                    session.session_id,
                    kind="attendance",
                    transcript=enriched,
                    result=result,
                )
            else:
                session.agent.store.clear_pending_intake(session.session_id)
            await _reply_long(
                message,
                format_attendance_draft_reply(result, transcript=transcript),
            )
            return
        except Exception as exc:
            logger.exception("voice attendance intake failed")
            await message.answer(f"Не удалось собрать черновик: {exc}")
            return

    prompt = (
        f"Расшифровка голосового сообщения пользователя:\n«{transcript}»\n\n"
        f"Классификация: intent={intent}, student={classified.get('student')}, "
        f"grade={classified.get('grade')}, discipline={classified.get('discipline')}.\n\n"
        + build_media_prompt(kind="voice", path=audio_for_agent, caption=None)
        + "\nЕсли речь об оценке — PrepareGradesFromText. "
        "Если посещаемость — PrepareAttendanceFromText. "
        "Если сопровождение — PrepareSupportFromInput. "
        "Не описывай вызов словами — сначала tool, потом краткий ответ с черновиком."
    )
    try:
        answer = await asyncio.to_thread(session.agent.answer, prompt, session.session_id)
    except Exception as exc:
        logger.exception("voice handler failed")
        await message.answer(f"Ошибка при обработке голоса: {exc}")
        return
    if not (answer or "").strip():
        answer = (
            f"Расшифровка: «{transcript}»\n\n"
            "Не удалось автоматически продолжить. Напишите текстом, что сделать "
            "с этой фразой (посещаемость / сопровождение)."
        )
    await _reply_with_outbound_files(
        message, answer, store=session.agent.store, session_id=session.session_id
    )


@dp.message(F.audio)
async def on_audio(message: Message, bot: Bot) -> None:
    """Аудиофайл (не voice bubble) — сохраняем и отдаём агенту."""
    session = get_user_session(message.from_user.id)
    audio = message.audio
    suffix = Path(audio.file_name or "audio.ogg").suffix or ".ogg"
    dest = UPLOADS_DIR / f"{message.from_user.id}_{audio.file_unique_id}{suffix}"
    await message.answer("Принял аудио, обрабатываю…")
    await download_telegram_file(bot, audio.file_id, dest)
    path = dest
    if dest.suffix.lower() in {".ogg", ".opus", ".oga"}:
        try:
            path = await asyncio.to_thread(convert_ogg_to_wav, dest)
        except Exception as exc:
            await message.answer(str(exc))
            return
    prompt = build_media_prompt(kind="voice", path=path, caption=message.caption)
    try:
        answer = await asyncio.to_thread(session.agent.answer, prompt, session.session_id)
    except Exception as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await _reply_with_outbound_files(
        message, answer, store=session.agent.store, session_id=session.session_id
    )


@dp.message(F.text)
async def on_text(message: Message, bot: Bot) -> None:
    session = get_user_session(message.from_user.id)
    text = (message.text or "").strip()
    if not text:
        return

    # Кнопка нижней клавиатуры → развёрнутый запрос агенту
    button_prompt = resolve_button_prompt(text)
    agent_text = button_prompt or text

    if text.strip() == "Оценки":
        from source.services.voice_intake import set_awaiting_input
        from source.services.schedule_service import try_autofill_session_from_schedule

        try_autofill_session_from_schedule(session.agent.store, session.session_id)
        set_awaiting_input(session.agent.store, session.session_id, "grades")
    elif text.strip() == "Посещаемость":
        from source.services.voice_intake import set_awaiting_input
        from source.services.schedule_service import try_autofill_session_from_schedule

        try_autofill_session_from_schedule(session.agent.store, session.session_id)
        set_awaiting_input(session.agent.store, session.session_id, "attendance")
    elif text.strip() == "Расписание":
        from source.services.voice_intake import set_awaiting_input

        set_awaiting_input(session.agent.store, session.session_id, None)

    # Уточнение по незакрытому голосовому/текстовому вводу — до LLM
    from source.services.voice_intake import try_resume_pending_intake

    # При активном уточнении не подменяем короткий ответ пользователя промптом кнопки
    resumed_intake = await asyncio.to_thread(
        try_resume_pending_intake,
        session.agent.store,
        session.session_id,
        text,
    )
    if resumed_intake is not None:
        await _reply_long(message, resumed_intake)
        return

    # Уточнение по незакрытому фото (группа/дисциплина) — до LLM
    from source.services.photo_intake import try_resume_pending_photo

    resumed = await asyncio.to_thread(
        try_resume_pending_photo,
        session.agent.store,
        session.session_id,
        text,
    )
    if resumed is not None:
        await _reply_long(message, resumed)
        return

    lowered = agent_text.lower()
    looks_like_report = any(
        w in lowered
        for w in ("отчёт", "отчет", "pptx", "pdf", "презентац", "дайджест", "кратк")
    )
    if looks_like_report:
        await message.answer("Готовлю отчёт…")
    else:
        await bot.send_chat_action(message.chat.id, action="typing")
    try:
        answer = await asyncio.to_thread(session.agent.answer, agent_text, session.session_id)
    except Exception as exc:
        msg = str(exc).lower()
        stale_chain = (
            "previous response" in msg
            or "status failed" in msg
            or "expected one of" in msg
        )
        if stale_chain:
            logger.warning("Broken model chain — reset agent sessions and retry once")
            try:
                runtime = getattr(session.agent, "runtime", None)
                if runtime is not None and hasattr(runtime, "subagents"):
                    for sub in runtime.subagents.values():
                        if hasattr(sub, "reset"):
                            sub.reset(session.session_id)
                answer = await asyncio.to_thread(
                    session.agent.answer, agent_text, session.session_id
                )
            except Exception as retry_exc:
                logger.exception("text handler retry failed")
                await message.answer(
                    "Сбой цепочки диалога с моделью. Напишите запрос ещё раз "
                    "(или /start)."
                )
                return
        else:
            logger.exception("text handler failed")
            await message.answer(f"Ошибка: {exc}")
            return
    await _reply_with_outbound_files(
        message, answer, store=session.agent.store, session_id=session.session_id
    )


async def main() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit(
            "Не задан TELEGRAM_BOT_TOKEN в .env\n"
            "Создайте бота у @BotFather и добавьте токен в .env"
        )
    if not os.environ.get("folder_id") or not os.environ.get("api_key"):
        raise SystemExit("Нужны folder_id и api_key в .env (как для агента)")

    proxy = (
        os.environ.get("TELEGRAM_PROXY")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("https_proxy")
        or os.environ.get("HTTP_PROXY")
        or os.environ.get("http_proxy")
    )

    session_kwargs: dict = {}
    if proxy:
        try:
            from aiogram.client.session.aiohttp import AiohttpSession

            session_kwargs["session"] = AiohttpSession(proxy=proxy)
            logger.info("Telegram proxy: %s", proxy.split("@")[-1])
        except Exception as exc:
            raise SystemExit(
                f"Не удалось настроить TELEGRAM_PROXY={proxy!r}: {exc}"
            ) from exc

    bot = Bot(token=token, **session_kwargs)
    try:
        me = None
        last_error: Exception | None = None
        for attempt in range(1, 6):
            try:
                me = await bot.get_me()
                break
            except Exception as exc:
                last_error = exc
                wait_s = min(2 ** attempt, 20)
                logger.warning(
                    "Не удалось связаться с api.telegram.org (попытка %s/5): %s. "
                    "Повтор через %s с…",
                    attempt,
                    exc,
                    wait_s,
                )
                await asyncio.sleep(wait_s)
        if me is None:
            hint = (
                "\n\nНе удаётся подключиться к api.telegram.org:443.\n"
                "Частые причины: блокировка Telegram / VPN / антивирус / нестабильный интернет.\n"
                "Если нужен прокси — добавьте в .env, например:\n"
                "  TELEGRAM_PROXY=http://127.0.0.1:7890\n"
                "  # или socks5://user:pass@host:port  (нужен пакет aiohttp-socks)\n"
            )
            raise SystemExit(f"{last_error}{hint}") from last_error

        logger.info("Bot started as @%s", me.username)
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
