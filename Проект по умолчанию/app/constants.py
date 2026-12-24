"""Справочники, переводы и общие константы приложения."""

from __future__ import annotations

import re
import unicodedata

SOURCE_NAME = "UFC.com"
SOURCE_URL = "https://www.ufc.com"
SOURCE_LABEL = "Официальный сайт UFC"

# Официальные английские названия дивизионов -> русские подписи.
DIVISIONS: dict[str, dict[str, str]] = {
    "Flyweight": {"ru": "Наилегчайший вес", "short": "Наилегчайший", "limit": "до 57 кг"},
    "Bantamweight": {"ru": "Легчайший вес", "short": "Легчайший", "limit": "до 61 кг"},
    "Featherweight": {"ru": "Полулегчайший вес", "short": "Полулегчайший", "limit": "до 66 кг"},
    "Lightweight": {"ru": "Лёгкий вес", "short": "Лёгкий", "limit": "до 70 кг"},
    "Welterweight": {"ru": "Полусредний вес", "short": "Полусредний", "limit": "до 77 кг"},
    "Middleweight": {"ru": "Средний вес", "short": "Средний", "limit": "до 84 кг"},
    "Light Heavyweight": {"ru": "Полутяжёлый вес", "short": "Полутяжёлый", "limit": "до 93 кг"},
    "Heavyweight": {"ru": "Тяжёлый вес", "short": "Тяжёлый", "limit": "до 120 кг"},
    "Women's Strawweight": {"ru": "Женский минимальный вес", "short": "Жен. минимальный", "limit": "до 52 кг"},
    "Women's Flyweight": {"ru": "Женский наилегчайший вес", "short": "Жен. наилегчайший", "limit": "до 57 кг"},
    "Women's Bantamweight": {"ru": "Женский легчайший вес", "short": "Жен. легчайший", "limit": "до 61 кг"},
    "Women's Featherweight": {"ru": "Женский полулёгкий вес", "short": "Жен. полулёгкий", "limit": "до 66 кг"},
    "Catch Weight": {"ru": "Промежуточный вес", "short": "Промежуточный", "limit": "договорной вес"},
    "Catchweight": {"ru": "Промежуточный вес", "short": "Промежуточный", "limit": "договорной вес"},
    "Open Weight": {"ru": "Открытая весовая категория", "short": "Открытый вес", "limit": ""},
    "Strawweight": {"ru": "Минимальный вес", "short": "Минимальный", "limit": "до 52 кг"},
}

# Группы рейтингов UFC -> метаданные.
RANKING_GROUPS: dict[str, dict[str, str | None]] = {
    "Men's Pound-for-Pound Top Rank": {
        "slug": "p4p-men",
        "category": "p4p",
        "gender": "men",
        "weight_class": None,
        "ru": "Мужской рейтинг P4P",
        "short": "Мужской P4P",
        "ru_short": "Мужской P4P",
    },
    "Women's Pound-for-Pound Top Rank": {
        "slug": "p4p-women",
        "category": "p4p",
        "gender": "women",
        "weight_class": None,
        "ru": "Женский рейтинг P4P",
        "short": "Женский P4P",
        "ru_short": "Женский P4P",
    },
    "Flyweight": {
        "slug": "flyweight",
        "category": "division",
        "gender": "men",
        "weight_class": "Flyweight",
        "ru": "Наилегчайший вес",
        "short": "Наилегчайший",
        "ru_short": "Наилегчайший",
    },
    "Bantamweight": {
        "slug": "bantamweight",
        "category": "division",
        "gender": "men",
        "weight_class": "Bantamweight",
        "ru": "Легчайший вес",
        "short": "Легчайший",
        "ru_short": "Легчайший",
    },
    "Featherweight": {
        "slug": "featherweight",
        "category": "division",
        "gender": "men",
        "weight_class": "Featherweight",
        "ru": "Полулегчайший вес",
        "short": "Полулегчайший",
        "ru_short": "Полулегчайший",
    },
    "Lightweight": {
        "slug": "lightweight",
        "category": "division",
        "gender": "men",
        "weight_class": "Lightweight",
        "ru": "Лёгкий вес",
        "short": "Лёгкий",
        "ru_short": "Лёгкий",
    },
    "Welterweight": {
        "slug": "welterweight",
        "category": "division",
        "gender": "men",
        "weight_class": "Welterweight",
        "ru": "Полусредний вес",
        "short": "Полусредний",
        "ru_short": "Полусредний",
    },
    "Middleweight": {
        "slug": "middleweight",
        "category": "division",
        "gender": "men",
        "weight_class": "Middleweight",
        "ru": "Средний вес",
        "short": "Средний",
        "ru_short": "Средний",
    },
    "Light Heavyweight": {
        "slug": "light-heavyweight",
        "category": "division",
        "gender": "men",
        "weight_class": "Light Heavyweight",
        "ru": "Полутяжёлый вес",
        "short": "Полутяжёлый",
        "ru_short": "Полутяжёлый",
    },
    "Heavyweight": {
        "slug": "heavyweight",
        "category": "division",
        "gender": "men",
        "weight_class": "Heavyweight",
        "ru": "Тяжёлый вес",
        "short": "Тяжёлый",
        "ru_short": "Тяжёлый",
    },
    "Women's Strawweight": {
        "slug": "womens-strawweight",
        "category": "division",
        "gender": "women",
        "weight_class": "Women's Strawweight",
        "ru": "Женский минимальный вес",
        "short": "Жен. минимальный",
        "ru_short": "Женский минимальный",
    },
    "Women's Flyweight": {
        "slug": "womens-flyweight",
        "category": "division",
        "gender": "women",
        "weight_class": "Women's Flyweight",
        "ru": "Женский наилегчайший вес",
        "short": "Жен. наилегчайший",
        "ru_short": "Женский наилегчайший",
    },
    "Women's Bantamweight": {
        "slug": "womens-bantamweight",
        "category": "division",
        "gender": "women",
        "weight_class": "Women's Bantamweight",
        "ru": "Женский легчайший вес",
        "short": "Жен. легчайший",
        "ru_short": "Женский легчайший",
    },
    "Women's Featherweight": {
        "slug": "womens-featherweight",
        "category": "division",
        "gender": "women",
        "weight_class": "Women's Featherweight",
        "ru": "Женский полулёгкий вес",
        "short": "Жен. полулёгкий",
        "ru_short": "Женский полулёгкий",
    },
}

DIVISION_ORDER = [
    "Flyweight",
    "Bantamweight",
    "Featherweight",
    "Lightweight",
    "Welterweight",
    "Middleweight",
    "Light Heavyweight",
    "Heavyweight",
    "Women's Strawweight",
    "Women's Flyweight",
    "Women's Bantamweight",
]

METHODS_RU = {
    "KO/TKO": "Нокаут / TKO",
    "KO": "Нокаут",
    "TKO": "Технический нокаут",
    "TKO - Doctor's Stoppage": "TKO — остановка врачом",
    "Submission": "Сабмишен",
    "SUB": "Сабмишен",
    "DEC": "Решение судей",
    "Decision": "Решение судей",
    "Decision - Unanimous": "Единогласное решение",
    "Decision - Split": "Раздельное решение",
    "Decision - Majority": "Решение большинства",
    "DQ": "Дисквалификация",
    "Draw": "Ничья",
    "No Contest": "Несостоявшийся бой",
    "Overturned": "Результат отменён",
}

OUTCOME_RU = {
    "win": "Победа",
    "loss": "Поражение",
    "draw": "Ничья",
    "nc": "Несостоявшийся",
}

MONTHS_GEN = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
]

MONTHS_SHORT = [
    "янв",
    "фев",
    "мар",
    "апр",
    "мая",
    "июн",
    "июл",
    "авг",
    "сен",
    "окт",
    "ноя",
    "дек",
]

WEEKDAYS_RU = [
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
]

# Русские варианты написания популярных бойцов для поиска.
POPULAR_ALIASES: dict[str, list[str]] = {
    "islam-makhachev": ["ислам махачев", "махачев"],
    "khabib-nurmagomedov": ["хабиб нурмагомедов", "нурмагомедов", "хабиб"],
    "conor-mcgregor": ["конор макгрегор", "макгрегор", "конор"],
    "ilia-topuria": ["илия топурия", "топурия"],
    "alex-pereira": ["алекс перейра", "перейра"],
    "israel-adesanya": ["исраэль адэсанья", "адесанья", "адэсанья"],
    "jon-jones": ["джон джонс", "джонс"],
    "sean-omalley": ["шон омалли", "омалли", "о'малли"],
    "sean-strickland": ["шон стрикленд", "стрикленд"],
    "justin-gaethje": ["джастин гэтжи", "гэтжи", "гаетжи"],
    "dustin-poirier": ["дастин порье", "порье"],
    "charles-oliveira": ["чарльз оливейра", "оливейра"],
    "max-holloway": ["макс холлоуэй", "холлоуэй", "холловей"],
    "alexander-volkanovski": ["александр волкановски", "волкановски"],
    "petr-yan": ["петр ян", "пётр ян", "ян"],
    "merab-dvalishvili": ["мераб двалишвили", "двалишвили"],
    "Khamzat-chimaev": ["хамзат чимаев", "чимаев"],
    "khamzat-chimaev": ["хамзат чимаев", "чимаев"],
    "arman-tsarukyan": ["арман царукян", "царукян"],
    "magomed-ankalaev": ["магомед анкалаев", "анкалаев"],
    "tom-aspinall": ["том аспиналл", "аспиналл", "аспинал"],
    "ciryl-gane": ["сирил ган", "ган"],
    "francis-ngannou": ["франсис нганну", "нганну"],
    "stipe-miocic": ["стипе миочич", "миочич"],
    "daniel-cormier": ["дэниел кормье", "кормье"],
    "amanda-nunes": ["аманда нуньес", "нуньес"],
    "valentina-shevchenko": ["валентина шевченко", "шевченко"],
    "kayla-harrison": ["кайла харрисон", "харрисон"],
    "zhang-weili": ["чжан вэйли", "вэйли"],
    "rose-namajunas": ["роуз намаюнас", "намаюнас"],
    "joanna-jedrzejczyk": ["йоанна енджейчик", "енджейчик"],
    "cain-velasquez": ["кейн веласкес", "веласкес"],
    "brock-lesnar": ["брок леснар", "леснар"],
    "georges-st-pierre": ["жорж сен-пьер", "сен-пьер", "gsp"],
    "anderson-silva": ["андерсон силва", "силва"],
    "jose-aldo": ["жозе алдо", "алдо"],
    "demetrious-johnson": ["деметриус джонсон", "могучий мышонок"],
}


def division_ru(name: str | None, short: bool = False) -> str:
    """Русская подпись дивизиона по английскому названию UFC."""
    if not name:
        return "Дивизион не указан"
    key = name.strip()
    # Иногда в названии встречается суффикс Division.
    if key.endswith(" Division"):
        key = key[: -len(" Division")]
    info = DIVISIONS.get(key)
    if info:
        return info["short"] if short else info["ru"]
    return key


def division_info(name: str | None) -> dict[str, str]:
    if not name:
        return {"ru": "Дивизион не указан", "short": "—", "limit": "", "slug": ""}
    key = name.strip()
    if key.endswith(" Division"):
        key = key[: -len(" Division")]
    info = dict(DIVISIONS.get(key, {"ru": key, "short": key, "limit": ""}))
    info["slug"] = re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")
    return info


def ranking_group_info(group_name: str) -> dict[str, str | None]:
    meta = RANKING_GROUPS.get(group_name)
    if meta:
        return dict(meta)
    # Неизвестная группа: не роняем синхронизацию.
    slug = re.sub(r"[^a-z0-9]+", "-", group_name.lower()).strip("-")
    is_women = group_name.lower().startswith("women")
    return {
        "slug": slug,
        "category": "p4p" if "pound" in group_name.lower() else "division",
        "gender": "women" if is_women else "men",
        "weight_class": group_name,
        "ru": group_name,
        "short": group_name,
        "ru_short": group_name,
    }


def method_ru(method: str | None) -> str:
    if not method:
        return "—"
    m = method.strip()
    if m in METHODS_RU:
        return METHODS_RU[m]
    # Иногда метод приходит с уточнением: "KO/TKO (Punches)".
    for key, value in METHODS_RU.items():
        if m.startswith(key):
            return value + m[len(key):]
    return m


def split_name_parts(name: str) -> tuple[str, str]:
    parts = name.strip().split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def normalize_text(value: str | None) -> str:
    """Нормализация для поиска: нижний регистр, без диакритики и лишних знаков."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKD", value)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("’", "'").replace("`", "'")
    text = text.replace("'", "").replace("-", " ")
    text = re.sub(r"[^a-z0-9а-яё ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


_CYRILLIC_TO_LATIN = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def transliterate_ru(text: str) -> str:
    """Упрощённая транслитерация русского запроса в латиницу для поиска."""
    t = normalize_text(text)
    if not re.search(r"[а-яё]", t):
        return t
    # Частые окончания имён: Топурия -> Topuria, Оливейра -> Oliveira.
    t = t.replace("ия", "ia").replace("ий", "iy")
    return "".join(_CYRILLIC_TO_LATIN.get(ch, ch) for ch in t)


def build_search_key(name: str, nickname: str | None, slug: str, aliases: list[str] | None = None) -> str:
    parts = [name or "", nickname or "", slug.replace("-", " ")]
    if aliases:
        parts.extend(aliases)
    return normalize_text(" ".join(parts))


def aliases_for(slug: str) -> list[str]:
    return POPULAR_ALIASES.get(slug, [])
