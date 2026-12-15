#!/bin/bash
# ANSER 自動報告機器人：雲端工作階段開工時把工具裝好（anser-report 指令、相依套件、LibreOffice、中文字型）。
# 這個檔案跟著 git 走——任何接上這個 repo 的新工作階段都會先執行它，不必靠某一個環境的設定。
# 已經裝好的不會重裝（看雜湊檔），所以每次開工只花不到一秒。
set -euo pipefail

# 只在雲端工作階段執行；在自己的電腦上請照 README「安裝」手動執行一次 pip install -e .
if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

cd "${CLAUDE_PROJECT_DIR:-.}"

# ---- 系統套件：缺什麼才裝什麼（裝不起來不擋開工，anser-report doctor 會指出缺的東西）----
missing=()
command -v soffice >/dev/null 2>&1 || command -v libreoffice >/dev/null 2>&1 || missing+=(libreoffice-impress)
if command -v fc-list >/dev/null 2>&1; then
  [ -n "$(fc-list :lang=zh family 2>/dev/null | head -1)" ] || missing+=(fonts-wqy-zenhei)
else
  missing+=(fontconfig fonts-wqy-zenhei)
fi
if [ "${#missing[@]}" -gt 0 ]; then
  echo "session-start: 安裝 ${missing[*]} …" >&2
  if ! { apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${missing[@]}"; } >/dev/null 2>&1; then
    echo "session-start: ⚠ 裝不起來（${missing[*]}）：預覽圖或中文字會受影響，請看 anser-report doctor" >&2
  fi
fi

# ---- Python 套件：pyproject.toml 或這個檔案有改才重裝（雜湊檔放在 Python 的套件資料夾，換容器就會重裝）----
hashes="$(python3 -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/.anser-report-session-start.sha256"
if ! sha256sum --check --status "$hashes" 2>/dev/null; then
  rm -f "$hashes"
  # 可編輯安裝：程式改了不必重裝；[dev] 含 pytest
  if ! python3 -m pip install -q -e ".[dev]" 2>/dev/null; then
    python3 -m pip install -q --break-system-packages -e ".[dev]"
  fi
  sha256sum .claude/hooks/session-start.sh pyproject.toml > "$hashes" 2>/dev/null || rm -f "$hashes"
fi
