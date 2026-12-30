"""Хранилище пользовательских имён веб-публикаций информационных баз."""
import json
import os
import re

from manager.utils.validation import NAME_RE

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PUBLICATION_NAMES_FILE = os.path.join(HERE, "base_publication_names.json")
PUBLICATION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")


def load_base_publication_names():
    try:
        with open(PUBLICATION_NAMES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_base_publication_name(base_name, publication_name):
    base_name = str(base_name or "").strip()
    publication_name = str(publication_name or "").strip()
    if not NAME_RE.fullmatch(base_name):
        raise ValueError("недопустимое имя информационной базы")
    if not publication_name:
        publication_name = base_name
    if not PUBLICATION_NAME_RE.fullmatch(publication_name):
        raise ValueError("имя публикации: 1–63 символа, латинские буквы, цифры, точка, дефис и подчёркивание; первый символ — буква или цифра")
    data = load_base_publication_names()
    for other_base, other_name in data.items():
        if other_base != base_name and str(other_name).lower() == publication_name.lower():
            raise ValueError("это имя веб-публикации уже используется базой «%s»" % other_base)
    if publication_name == base_name:
        data.pop(base_name, None)
    else:
        data[base_name] = publication_name
    tmp = PUBLICATION_NAMES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PUBLICATION_NAMES_FILE)
    return {"ok": True, "name": base_name, "publication_name": publication_name}
