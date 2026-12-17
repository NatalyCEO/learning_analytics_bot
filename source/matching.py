import re
from difflib import SequenceMatcher
from typing import Any


def normalize_name(value: str) -> str:
    """Нормализация без точек (для сравнения слов)."""
    value = value.lower().strip()
    value = value.replace("ё", "е")
    value = re.sub(r"[^a-zа-я0-9\s-]", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def surname_of(full_name: str) -> str:
    parts = normalize_name(full_name).split()
    return parts[0] if parts else ""


def _looks_like_initial(token: str) -> bool:
    cleaned = token.strip().strip(".")
    return len(cleaned) == 1 and cleaned.isalpha()


def parse_person_name(value: str) -> dict[str, Any]:
    """
    Разбор варианта написания:
    - Фамилия
    - Фамилия Имя [Отчество]
    - Фамилия И. / Фамилия И.О. / Фамилия И О
    """
    raw = (value or "").strip()
    if not raw:
        return {
            "surname": "",
            "given": "",
            "patronymic": "",
            "initials": [],
            "form": "empty",
            "raw": raw,
        }

    # "Иванов И.И." / "Иванов И.." → отдельные инициалы
    spaced = re.sub(r"([A-Za-zА-Яа-яЁё])\.", r"\1 ", raw)
    spaced = re.sub(r"\s+", " ", spaced).strip()
    tokens = spaced.split()
    if not tokens:
        return {
            "surname": "",
            "given": "",
            "patronymic": "",
            "initials": [],
            "form": "empty",
            "raw": raw,
        }

    surname = normalize_name(tokens[0])
    rest = tokens[1:]

    if not rest:
        return {
            "surname": surname,
            "given": "",
            "patronymic": "",
            "initials": [],
            "form": "surname",
            "raw": raw,
        }

    if all(_looks_like_initial(token) for token in rest):
        initials = [normalize_name(token.strip("."))[:1] for token in rest]
        return {
            "surname": surname,
            "given": "",
            "patronymic": "",
            "initials": initials,
            "form": "surname_initials",
            "raw": raw,
        }

    # Смешанный случай: "Иванов И. Иванович" — редко, берём слова + инициалы
    words = []
    initials = []
    for token in rest:
        if _looks_like_initial(token):
            initials.append(normalize_name(token.strip("."))[:1])
        else:
            words.append(normalize_name(token))

    if words and not initials:
        return {
            "surname": surname,
            "given": words[0],
            "patronymic": words[1] if len(words) > 1 else "",
            "initials": [w[:1] for w in words[:2]],
            "form": "surname_name",
            "raw": raw,
        }

    if initials and not words:
        return {
            "surname": surname,
            "given": "",
            "patronymic": "",
            "initials": initials,
            "form": "surname_initials",
            "raw": raw,
        }

    return {
        "surname": surname,
        "given": words[0] if words else "",
        "patronymic": words[1] if len(words) > 1 else "",
        "initials": initials or [w[:1] for w in words[:2]],
        "form": "surname_name",
        "raw": raw,
    }


def _surname_similar(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if left.startswith(right) or right.startswith(left):
        return 0.92
    # Русские падежи: Смирнову/Смирнова ↔ Смирнов, Олегу ↔ Олег
    left_stem = _case_stem(left)
    right_stem = _case_stem(right)
    if left_stem and right_stem and (
        left_stem == right_stem
        or left_stem.startswith(right_stem)
        or right_stem.startswith(left_stem)
    ):
        return 0.9
    return SequenceMatcher(None, left, right).ratio()


def _given_similar(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if left.startswith(right) or right.startswith(left):
        return 0.9
    left_stem = _case_stem(left)
    right_stem = _case_stem(right)
    if left_stem and right_stem and (
        left_stem == right_stem
        or left_stem.startswith(right_stem)
        or right_stem.startswith(left_stem)
    ):
        return 0.88
    return SequenceMatcher(None, left, right).ratio()


def _case_stem(token: str) -> str:
    """Грубая основа слова без типичных русских падежных окончаний."""
    t = (token or "").lower().replace("ё", "е")
    if len(t) < 4:
        return t
    for ending in (
        "ого",
        "ему",
        "ому",
        "ыми",
        "ами",
        "ями",
        "ией",
        "ой",
        "ей",
        "ую",
        "юю",
        "ых",
        "их",
        "ом",
        "ем",
        "у",
        "ю",
        "а",
        "я",
        "ы",
        "и",
        "е",
    ):
        if len(t) > len(ending) + 2 and t.endswith(ending):
            return t[: -len(ending)]
    return t


def score_name_match(query: str, full_name: str) -> float:
    """Оценка совпадения query (из списка) с полным ФИО студента."""
    q = parse_person_name(query)
    f = parse_person_name(full_name)
    if not q["surname"] or not f["surname"]:
        return 0.0

    surname_score = _surname_similar(q["surname"], f["surname"])
    if surname_score < 0.82:
        return surname_score * 0.5

    # 1) Только фамилия
    if q["form"] == "surname":
        return 0.86 + 0.1 * surname_score  # ~0.96 при точной фамилии

    # 2) Фамилия + имя (+ отчество)
    if q["form"] == "surname_name":
        given_score = _given_similar(q["given"], f["given"])
        if given_score < 0.75:
            return 0.35  # фамилия та, имя другое
        score = 0.72 + 0.18 * surname_score + 0.18 * given_score
        if q["patronymic"] and f["patronymic"]:
            pat_score = _given_similar(q["patronymic"], f["patronymic"])
            if pat_score < 0.7:
                return max(0.4, score - 0.25)
            score += 0.08 * pat_score
        return min(0.99, score)

    # 3) Фамилия + инициалы
    if q["form"] == "surname_initials":
        expected = []
        if f["given"]:
            expected.append(f["given"][:1])
        if f["patronymic"]:
            expected.append(f["patronymic"][:1])
        if not expected:
            expected = f["initials"]

        query_initials = q["initials"]
        if not query_initials:
            return 0.86 + 0.1 * surname_score

        # Сверяем по порядку: И. → имя; И.О. → имя+отчество
        matched = 0
        for idx, initial in enumerate(query_initials):
            if idx < len(expected) and initial == expected[idx]:
                matched += 1
            else:
                return 0.35  # инициалы не совпали

        if matched == 0:
            return 0.35
        return min(0.98, 0.88 + 0.05 * matched + 0.05 * surname_score)

    # fallback
    return max(
        surname_score * 0.9,
        SequenceMatcher(None, normalize_name(query), normalize_name(full_name)).ratio(),
    )


def find_name_candidates(
    query: str,
    candidates: list[dict],
    threshold: float = 0.72,
    close_gap: float = 0.08,
) -> list[dict]:
    """Кандидаты выше порога; однофамильцы при только фамилии — неоднозначность."""
    parsed_query = parse_person_name(query)
    scored: list[dict] = []

    for candidate in candidates:
        full_name = candidate.get("full_name", "")
        score = score_name_match(query, full_name)
        if score < threshold:
            continue
        scored.append(
            {
                **candidate,
                "match_score": round(score, 3),
                "matched_as": parsed_query["form"],
            }
        )

    if not scored:
        return []

    scored.sort(key=lambda item: item["match_score"], reverse=True)

    # Только фамилия + несколько человек с этой фамилией → уточнение
    if parsed_query["form"] == "surname":
        same_surname = [
            item
            for item in scored
            if surname_of(item.get("full_name", "")) == parsed_query["surname"]
        ]
        if len(same_surname) > 1:
            return same_surname

    # Если есть имя/инициалы — предпочитаем единственного явного лидера
    best = scored[0]["match_score"]
    close = [item for item in scored if best - item["match_score"] <= close_gap]
    if len(close) > 1 and parsed_query["form"] != "surname":
        # при инициалах/имени близкие score с разными людьми — тоже уточнение
        return close
    return [scored[0]] if len(close) == 1 or parsed_query["form"] != "surname" else close


def match_student_name(query: str, candidates: list[dict], threshold: float = 0.72) -> dict | None:
    found = find_name_candidates(query, candidates, threshold=threshold)
    if len(found) == 1:
        return found[0]
    return None


def match_many_names(
    names: list[str],
    candidates: list[dict],
    threshold: float = 0.72,
) -> list[dict]:
    results = []
    for raw_name in names:
        raw_name = raw_name.strip()
        if not raw_name:
            continue
        found = find_name_candidates(raw_name, candidates, threshold=threshold)
        if len(found) == 1:
            results.append({"input": raw_name, "student": found[0], "status": "matched"})
        elif len(found) > 1:
            results.append(
                {
                    "input": raw_name,
                    "student": None,
                    "candidates": found,
                    "status": "ambiguous",
                }
            )
        else:
            results.append({"input": raw_name, "student": None, "status": "unmatched"})
    return results
