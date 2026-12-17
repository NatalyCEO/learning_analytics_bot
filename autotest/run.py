"""Запуск MyAgent на autotest/test.json с ролями по зоне ответственности.

Один вызов: python autotest/run.py

Роли кейса задаются полем roles (иначе all):
  - teacher — посещаемость, оценки, расписание пар и заметки к паре;
  - curator, deputy_dean — задачи, история/план сопровождения;
  - deputy_dean — управленческий дайджест;
  - all — общие сценарии (приветствие, риск, зона ответственности).

Кейсы расписания лучше фиксировать датой (on_date), чтобы не зависеть от дня недели запуска.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
AUTOTEST_DIR = Path(__file__).resolve().parent
TEST_PATH = AUTOTEST_DIR / "test.json"
MEDIA_DIR = AUTOTEST_DIR / "data" / "samples" / "media"

ALL_ROLES = ("teacher", "curator", "deputy_dean")


def _normalize(text: str) -> str:
    return " ".join((text or "").lower().replace("ё", "е").split())


def _as_str_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _parse_case_roles(case: dict) -> list[str]:
    raw = case.get("roles", "all")
    if raw is None or (isinstance(raw, str) and raw.strip().lower() in {"", "all"}):
        return list(ALL_ROLES)
    if isinstance(raw, str):
        items = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    else:
        items = [str(x).strip() for x in raw if str(x).strip()]
    aliases = {
        "teacher": "teacher",
        "преподаватель": "teacher",
        "curator": "curator",
        "куратор": "curator",
        "deputy_dean": "deputy_dean",
        "deputy": "deputy_dean",
        "dean": "deputy_dean",
        "зам": "deputy_dean",
    }
    roles: list[str] = []
    for item in items:
        role = aliases.get(item.lower().replace("-", "_"), item.lower().replace("-", "_"))
        if role not in ALL_ROLES:
            raise ValueError(f"Неизвестная роль «{item}» в кейсе")
        if role not in roles:
            roles.append(role)
    return roles or list(ALL_ROLES)


def _resolve_media_path(raw: str | None) -> Path | None:
    if not raw or not str(raw).strip():
        return None
    path = Path(str(raw).strip())
    candidates = []
    if path.is_absolute():
        candidates.append(path)
    else:
        candidates.extend(
            [
                ROOT / path,
                AUTOTEST_DIR / path,
                MEDIA_DIR / path.name,
            ]
        )
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    raise FileNotFoundError(f"Медиафайл не найден: {raw}")


def _build_input(case: dict) -> str:
    """Текст + опциональные медиа-подсказки в стиле Telegram-бота."""
    text = (case.get("input") or "").strip()
    parts: list[str] = []
    if text:
        parts.append(text)

    image = _resolve_media_path(case.get("image_path"))
    audio = _resolve_media_path(case.get("audio_path"))
    file_path = _resolve_media_path(case.get("file_path"))

    if image is not None:
        parts.append(
            "Пользователь прислал фото/скан. "
            f"Путь к изображению: {image}. "
            "Если это журнал посещаемости — используй PrepareAttendanceFromPhoto "
            "или QuickSessionCapture(attendance_image_path=...). "
            "Если это ведомость с оценками — PrepareGradesFromPhoto "
            "или QuickSessionCapture(grades_image_path=...). "
            "Перед сохранением покажи черновик и спроси подтверждение."
        )
    if audio is not None:
        parts.append(
            "Пользователь прислал голосовое сообщение. "
            f"Путь к WAV: {audio}. "
            "Если это фамилии для посещаемости — PrepareAttendanceFromAudio "
            "или QuickSessionCapture(attendance_audio_path=...). "
            "Если заметка сопровождения — PrepareSupportFromInput(audio_path=...). "
            "Можешь сначала распознать речь и показать расшифровку."
        )
    if file_path is not None:
        parts.append(
            "Пользователь прислал файл. "
            f"Путь к файлу: {file_path}. "
            "Для оценок используй PrepareGradesFromInput(file_path=...). "
            "Для шагов сопровождения — PrepareSupportFromInput(file_path=...). "
            "Для пакетного ввода — QuickSessionCapture с grades_file_path/support_file_path."
        )

    if not parts:
        raise ValueError("В кейсе нет input и медиа-полей")
    return "\n\n".join(parts)


def _merge_expectations(case: dict, role: str) -> dict:
    by_role = case.get("expected_by_role") or {}
    role_spec = by_role.get(role) if isinstance(by_role, dict) else None
    if not isinstance(role_spec, dict):
        role_spec = {}

    must = _as_str_list(case.get("expected_output")) + _as_str_list(
        case.get("expected_contains")
    )
    must += _as_str_list(role_spec.get("expected_output")) + _as_str_list(
        role_spec.get("expected_contains")
    )

    any_needles = _as_str_list(case.get("expected_contains_any")) + _as_str_list(
        role_spec.get("expected_contains_any")
    )

    forbidden = _as_str_list(case.get("expected_not_contains")) + _as_str_list(
        role_spec.get("expected_not_contains")
    )

    def _uniq(items: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in items:
            key = _normalize(item)
            if key not in seen:
                seen.add(key)
                out.append(item)
        return out

    return {
        "must": _uniq(must),
        "any": _uniq(any_needles),
        "forbidden": _uniq(forbidden),
    }


def _check_output(output: str, case: dict, role: str) -> tuple[bool, str]:
    spec = _merge_expectations(case, role)
    if not spec["must"] and not spec["any"] and not spec["forbidden"]:
        return True, "no expectation"

    hay = _normalize(output)
    details: list[str] = []

    missing = [n for n in spec["must"] if _normalize(n) not in hay]
    if missing:
        return False, "missing all-of: " + "; ".join(missing)

    if spec["any"]:
        if not any(_normalize(n) in hay for n in spec["any"]):
            return False, "missing any-of: " + " | ".join(spec["any"])
        details.append("any-of ok")

    banned = [n for n in spec["forbidden"] if _normalize(n) in hay]
    if banned:
        return False, "forbidden: " + "; ".join(banned)

    if spec["must"]:
        details.append(f"all-of ok ({len(spec['must'])})")
    return True, ", ".join(details) or "ok"


def main() -> int:
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    load_dotenv(ROOT / ".env")
    if not os.environ.get("folder_id") or not os.environ.get("api_key"):
        print(
            "ERROR: нужны переменные окружения folder_id и api_key",
            file=sys.stderr,
            flush=True,
        )
        return 2

    from source.agent import MyAgent

    tests = json.loads(TEST_PATH.read_text(encoding="utf-8"))
    agents = {role: MyAgent(role=role, verbose=False) for role in ALL_ROLES}

    failed = 0
    total = 0
    run_index = 0
    planned = 0
    for case in tests:
        planned += len(_parse_case_roles(case))

    print(f"Roles default: {', '.join(ALL_ROLES)}", flush=True)
    print(f"Cases: {len(tests)} (planned runs: {planned})", flush=True)
    print(flush=True)

    for case_index, case in enumerate(tests, start=1):
        try:
            roles = _parse_case_roles(case)
            input_text = _build_input(case)
        except (ValueError, FileNotFoundError) as exc:
            run_index += 1
            total += 1
            failed += 1
            print(f"=== TEST {run_index} | case {case_index} | SETUP FAIL ===", flush=True)
            print(f"[EXCEPTION] {type(exc).__name__}: {exc}", flush=True)
            print("RESULT: FAIL (setup)", flush=True)
            print(flush=True)
            continue

        media_bits = []
        for key in ("image_path", "audio_path", "file_path"):
            if case.get(key):
                media_bits.append(f"{key}={case[key]}")
        media_note = (" | " + ", ".join(media_bits)) if media_bits else ""

        for role in roles:
            run_index += 1
            total += 1
            session_id = f"autotest-{role}-{case_index}"
            agent = agents[role]

            print(
                f"=== TEST {run_index} | case {case_index}/{len(tests)} "
                f"| role={role}{media_note} ===",
                flush=True,
            )
            print("INPUT:", flush=True)
            print(input_text, flush=True)
            print("OUTPUT:", flush=True)
            try:
                output = agent.answer(input_text, session_id=session_id)
            except Exception as exc:  # noqa: BLE001
                output = f"[EXCEPTION] {type(exc).__name__}: {exc}"
                failed += 1
                print(output, flush=True)
                print("RESULT: FAIL (exception)", flush=True)
                print(flush=True)
                continue

            print(output, flush=True)
            ok, detail = _check_output(output, case, role)
            if ok:
                print(f"RESULT: PASS ({detail})", flush=True)
            else:
                failed += 1
                print(f"RESULT: FAIL ({detail})", flush=True)
            print(flush=True)

    passed = total - failed
    print(f"=== SUMMARY: {passed}/{total} passed ===", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
