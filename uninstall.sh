#!/usr/bin/env bash
# LightPanel 卸载脚本：bash uninstall.sh [--purge]
#   --purge  同时删除安装目录（含数据、.env、站点记录，不可恢复）
set -Euo pipefail

APP_NAME="lightpanel"
INSTALL_DIR="${INSTALL_DIR:-/opt/lightpanel}"
PURGE=0
[ "${1:-}" = "--purge" ] && PURGE=1

[ "$(id -u)" -eq 0 ] || { echo "请使用 root 运行"; exit 1; }

systemctl stop "$APP_NAME" 2>/dev/null || true
systemctl disable "$APP_NAME" 2>/dev/null || true
rm -f "/etc/systemd/system/${APP_NAME}.service"
systemctl daemon-reload
echo "已停止并移除 systemd 服务。"

# ---------- 回滚安装时自动添加的防火墙规则 ----------
MARKER="$INSTALL_DIR/.firewall_rule"
if [ -f "$MARKER" ]; then
  FW_METHOD="$(sed -n '1p' "$MARKER")"
  FW_PORT="$(sed -n '2p' "$MARKER")"
  if [ -n "${FW_PORT:-}" ]; then
    case "$FW_METHOD" in
      firewalld)
        if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
          firewall-cmd --permanent --remove-port="${FW_PORT}/tcp" >/dev/null 2>&1 || true
          firewall-cmd --reload >/dev/null 2>&1 || true
          echo "已从 firewalld 移除 ${FW_PORT}/tcp"
        fi
        ;;
      ufw)
        if command -v ufw >/dev/null 2>&1; then
          ufw delete allow "${FW_PORT}/tcp" >/dev/null 2>&1 || true
          echo "已从 ufw 移除 ${FW_PORT}/tcp"
        fi
        ;;
      iptables)
        if command -v iptables >/dev/null 2>&1; then
          if iptables -C INPUT -p tcp --dport "$FW_PORT" -j ACCEPT >/dev/null 2>&1; then
            iptables -D INPUT -p tcp --dport "$FW_PORT" -j ACCEPT >/dev/null 2>&1 || true
          fi
          if command -v netfilter-persistent >/dev/null 2>&1; then
            netfilter-persistent save >/dev/null 2>&1 || true
          fi
          echo "已从 iptables 移除 ${FW_PORT}/tcp"
        fi
        ;;
    esac
  fi
  rm -f "$MARKER"
fi

if [ "$PURGE" -eq 1 ]; then
  rm -rf "$INSTALL_DIR"
  echo "已删除 $INSTALL_DIR（面板数据一并清除）。"
else
  echo "保留 $INSTALL_DIR。如需彻底删除：bash uninstall.sh --purge"
fi

echo "注意：Nginx 站点配置（/etc/nginx/conf.d/lpanel_*.conf）与 /etc/cron.d/lpanel-* 不会被自动删除，"
echo "如不再使用请自行清理。"
