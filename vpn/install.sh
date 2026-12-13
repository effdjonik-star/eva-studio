#!/usr/bin/env bash
# Свой VPN-сервер (Xray, VLESS + Reality) на чистом VPS с Ubuntu или Debian.
#
# Установка (под root):
#   curl -fsSL https://raw.githubusercontent.com/effdjonik-star/eva-studio/main/vpn/install.sh | bash
# Если вы вошли не под root, замените в конце «bash» на «sudo bash».
#
# Или скопируйте на сервер файлы install.sh и check.html и запустите: bash install.sh
#
# Повторный запуск безопасен: ключи сохраняются, ссылка для телефона не меняется.
# Показать ссылку ещё раз: cat /usr/local/etc/xray/link.txt
#
# Страница-проверка (check.html) ставится на сам сервер и открывается с телефона
# только через этот VPN, по адресу http://IP-сервера/ — снаружи она не видна.
# Файл берётся из папки со скриптом, а если его там нет — скачивается из репозитория.
#
# Необязательные настройки (переменные перед «bash»):
#   SNI=www.google.com   сайт-маскировка (по умолчанию dl.google.com); при смене ссылка меняется
#   PORT=443             порт сервера
#   SERVER_IP=1.2.3.4    публичный IP, если скрипт определил его неверно
#   XRAY_VERSION=v26.11.9  поставить конкретную версию Xray

set -euo pipefail

SNI_ENV="${SNI:-}"
PORT_ENV="${PORT:-}"
SNI="${SNI:-dl.google.com}"
PORT="${PORT:-443}"
STATE_DIR="${STATE_DIR:-/usr/local/etc/xray}"
STATE="$STATE_DIR/vpn-client.env"
CONFIG="$STATE_DIR/config.json"
XRAY_BIN="${XRAY_BIN:-/usr/local/bin/xray}"
XRAY_FALLBACK_VERSION="v26.11.9"   # проверенная версия на случай, если не удалось узнать последнюю
TEST_MODE="${TEST_MODE:-0}"        # 1 = только собрать конфиг (для проверки скрипта), без apt/systemd
LINK_CHANGED=0
IP_GUESSED=0
CHECK_OK=0
CHECK_DIR=/usr/local/share/vpn-check
CHECK_LOCAL=127.0.0.1:18080        # страница-проверка слушает только внутри сервера
CHECK_SRC_URL=https://raw.githubusercontent.com/effdjonik-star/eva-studio/main/vpn/check.html
# Папка, из которой запущен скрипт (при запуске через «curl | bash» — текущая папка).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-.}")" 2>/dev/null && pwd || true)"

say()  { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33mВнимание: %s\033[0m\n' "$*" >&2; }
die()  { printf '\n\033[1;31mОшибка: %s\033[0m\n' "$*" >&2; exit 1; }

check_settings() {
  [[ "$SNI" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || die "SNI должен быть именем сайта, например www.google.com (получено: $SNI)."
  [[ "$PORT" =~ ^[0-9]{1,5}$ ]] && [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "PORT должен быть числом от 1 до 65535 (получено: $PORT)."
}

need_root() {
  [ "$TEST_MODE" = 1 ] && return 0
  [ "$(id -u)" -eq 0 ] || die "нужны права root: замените в конце команды «bash» на «sudo bash»."
  command -v apt-get >/dev/null || die "нужен Ubuntu или Debian (не найден apt-get)."
  command -v systemctl >/dev/null || die "нужна система с systemd (обычный Ubuntu или Debian)."
}

# В первые минуты после создания сервера apt часто занят автообновлением — ждём и повторяем.
apt_retry() {
  local i
  for i in 1 2 3 4 5 6 7 8 9 10 11 12; do
    # </dev/null: при запуске через «curl | bash» программы не должны читать stdin (там сам скрипт)
    if "$@" </dev/null; then return 0; fi
    echo "apt занят или недоступен, жду 10 секунд (попытка $i из 12)…" >&2
    sleep 10
  done
  return 1
}

install_packages() {
  [ "$TEST_MODE" = 1 ] && return 0
  say "Устанавливаю пакеты"
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
  apt_retry apt-get -o DPkg::Lock::Timeout=60 update -qq \
    || warn "apt-get update завершился с ошибкой — пробую установить пакеты как есть."
  apt_retry apt-get -o DPkg::Lock::Timeout=60 install -y -qq curl ca-certificates openssl qrencode unzip python3 >/dev/null \
    || die "не удалось установить пакеты (см. сообщения apt выше)."
}

install_xray() {
  [ "$TEST_MODE" = 1 ] && return 0
  if [ -x "$XRAY_BIN" ] && [ -f /etc/systemd/system/xray.service ]; then
    say "Xray уже установлен: $("$XRAY_BIN" version | sed -n 1p)"
    return 0
  fi
  say "Устанавливаю Xray (официальный установщик XTLS/Xray-install)"
  local inst
  inst="$(mktemp)"
  curl -fsSL -o "$inst" https://raw.githubusercontent.com/XTLS/Xray-install/main/install-release.sh \
    || die "не удалось скачать установщик Xray (проверьте интернет на сервере)."
  # Подробный вывод установщика — в журнал; на экран он попадает только при ошибке.
  local log=/var/log/xray-install.log
  : >"$log"
  if [ -n "${XRAY_VERSION:-}" ]; then
    bash "$inst" install --version "$XRAY_VERSION" </dev/null >>"$log" 2>&1 \
      || { cat "$log" >&2; die "установщик Xray завершился с ошибкой (см. сообщения выше)."; }
  elif ! bash "$inst" install </dev/null >>"$log" 2>&1; then
    # Чаще всего это api.github.com не отдал номер последней версии (лимит запросов или блокировка).
    warn "не удалось узнать последнюю версию Xray — ставлю проверенную $XRAY_FALLBACK_VERSION."
    bash "$inst" install --version "$XRAY_FALLBACK_VERSION" </dev/null >>"$log" 2>&1 \
      || { cat "$log" >&2; die "установщик Xray завершился с ошибкой (см. сообщения выше)."; }
  fi
  rm -f "$inst"
  [ -x "$XRAY_BIN" ] || die "Xray не установился: нет файла $XRAY_BIN."
  [ -f /etc/systemd/system/xray.service ] || die "Xray не установился: нет службы xray.service."
}

save_state() {
  mkdir -p "$STATE_DIR"
  # Ключи читает только root.
  ( umask 077
    cat >"$STATE" <<EOF
UUID='$UUID'
PRIVATE_KEY='$PRIVATE_KEY'
PUBLIC_KEY='$PUBLIC_KEY'
SHORT_ID='$SHORT_ID'
SNI='$SNI'
PORT='$PORT'
EOF
  )
  chmod 600 "$STATE"
}

make_keys() {
  if [ -f "$STATE" ]; then
    say "Беру сохранённые ключи из $STATE"
    # shellcheck disable=SC1090
    . "$STATE"
    # Явно заданные SNI/PORT при повторном запуске: ключи те же, меняется только ссылка.
    if { [ -n "$SNI_ENV" ] && [ "$SNI_ENV" != "$SNI" ]; } || { [ -n "$PORT_ENV" ] && [ "$PORT_ENV" != "$PORT" ]; }; then
      SNI="${SNI_ENV:-$SNI}"
      PORT="${PORT_ENV:-$PORT}"
      save_state
      LINK_CHANGED=1
    fi
    return 0
  fi
  say "Создаю ключи"
  UUID="$("$XRAY_BIN" uuid)"
  local out
  out="$("$XRAY_BIN" x25519)"
  # Старые версии Xray: "Private key:/Public key:", новые: "PrivateKey:/Password (PublicKey):"
  PRIVATE_KEY="$(printf '%s\n' "$out" | awk -F': *' 'tolower($1) ~ /^private ?key$/ {print $2; exit}')"
  PUBLIC_KEY="$(printf '%s\n' "$out" | awk -F': *' 'tolower($1) ~ /^(public ?key|password)/ {print $2; exit}')"
  [ -n "$UUID" ] && [ -n "$PRIVATE_KEY" ] && [ -n "$PUBLIC_KEY" ] || die "не удалось прочитать ключи из 'xray x25519': $out"
  SHORT_ID="$(openssl rand -hex 8)"
  save_state
}

write_config() {
  say "Пишу настройки сервера в $CONFIG"
  mkdir -p "$STATE_DIR"
  # Xray по умолчанию не выпускает клиентов VPN на внутренние адреса сервера. Страница-проверка —
  # единственное исключение. В Xray 26.11 это правило называется finalRules, в более новых — firewall;
  # каждая версия читает своё название, второе пропускает.
  local allow="{ \"action\": \"allow\", \"network\": \"tcp\", \"ip\": [ \"${CHECK_LOCAL%%:*}\" ], \"port\": \"${CHECK_LOCAL##*:}\" }"
  cat >"$CONFIG" <<EOF
{
  "log": { "loglevel": "warning" },
  "inbounds": [
    {
      "tag": "vless-reality",
      "listen": "0.0.0.0",
      "port": $PORT,
      "protocol": "vless",
      "settings": {
        "clients": [ { "id": "$UUID", "flow": "xtls-rprx-vision" } ],
        "decryption": "none"
      },
      "streamSettings": {
        "network": "tcp",
        "security": "reality",
        "realitySettings": {
          "dest": "$SNI:443",
          "serverNames": [ "$SNI" ],
          "privateKey": "$PRIVATE_KEY",
          "shortIds": [ "$SHORT_ID" ]
        }
      },
      "sniffing": { "enabled": true, "destOverride": [ "http", "tls", "quic" ], "routeOnly": true }
    }
  ],
  "outbounds": [
    { "tag": "direct", "protocol": "freedom" },
    {
      "tag": "check",
      "protocol": "freedom",
      "settings": {
        "redirect": "$CHECK_LOCAL",
        "firewall": [ $allow ],
        "finalRules": [ $allow ]
      }
    },
    { "tag": "block", "protocol": "blackhole" }
  ],
  "routing": {
    "rules": [
      { "type": "field", "ip": [ "$IP" ], "port": "80", "network": "tcp", "outboundTag": "check" },
      { "type": "field", "ip": [ "geoip:private" ], "outboundTag": "block" },
      { "type": "field", "protocol": [ "bittorrent" ], "outboundTag": "block" }
    ]
  }
}
EOF
  # Служба Xray работает не от root (пользователь xray в новых установках, nobody в старых):
  # она должна читать config.json, а ключи для телефона (vpn-client.env, link.txt) — только root.
  if getent group xray >/dev/null; then
    chgrp xray "$STATE_DIR" "$CONFIG"; chmod 750 "$STATE_DIR"; chmod 640 "$CONFIG"
  else
    chmod 755 "$STATE_DIR"; chmod 644 "$CONFIG"
  fi
  if [ "$TEST_MODE" != 1 ]; then
    # Проверяем по-настоящему: может ли пользователь службы прочитать файл.
    local svc_user
    svc_user="$(systemctl show -p User --value xray 2>/dev/null || true)"
    if [ -n "$svc_user" ] && [ "$svc_user" != root ] && command -v runuser >/dev/null \
       && ! runuser -u "$svc_user" -- test -r "$CONFIG"; then
      chmod 755 "$STATE_DIR"; chmod 644 "$CONFIG"
    fi
  fi
  "$XRAY_BIN" run -test -c "$CONFIG" >/dev/null || die "Xray не принял настройки ($CONFIG)."
}

tune_system() {
  [ "$TEST_MODE" = 1 ] && return 0
  say "Включаю BBR (быстрее на плохих каналах) и открываю порт $PORT"
  cat >/etc/sysctl.d/99-vpn-bbr.conf <<EOF
net.core.default_qdisc=fq
net.ipv4.tcp_congestion_control=bbr
EOF
  chmod 644 /etc/sysctl.d/99-vpn-bbr.conf
  sysctl --system >/dev/null 2>&1 || true
  # Без «grep -q»: с pipefail он может оборвать ufw и дать ложный отказ. LC_ALL=C — ответ на английском.
  if command -v ufw >/dev/null && LC_ALL=C ufw status 2>/dev/null | grep "Status: active" >/dev/null; then
    ufw allow "$PORT"/tcp >/dev/null || warn "не удалось открыть порт $PORT в ufw — откройте вручную: ufw allow $PORT/tcp"
  fi
}

start_xray() {
  [ "$TEST_MODE" = 1 ] && return 0
  say "Запускаю Xray"
  systemctl enable xray >/dev/null 2>&1 || true
  systemctl restart xray || die "не удалось запустить службу xray. Подробности: journalctl -u xray -n 50"
  sleep 2
  systemctl is-active --quiet xray \
    || die "Xray не запустился (возможно, порт $PORT занят другой программой). Подробности: journalctl -u xray -n 50"
}

# Команда для проверки kill switch на телефоне: на время останавливает VPN-сервер.
install_helpers() {
  [ "$TEST_MODE" = 1 ] && return 0
  cat >/usr/local/bin/vpn-killswitch-test <<'HELPER'
#!/usr/bin/env bash
# Проверка kill switch на телефоне: на время останавливает VPN-сервер, потом запускает его снова.
# Пока сервер остановлен, интернета на телефоне не должно быть совсем.
# Использование: vpn-killswitch-test [секунды, по умолчанию 60]
set -u
secs="${1:-60}"
case "$secs" in ''|*[!0-9]*) echo "Использование: vpn-killswitch-test [секунды от 10 до 600]"; exit 1 ;; esac
if [ "$secs" -lt 10 ] || [ "$secs" -gt 600 ]; then echo "Укажите от 10 до 600 секунд."; exit 1; fi
[ "$(id -u)" -eq 0 ] || { echo "Нужны права root: sudo vpn-killswitch-test"; exit 1; }
systemctl is-active --quiet xray || { echo "VPN-сервер сейчас не запущен. Запустите его: systemctl start xray"; exit 1; }

timer="vpn-killswitch-restore-$$"
restore() {
  trap - EXIT INT TERM
  systemctl start xray
  systemctl stop "$timer.timer" >/dev/null 2>&1 || true
  sleep 1
  if systemctl is-active --quiet xray; then
    printf '\nVPN-сервер снова работает. Телефон подключится сам за несколько секунд.\n'
  else
    printf '\nНЕ УДАЛОСЬ запустить VPN-сервер. Запустите вручную: systemctl start xray\n'
  fi
}
# Сервер запускается обратно при любом завершении: по времени или по Ctrl+C.
trap restore EXIT
trap 'exit 130' INT TERM
# Закрытое окно терминала проверку не прерывает: отсчёт идёт до конца, потом сервер запускается сам.
# Так и бывает, если вы зашли на сервер с самого iPhone через этот VPN: окно отключится вместе с VPN.
trap '' HUP PIPE

cat <<EOF
Проверка kill switch. VPN-сервер остановится на $secs секунд и потом запустится сам.

На iPhone заранее откройте страницу-проверку и нажмите «Следить за утечками».
Пока сервер остановлен, попробуйте открыть любой сайт или соцсеть.

  Правильно:   интернета на телефоне нет совсем, в журнале страницы — «Нет связи».
  Неправильно: сайты открываются или в журнале «УТЕЧКА» — телефон выходит в интернет напрямую.

Ctrl+C — отменить. Начинаю через 10 секунд…
EOF
sleep 10

# Страховка: даже если эту команду оборвут, systemd сам запустит сервер чуть позже срока.
systemd-run --quiet --collect --on-active="$((secs + 20))s" --unit="$timer" \
  systemctl start xray >/dev/null 2>&1 || true

systemctl stop xray || exit 1
for ((i = secs; i > 0; i--)); do
  printf '\rVPN-сервер остановлен. До запуска: %3d с ' "$i" 2>/dev/null || true
  sleep 1
done
HELPER
  chmod 755 /usr/local/bin/vpn-killswitch-test
}

# Профиль для приложения sing-box (App Store): то же подключение, что и ссылка vless://.
# Нужен ради системного kill switch iOS (Settings → Packet Tunnel → includeAllNetworks),
# которого нет в Hiddify из App Store. Отдаётся со страницы-проверки, то есть только через VPN.
write_singbox_profile() {
  local out="$1"
  ( umask 022
    cat >"$out" <<EOF
{
  "log": { "level": "warn" },
  "dns": {
    "servers": [
      { "tag": "dns-remote", "type": "tls", "server": "1.1.1.1", "detour": "proxy" }
    ],
    "strategy": "ipv4_only"
  },
  "inbounds": [
    {
      "type": "tun",
      "tag": "tun-in",
      "address": [ "172.19.0.1/30", "fdfe:dcba:9876::1/126" ],
      "auto_route": true
    }
  ],
  "outbounds": [
    {
      "type": "vless",
      "tag": "proxy",
      "server": "$IP",
      "server_port": $PORT,
      "uuid": "$UUID",
      "flow": "xtls-rprx-vision",
      "tls": {
        "enabled": true,
        "server_name": "$SNI",
        "utls": { "enabled": true, "fingerprint": "chrome" },
        "reality": { "enabled": true, "public_key": "$PUBLIC_KEY", "short_id": "$SHORT_ID" }
      }
    },
    { "type": "direct", "tag": "direct" }
  ],
  "route": {
    "rules": [
      { "action": "sniff" },
      { "protocol": "dns", "action": "hijack-dns" },
      { "ip_is_private": true, "outbound": "direct" }
    ],
    "final": "proxy",
    "default_domain_resolver": "dns-remote",
    "auto_detect_interface": true
  }
}
EOF
  )
  chmod 644 "$out"
}

# Страница-проверка на самом сервере. Слушает только 127.0.0.1; Xray отдаёт её клиентам VPN,
# когда они открывают http://IP-сервера/ (правило "check" в config.json). Снаружи порт закрыт.
install_check_page() {
  CHECK_OK=0
  if [ "$TEST_MODE" = 1 ]; then
    CHECK_OK=1; write_singbox_profile "$STATE_DIR/sing-box.json"; return 0
  fi
  say "Ставлю страницу-проверку"
  local src="" tmp="" f
  for f in "${CHECK_HTML:-}" "$SCRIPT_DIR/check.html" "$PWD/check.html"; do
    if [ -n "$f" ] && [ -f "$f" ]; then src="$f"; break; fi
  done
  if [ -z "$src" ]; then
    tmp="$(mktemp)"
    if curl -fsSL -m 30 -o "$tmp" "$CHECK_SRC_URL" 2>/dev/null; then src="$tmp"; fi
  fi
  if [ -n "$src" ]; then
    if grep 'id="watchBtn"' "$src" >/dev/null; then
      install -d -m 755 "$CHECK_DIR"
      install -m 644 "$src" "$CHECK_DIR/index.html"
    else
      warn "файл $src не похож на страницу-проверку — пропускаю его."
    fi
  fi
  [ -z "$tmp" ] || rm -f "$tmp"
  if [ -f "$CHECK_DIR/index.html" ]; then
    write_singbox_profile "$CHECK_DIR/sing-box.json"
  fi
  if [ ! -f "$CHECK_DIR/index.html" ]; then
    warn "файл check.html не найден — страница-проверка не установлена (VPN при этом работает)."
    warn "Положите check.html в одну папку с install.sh и запустите установку ещё раз."
    return 0
  fi
  local py
  py="$(command -v python3 || true)"
  if [ -z "$py" ]; then
    warn "на сервере нет python3 — страница-проверка не запущена (VPN при этом работает)."
    return 0
  fi
  cat >/etc/systemd/system/vpn-check.service <<EOF
[Unit]
Description=VPN check page (local only, served to VPN clients by Xray)
After=network.target

[Service]
ExecStart=$py -m http.server ${CHECK_LOCAL##*:} --bind ${CHECK_LOCAL%%:*} --directory $CHECK_DIR
DynamicUser=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  chmod 644 /etc/systemd/system/vpn-check.service
  systemctl daemon-reload || true
  systemctl enable vpn-check >/dev/null 2>&1 || true
  systemctl restart vpn-check || true
  sleep 1
  if systemctl is-active --quiet vpn-check; then
    CHECK_OK=1
  else
    warn "страница-проверка не запустилась (VPN при этом работает). Подробности: journalctl -u vpn-check -n 20"
  fi
}

is_ipv4()    { [[ "$1" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; }
is_private() { [[ "$1" =~ ^(10\.|127\.|169\.254\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.) ]]; }

server_info() {
  CC=""; TZ_NAME=""; ORG=""
  if [ "$TEST_MODE" = 1 ]; then
    IP="${SERVER_IP:-203.0.113.10}"; CC="DE"; TZ_NAME="Europe/Berlin"; ORG="test"; return 0
  fi
  IP="${SERVER_IP:-}"
  if [ -z "$IP" ]; then
    IP="$(curl -4 -fsS -m 10 https://api.ipify.org 2>/dev/null || true)"
    is_ipv4 "$IP" || IP="$(curl -4 -fsS -m 10 https://ifconfig.me/ip 2>/dev/null || true)"
    if ! is_ipv4 "$IP"; then
      # Внешние сервисы не ответили — берём адрес сетевого интерфейса.
      IP="$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | sed -n 1p || true)"
      IP_GUESSED=1
    fi
  fi
  is_ipv4 "$IP" || die "не удалось узнать IP сервера. Укажите его сами: добавьте SERVER_IP=ваш.IP перед «bash»."
  local geo
  geo="$(curl -fsS -m 10 "https://ipinfo.io/$IP/json" 2>/dev/null || true)"
  CC="$(printf '%s\n' "$geo" | sed -n 's|.*"country": *"\([A-Z][A-Z]\)".*|\1|p' | sed -n 1p)"
  TZ_NAME="$(printf '%s\n' "$geo" | sed -n 's|.*"timezone": *"\([A-Za-z0-9_+/-]*\)".*|\1|p' | sed -n 1p)"
  ORG="$(printf '%s\n' "$geo" | sed -n 's|.*"org": *"\([A-Za-z0-9 .,&()_/-]*\)".*|\1|p' | sed -n 1p)"
}

print_result() {
  local name="VPN-${CC:-XX}"
  LINK="vless://$UUID@$IP:$PORT?encryption=none&flow=xtls-rprx-vision&security=reality&sni=$SNI&fp=chrome&pbk=$PUBLIC_KEY&sid=$SHORT_ID&type=tcp&headerType=none#$name"
  ( umask 077; printf '%s\n' "$LINK" >"$STATE_DIR/link.txt" )
  chmod 600 "$STATE_DIR/link.txt"

  say "Готово. Сервер: $IP, страна: ${CC:-не определена}${ORG:+, сеть: $ORG}"
  if is_private "$IP" || [ "$IP_GUESSED" = 1 ]; then
    warn "адрес $IP мог определиться неверно (внешние сервисы не ответили или это внутренний адрес)."
    warn "Сверьте его с IP в панели хостинга. Если отличается — запустите ещё раз, добавив SERVER_IP=ваш.IP перед «bash»."
  fi
  if [ "$LINK_CHANGED" = 1 ]; then
    warn "настройки изменились — старая ссылка больше не работает. Удалите прежний профиль в Hiddify и добавьте новый."
  fi
  echo
  echo "Ссылка для Hiddify (скопируйте целиком, это ваш личный ключ — никому не отправляйте):"
  echo
  echo "$LINK"
  echo
  if command -v qrencode >/dev/null; then
    echo "Или отсканируйте QR-код в Hiddify («+» → «Сканировать QR-код»)."
    echo "Если код не помещается на экране — увеличьте окно или уменьшите шрифт и запустите: qrencode -t ANSIUTF8 \"\$(cat $STATE_DIR/link.txt)\""
    qrencode -t ANSIUTF8 "$LINK" || true
  fi
  echo
  echo "На iPhone поставьте вручную (Настройки → Основные):"
  local city="${TZ_NAME##*/}"; city="${city//_/ }"
  echo "  • Дата и время → «Автоматически» выкл → Часовой пояс → в поиске: ${city:-город страны сервера}${TZ_NAME:+ ($TZ_NAME)}"
  echo "  • Язык и регион → Регион: страна сервера${CC:+ ($CC)}"
  if [ "$CHECK_OK" = 1 ]; then
    echo
    echo "Страница-проверка «что видят соцсети» — откройте на iPhone в Safari при включённом VPN:"
    echo
    echo "  http://$IP/"
    echo
    echo "  (открывается только через этот VPN; без VPN не откроется — так и задумано)"
    echo
    echo "Профиль для sing-box (блокировка интернета при обрыве VPN): кнопка внизу этой страницы"
    echo "или вручную в sing-box: Profiles → New Profile → Remote → http://$IP/sing-box.json"
  fi
  echo
  echo "Показать ссылку ещё раз:  cat $STATE_DIR/link.txt"
  echo "Проверить kill switch:    vpn-killswitch-test   (сначала включите блокировку в sing-box — см. инструкцию)"
}

main() {
  check_settings
  need_root
  if [ "${1:-}" = show ]; then
    [ -f "$STATE" ] || die "сервер ещё не установлен — запустите скрипт без 'show'."
    # shellcheck disable=SC1090
    . "$STATE"
    server_info
    if [ "$TEST_MODE" = 1 ] || systemctl is-active --quiet vpn-check 2>/dev/null; then CHECK_OK=1; fi
    print_result
    return 0
  fi
  install_packages
  install_xray
  make_keys
  check_settings
  server_info          # IP сервера нужен в настройках: по нему открывается страница-проверка
  write_config
  tune_system
  start_xray
  install_helpers
  install_check_page
  print_result
}

main "$@"
