#!/usr/bin/env bash
# Открывает веб-панель 1С. Если системная служба уже работает — использует её,
# не создавая второй экземпляр. Если служба установлена, но остановлена — запускает её.
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
MANAGER_DIR="$PROJECT_DIR/1c-manager"
SERVICE="${MANAGER_SERVICE:-1c-manager.service}"

command -v python3 >/dev/null 2>&1 || {
  echo "ОШИБКА: нужен python3 (sudo dnf install python3)" >&2
  exit 1
}

# Аргументы командной строки оставляют прежний режим ручного запуска
# (например, ./gui.sh --port 9000).
if (($# > 0)); then
  cd "$PROJECT_DIR"
  exec python3 "$MANAGER_DIR/app.py" "$@"
fi

if command -v systemctl >/dev/null 2>&1 && systemctl cat "$SERVICE" >/dev/null 2>&1; then
  if ! systemctl is-active --quiet "$SERVICE"; then
    echo "Веб-панель остановлена. Запускаю службу $SERVICE..."
    sudo systemctl start "$SERVICE"
  fi

  # Токен генерируется при старте приложения. Берём последнюю ссылку из
  # журнала действующей службы, не печатая секрет в терминал.
  URL=""
  for _ in {1..30}; do
    # Берём URL целиком из последней строки запуска службы: адрес, порт и токен.
    URL="$(journalctl -u "$SERVICE" -o cat --no-pager 2>/dev/null \
      | sed -nE 's/.*(https?:\\/\\/[^[:space:]]+).*/\\1/p' \
      | tail -n 1 | sed 's/[),;.]$//' || true)"
    [[ "$URL" == http://* && "$URL" == *'?token='* ]] && break
    URL=""
    sleep 1
  done

  if [[ -z "$URL" ]]; then
    echo "ОШИБКА: служба $SERVICE работает, но ссылка панели не найдена в журнале." >&2
    echo "Проверьте: sudo journalctl -u $SERVICE -n 30 --no-pager" >&2
    exit 1
  fi

  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 &
  else
    echo "ОШИБКА: не найдена команда xdg-open для открытия браузера." >&2
    exit 1
  fi
  exit 0
fi

# Совместимость с установками без systemd-службы.
cd "$PROJECT_DIR"
exec python3 "$MANAGER_DIR/app.py"
