#!/usr/bin/env bash
# LightPanel 一键安装脚本（Debian/Ubuntu/CentOS/RHEL/Alma/Rocky/openEuler）
# 用法：sudo bash install.sh
# 可选环境变量：
#   PANEL_PORT=8899            面板端口
#   PANEL_HOST=0.0.0.0         监听地址
#   INSTALL_DIR=/opt/lightpanel 安装目录
#   PANEL_OPEN_FIREWALL=0      跳过自动放行防火墙（默认 1，自动识别 firewalld/ufw/iptables）
set -Eeuo pipefail

APP_NAME="lightpanel"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${INSTALL_DIR:-/opt/lightpanel}"
PORT="${PANEL_PORT:-8899}"
BIND="${PANEL_HOST:-0.0.0.0}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
VENV="$INSTALL_DIR/.venv"
SERVICE_FILE="/etc/systemd/system/${APP_NAME}.service"

RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; BOLD=$'\033[1m'; NC=$'\033[0m'
log()  { printf "%s[LightPanel]%s %s\n" "$GREEN" "$NC" "$*"; }
warn() { printf "%s[警告]%s %s\n" "$YELLOW" "$NC" "$*"; }
die()  { printf "%s[错误]%s %s\n" "$RED" "$NC" "$*" >&2; exit 1; }

trap 'die "安装中断（第 $LINENO 行）"' ERR

# ---------- 前置检查 ----------
[ "$(id -u)" -eq 0 ] || die "请使用 root 运行：sudo bash install.sh"
[ -f "$SRC_DIR/app/main.py" ] || die "找不到 app/main.py，请在解压后的 lightpanel 目录内执行本脚本"
command -v systemctl >/dev/null 2>&1 || die "当前系统没有 systemd，无法注册服务"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  die "未找到 python3，请先安装 Python 3.9+（apt install python3 python3-venv 或 yum install python3）"
fi

PY_VER="$("$PYTHON_BIN" -c 'import sys;print("%d%d"%sys.version_info[:2])')"
[ "$PY_VER" -ge 39 ] || die "Python 版本过低（当前 $PY_VER），需要 3.9 及以上"

log "安装目录：$INSTALL_DIR"
log "监听地址：$BIND:$PORT"

# ---------- 端口检查 ----------
if command -v ss >/dev/null 2>&1; then
  if ss -ltn 2>/dev/null | awk '{print $4}' | grep -Eq "[:.]${PORT}$"; then
    warn "端口 ${PORT} 已被占用，可先执行 PANEL_PORT=8898 bash install.sh 换端口"
  fi
fi

# ---------- 依赖 ----------
if ! "$PYTHON_BIN" -c 'import venv' >/dev/null 2>&1; then
  log "安装 python3-venv…"
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update -qq || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv python3-pip
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y python3-pip
  elif command -v yum >/dev/null 2>&1; then
    yum install -y python3-pip
  else
    die "无法自动安装 python3-venv，请手动安装后重试"
  fi
fi

# ---------- 部署文件 ----------
mkdir -p "$INSTALL_DIR"
log "复制程序文件…"
rm -rf "$INSTALL_DIR/app"
cp -a "$SRC_DIR/app" "$INSTALL_DIR/app"
mkdir -p "$INSTALL_DIR/web"
cp -a "$SRC_DIR/web/." "$INSTALL_DIR/web/"
cp -a "$SRC_DIR/requirements.txt" "$INSTALL_DIR/requirements.txt"
mkdir -p "$INSTALL_DIR/data"
chmod 700 "$INSTALL_DIR/data"
mkdir -p "$INSTALL_DIR/plugins"
# 内置插件随包分发；同名目录会被覆盖为仓库版本，用户自己安装的插件保留
if [ -d "$SRC_DIR/plugins" ]; then
  cp -a "$SRC_DIR/plugins/." "$INSTALL_DIR/plugins/" 2>/dev/null || true
fi

# ---------- 虚拟环境 ----------
if [ ! -x "$VENV/bin/python" ]; then
  log "创建虚拟环境…"
  "$PYTHON_BIN" -m venv "$VENV"
fi

log "安装 Python 依赖（可能需要 1-2 分钟）…"
MIRRORS=("https://pypi.tuna.tsinghua.edu.cn/simple" "https://mirrors.aliyun.com/pypi/simple" "")
INSTALL_OK=0
for MIRROR in "${MIRRORS[@]}"; do
  if [ -n "$MIRROR" ]; then
    if "$VENV/bin/pip" install -q --disable-pip-version-check -i "$MIRROR" -r "$INSTALL_DIR/requirements.txt"; then
      INSTALL_OK=1; log "依赖安装完成（源：$MIRROR）"; break
    fi
  else
    if "$VENV/bin/pip" install -q --disable-pip-version-check -r "$INSTALL_DIR/requirements.txt"; then
      INSTALL_OK=1; log "依赖安装完成（官方源）"; break
    fi
  fi
  warn "镜像源不可用，尝试下一个…"
done
[ "$INSTALL_OK" -eq 1 ] || die "依赖安装失败，请检查网络或手动执行：$VENV/bin/pip install -r $INSTALL_DIR/requirements.txt"

# ---------- 配置文件 ----------
if [ ! -f "$INSTALL_DIR/.env" ]; then
  log "生成配置文件 .env…"
  SECRET="$("$PYTHON_BIN" -c 'import secrets;print(secrets.token_hex(32))')"
  cat > "$INSTALL_DIR/.env" <<EOF
# LightPanel 配置文件（修改后执行 systemctl restart lightpanel 生效）
PANEL_SECRET=$SECRET
PANEL_HOST=$BIND
PANEL_PORT=$PORT
PANEL_FILE_ROOT=/
PANEL_SESSION_TTL=$((86400 * 7))
EOF
  chmod 600 "$INSTALL_DIR/.env"
else
  log "已存在 .env，保留原配置"
  PORT="$(grep -E '^PANEL_PORT=' "$INSTALL_DIR/.env" | cut -d= -f2 || echo "$PORT")"
fi

# ---------- 防火墙放行 ----------
# 自动识别 firewalld / ufw / iptables，放行面板端口并尽量持久化
# 跳过：PANEL_OPEN_FIREWALL=0 bash install.sh
OPEN_FW="${PANEL_OPEN_FIREWALL:-1}"
FW_METHOD="none"
FW_PERSIST=""

UFW_ON=0
if command -v ufw >/dev/null 2>&1; then
  UFW_HEAD="$(ufw status 2>/dev/null | head -n1 || true)"
  case "$UFW_HEAD" in
    *nactive*|*未激活*|*inaktiv*) UFW_ON=0 ;;
    *ctive*|*激活*)               UFW_ON=1 ;;
    *)                            UFW_ON=0 ;;
  esac
fi

if [ "$OPEN_FW" = "1" ]; then
  log "放行面板端口 ${PORT}/tcp…"
  if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    FW_METHOD="firewalld"
    firewall-cmd --permanent --add-port="${PORT}/tcp" >/dev/null 2>&1 || true
    firewall-cmd --reload >/dev/null 2>&1 || true
    if firewall-cmd --query-port="${PORT}/tcp" >/dev/null 2>&1; then
      log "已用 firewalld 放行 ${PORT}/tcp（--permanent，重启后保留）"
    else
      warn "firewalld 放行失败，请手动执行：firewall-cmd --permanent --add-port=${PORT}/tcp && firewall-cmd --reload"
      FW_METHOD="failed"
    fi
  elif [ "$UFW_ON" = "1" ]; then
    FW_METHOD="ufw"
    ufw allow "${PORT}/tcp" >/dev/null 2>&1 || true
    if ufw status 2>/dev/null | grep -qE "(^|[^0-9])${PORT}/tcp"; then
      log "已用 ufw 放行 ${PORT}/tcp"
    else
      warn "ufw 放行失败，请手动执行：ufw allow ${PORT}/tcp"
      FW_METHOD="failed"
    fi
  elif command -v iptables >/dev/null 2>&1; then
    FW_METHOD="iptables"
    if ! iptables -C INPUT -p tcp --dport "$PORT" -j ACCEPT >/dev/null 2>&1; then
      iptables -I INPUT 1 -p tcp --dport "$PORT" -j ACCEPT >/dev/null 2>&1 || true
    fi
    if iptables -C INPUT -p tcp --dport "$PORT" -j ACCEPT >/dev/null 2>&1; then
      if command -v netfilter-persistent >/dev/null 2>&1; then
        netfilter-persistent save >/dev/null 2>&1 && FW_PERSIST="netfilter-persistent"
      fi
      if [ -z "$FW_PERSIST" ] && command -v iptables-save >/dev/null 2>&1; then
        mkdir -p /etc/iptables
        iptables-save > /etc/iptables/rules.v4 2>/dev/null && FW_PERSIST="rules.v4"
      fi
      if [ -n "$FW_PERSIST" ]; then
        log "已用 iptables 放行 ${PORT}/tcp（持久化：$FW_PERSIST）"
      else
        warn "已用 iptables 放行 ${PORT}/tcp，但规则未持久化：重启后需重新执行，或安装 iptables-persistent"
      fi
    else
      warn "iptables 规则添加失败（可能缺少 NET_ADMIN 权限或被其它防火墙接管），请手动放行 ${PORT}/tcp"
      FW_METHOD="failed"
    fi
  else
    FW_METHOD="none"
    log "未检测到启用的本地防火墙（firewalld/ufw/iptables），无需放行"
  fi

  # 记录改动，供 uninstall.sh 精确回滚
  case "$FW_METHOD" in
    firewalld|ufw|iptables)
      printf '%s\n%s\n' "$FW_METHOD" "$PORT" > "$INSTALL_DIR/.firewall_rule" 2>/dev/null || true
      ;;
  esac
else
  warn "已按 PANEL_OPEN_FIREWALL=0 跳过防火墙放行"
fi

# ---------- systemd ----------
log "注册 systemd 服务…"
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=LightPanel - lightweight Linux server panel
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=$INSTALL_DIR
ExecStart=$VENV/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --log-level info
Restart=always
RestartSec=3
LimitNOFILE=65535
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$APP_NAME" >/dev/null 2>&1 || true
systemctl restart "$APP_NAME"
sleep 2

# ---------- 健康检查（仅本机环路） ----------
log "等待服务就绪…"
READY=0
for _ in $(seq 1 20); do
  if "$VENV/bin/python" -c "import sys,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+sys.argv[1]+'/healthz',timeout=2)" "$PORT" >/dev/null 2>&1; then
    READY=1; break
  fi
  sleep 1
done

if [ "$READY" -ne 1 ]; then
  warn "服务未在预期时间内就绪，最近日志如下："
  journalctl -u "$APP_NAME" -n 30 --no-pager || true
  die "启动失败，请根据上面的日志排查"
fi

# ---------- 启动后端口自检 ----------
# 1) 端口是否在监听  2) 通过本机网卡 IP 访问 /healthz（能真实反映防火墙是否拦截）
IP_ADDR="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}' || true)"
if [ -z "${IP_ADDR:-}" ]; then
  IP_ADDR="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
fi

LOCAL_IPS="$( { ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}'
               hostname -I 2>/dev/null | tr ' ' '\n'
             } 2>/dev/null | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | grep -vE '^(127\.|0\.0\.0\.0)' | awk '!seen[$0]++' || true )"

EXT_OK=0
EXT_SKIP=0
CHECK_IP=""

if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | awk '{print $4}' | grep -Eq "[:.]${PORT}$"; then
  log "自检：端口 ${PORT} 已在监听"
else
  warn "自检：未检测到 ${PORT} 处于监听状态（服务可能刚启动，稍后可用 ss -ltn 复查）"
fi

case "$BIND" in
  127.*|localhost) EXT_SKIP=1 ;;
  *)               EXT_SKIP=0 ;;
esac

if [ "$EXT_SKIP" = "1" ]; then
  log "自检：监听地址为 ${BIND}，仅本机可访问，跳过网卡连通性检查"
elif [ -z "$LOCAL_IPS" ]; then
  warn "自检：未识别到可用网卡 IP，跳过网卡连通性检查"
  EXT_SKIP=1
else
  # shellcheck disable=SC2086  # 需要按空白切分多个 IP
  for ip in $LOCAL_IPS; do
    for _ in 1 2; do
      if "$VENV/bin/python" -c 'import sys,urllib.request;urllib.request.urlopen("http://%s:%s/healthz" % (sys.argv[1], sys.argv[2]), timeout=3).read()' "$ip" "$PORT" >/dev/null 2>&1; then
        EXT_OK=1; CHECK_IP="$ip"; break 2
      fi
      sleep 1
    done
  done
  if [ "$EXT_OK" -eq 1 ]; then
    log "自检：通过 http://${CHECK_IP}:${PORT} 访问正常（本机防火墙未拦截）"
  else
    warn "自检：无法通过本机网卡 IP 访问面板（已尝试：${LOCAL_IPS//$'\n'/ }）"
    warn "      若服务器在容器/NAT 环境，或网卡 IP 与对外映射 IP 不同，此项可能误报；请以公网 IP 的浏览器访问为准"
    warn "      当前防火墙状态："
    case "$FW_METHOD" in
      firewalld) firewall-cmd --list-ports 2>/dev/null || true ;;
      ufw)       ufw status 2>/dev/null || true ;;
      iptables)  iptables -S INPUT 2>/dev/null | head -n 12 || true ;;
      *)         echo "        （未检测到启用的本地防火墙）" ;;
    esac
  fi
fi

# ---------- 收尾信息 ----------
case "$FW_METHOD" in
  firewalld) FW_LINE="已用 firewalld 放行 ${PORT}/tcp" ;;
  ufw)       FW_LINE="已用 ufw 放行 ${PORT}/tcp" ;;
  iptables)  FW_LINE="已用 iptables 放行 ${PORT}/tcp${FW_PERSIST:+（持久化：$FW_PERSIST）}" ;;
  failed)    FW_LINE="自动放行失败，请按下方命令手动放行 ${PORT}/tcp" ;;
  *)         FW_LINE="未检测到启用的本地防火墙" ;;
esac

if [ "${OPEN_FW}" != "1" ]; then
  FW_LINE="已跳过（PANEL_OPEN_FIREWALL=0），请自行确保 ${PORT}/tcp 可访问"
elif [ "$EXT_OK" -ne 1 ] && [ "$EXT_SKIP" -ne 1 ]; then
  FW_LINE="$FW_LINE（但外部自检未通过，请按上方提示排查）"
fi

cat <<EOF

${BOLD}LightPanel 安装完成${NC}

  访问地址： http://${IP_ADDR:-服务器IP}:${PORT}
  首次访问： 在浏览器中创建管理员账号
  安装目录： ${INSTALL_DIR}
  配置文件： ${INSTALL_DIR}/.env
  数据目录： ${INSTALL_DIR}/data
  防火墙：   ${FW_LINE}

  常用命令：
    systemctl status lightpanel      # 查看状态
    systemctl restart lightpanel     # 重启
    journalctl -u lightpanel -f      # 实时日志

  仍然无法访问时，按顺序排查：
    1) 本机防火墙
       ufw status
       firewall-cmd --list-ports
       iptables -S INPUT | grep ${PORT}
       放行命令：ufw allow ${PORT}/tcp
                firewall-cmd --permanent --add-port=${PORT}/tcp && firewall-cmd --reload
    2) 云厂商安全组（阿里云/腾讯云控制台需放行入方向 TCP ${PORT}）
    3) 无 systemd 环境请前台启动：${VENV}/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port ${PORT}

  安全提示：面板具备 root 级操作能力，请勿直接暴露在公网。
  建议用 Nginx 反向代理 + HTTPS，或仅通过 SSH 隧道访问：
    ssh -L ${PORT}:127.0.0.1:${PORT} user@server

EOF
