#!/bin/bash
set -e

BIN="/opt/1cv8/current"

if [ ! -x "${BIN}/ragent" ]; then
    echo "ragent не найден в ${BIN}. Содержимое /opt/1cv8/:" >&2
    ls -laR /opt/1cv8/ >&2 || true
    exit 1
fi

if ls /var/1C/licenses/*.lic >/dev/null 2>&1; then
    echo "Найдены файлы лицензий:"; ls -la /var/1C/licenses/
else
    echo "ВНИМАНИЕ: в /var/1C/licenses нет .lic файлов. Получите лицензию клиентом (1c-client: ./license.sh activate)" >&2
fi

# Apache запускается от root, рабочие процессы — от usr1cv8.
# HTTP-конфигурация Apache сохраняется в apache-config volume.
mkdir -p /var/www/onec /var/run/apache2 /var/lock/apache2 /etc/apache2/ssl
chown -R usr1cv8:grp1cv8 /var/www/onec

a2enmod rewrite headers >/dev/null

# Конфигурация Apache хранится в постоянном volume apache-config.
# После смены версии 1С webinst оставляет в ней абсолютный путь к wsap24.so
# от предыдущей платформы. Переводим ссылку на /opt/1cv8/current, чтобы
# публикации баз переживали обновление версии платформы.
if [[ -f "${BIN}/wsap24.so" ]]; then
    while IFS= read -r -d '' conf; do
        sed -i -E 's#/opt/1cv8/[^[:space:]"]*/wsap24\.so#/opt/1cv8/current/wsap24.so#g' "$conf"
    done < <(find /etc/apache2 -type f -print0)
else
    echo "ВНИМАНИЕ: ${BIN}/wsap24.so не найден. Проверьте установку компонента ws для платформы ${ONEC_VERSION:-unknown}." >&2
fi

# Apache работает только по HTTP: отключаем SSL-модуль, HTTPS-сайты и старые HTTPS-конфиги
# в том числе из постоянного тома apache-config.
a2dissite 000-default default-ssl >/dev/null 2>&1 || true
a2disconf onec-https ssl >/dev/null 2>&1 || true
a2dismod ssl >/dev/null 2>&1 || true
rm -f /etc/apache2/conf-enabled/onec-https.conf /etc/apache2/conf-available/onec-https.conf
rm -f /etc/apache2/sites-enabled/default-ssl.conf
# Перезаписываем ports.conf, чтобы старый том не оставил Listen 443.
cat > /etc/apache2/ports.conf <<'APACHE_PORTS'
Listen 80
APACHE_PORTS
printf 'ServerName localhost\n' > /etc/apache2/conf-available/servername.conf
a2enconf servername >/dev/null

cat > /etc/apache2/conf-available/onec-http.conf <<'APACHE_HTTP'
<VirtualHost *:80>
    ServerName localhost
    DocumentRoot /var/www/onec
    <Directory /var/www/onec>
        Options FollowSymLinks
        AllowOverride None
        Require all granted
    </Directory>
</VirtualHost>
APACHE_HTTP

a2enconf onec-http >/dev/null
apache2ctl configtest
if [[ "${1:-}" == "--configure-apache-only" ]]; then
    exit 0
fi
apache2ctl -k start

# RAS доступен только на localhost хоста через проброс 127.0.0.1:1545.
"${BIN}/ras" cluster --port=1545 &

# Агент сервера запускается от отдельного системного пользователя 1С.
exec runuser -u usr1cv8 -- "${BIN}/ragent" \
    -d /home/usr1cv8/.1cv8 \
    -port 1540 \
    -regport 1541 \
    -range 1560:1591 \
    -seclev 0 \
    -pingPeriod 1000 \
    -pingTimeout 5000
