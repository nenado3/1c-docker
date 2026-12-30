"""Хранилище пользовательских описаний информационных баз."""
import json
import os

from manager.utils.validation import NAME_RE

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BASE_DESCRIPTIONS_FILE = os.path.join(HERE, "base_descriptions.json")

def load_base_descriptions():
    try:
        with open(BASE_DESCRIPTIONS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_base_description(name, description):
    name = str(name or "").strip()
    description = str(description or "").strip()
    if not NAME_RE.fullmatch(name):
        raise ValueError("недопустимое имя информационной базы")
    if len(description) > 1000 or any(ord(ch) < 32 and ch not in "\n\t" for ch in description):
        raise ValueError("описание должно быть не длиннее 1000 символов и не содержать управляющих символов")
    data = load_base_descriptions()
    if description:
        data[name] = description
    else:
        data.pop(name, None)
    tmp = BASE_DESCRIPTIONS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, BASE_DESCRIPTIONS_FILE)
    return {"ok": True, "name": name}
