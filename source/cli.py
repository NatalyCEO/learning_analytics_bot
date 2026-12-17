"""Запуск интерактивного чата с Котом-аналитиком."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from source.agent import MyAgent


def main():
    parser = argparse.ArgumentParser(description="Кот-аналитик — мультиагентный чат")
    parser.add_argument(
        "--role",
        choices=["teacher", "curator", "deputy_dean"],
        default="teacher",
        help="Роль пользователя",
    )
    parser.add_argument(
        "--staff-id",
        default=None,
        help="ID сотрудника: teacher_01 / curator_01 / curator_02 / deputy_01",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Показывать маршрутизацию оркестратора",
    )
    args = parser.parse_args()

    agent = MyAgent(role=args.role, staff_id=args.staff_id, verbose=args.verbose)
    agent.store.apply_staff_scope(
        "cli",
        role=args.role,
        staff_id=args.staff_id or agent.staff_id,
    )
    print("Кот-аналитик готов. Введите сообщение (пустая строка — выход).")
    session_id = "cli"

    while True:
        try:
            text = input("\nВы: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nДо встречи!")
            break
        if not text:
            print("До встречи!")
            break
        print("\nКот:", agent.answer(text, session_id=session_id))


if __name__ == "__main__":
    main()
