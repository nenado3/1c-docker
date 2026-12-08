#!/bin/bash
# Создаёт ярлык «Менеджер 1С» на рабочем столе и в меню приложений MATE.
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
GUI_SCRIPT="$PROJECT_DIR/gui.sh"

if [[ ! -x "$GUI_SCRIPT" ]]; then
    echo "ОШИБКА: не найден исполняемый gui.sh: $GUI_SCRIPT" >&2
    exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
    echo "ОШИБКА: требуется python3." >&2
    exit 1
fi

DESKTOP_DIR="${XDG_DESKTOP_DIR:-}"
if [[ -z "$DESKTOP_DIR" ]] && command -v xdg-user-dir >/dev/null 2>&1; then
    DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
fi
if [[ -z "$DESKTOP_DIR" ]]; then
    if [[ -d "$HOME/Рабочий стол" || ! -d "$HOME/Desktop" ]]; then
        DESKTOP_DIR="$HOME/Рабочий стол"
    else
        DESKTOP_DIR="$HOME/Desktop"
    fi
fi

mkdir -p "$DESKTOP_DIR" "$HOME/.local/share/applications"
DESKTOP_FILE="$DESKTOP_DIR/Менеджер 1С.desktop"
APP_FILE="$HOME/.local/share/applications/manager-1c.desktop"

python3 - "$GUI_SCRIPT" "$DESKTOP_FILE" "$APP_FILE" <<'PY'
import os
import sys

gui_script, desktop_file, app_file = sys.argv[1:4]

def quote_exec_arg(value):
    value = value.replace("\\", "\\\\").replace('"', '\\"')
    value = value.replace(chr(96), "\\`").replace("$", "\\$")
    value = value.replace("%", "%%")
    return '"' + value + '"'

content = "\n".join([
    "[Desktop Entry]",
    "Version=1.0",
    "Type=Application",
    "Name=Менеджер 1С",
    "Comment=Запуск веб-панели управления 1С Docker",
    "Exec=/bin/bash " + quote_exec_arg(gui_script),
    "Icon=web-browser",
    "Terminal=false",
    "StartupNotify=true",
    "Categories=System;Development;",
    "",
])

for path in (desktop_file, app_file):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    os.chmod(path, 0o755)
PY

if command -v gio >/dev/null 2>&1; then
    gio set "$DESKTOP_FILE" metadata::trusted true 2>/dev/null || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi

echo "Ярлык создан: $DESKTOP_FILE"
echo "Приложение добавлено в меню: $APP_FILE"
echo "Обновите рабочий стол клавишей F5, если ярлык не появился сразу."
