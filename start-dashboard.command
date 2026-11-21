#!/bin/bash
# 双击启动本地消费看板：只监听本机 127.0.0.1:8765，关闭这个终端窗口即停止。
# 数据保存在本目录的 data/ 下（expenses.db + attachments/），备份时复制整个 data/。
# 端口固定为 8765：旧版（浏览器存储版）的数据也在这个地址下，新版会提示一键导入。
cd "$(dirname "$0")" || exit 1
URL="http://127.0.0.1:8765/"

if ! command -v python3 >/dev/null 2>&1; then
  echo "没有找到 python3。请先在终端运行：xcode-select --install"
  read -r -p "按回车键关闭…"
  exit 1
fi

if lsof -nP -iTCP:8765 -sTCP:LISTEN >/dev/null 2>&1; then
  if curl -s -m 2 "${URL}api/health" 2>/dev/null | grep -q '"expense-dashboard"'; then
    echo "看板已经在运行，直接打开浏览器。"
    open "$URL"
    exit 0
  fi
  echo "端口 8765 正被别的程序占用（多半是旧版看板的终端窗口还开着）。"
  echo "请先关闭那个窗口，再重新双击本文件。"
  read -r -p "按回车键关闭…"
  exit 1
fi

echo "使用期间请保持这个窗口打开；关闭窗口即停止。"
(sleep 1; open "$URL") &
exec python3 server.py
