#!/usr/bin/env bash
# 取回本原型使用的开放许可中文字体，并校验 SHA-256。
# Noto Sans SC 由 Google/Adobe 发布，SIL Open Font License 1.1。
set -euo pipefail
cd "$(dirname "$0")/.."

URL="https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf"
EXPECT="faa6c9df652116dde789d351359f3d7e5d2285a2b2a1f04a2d7244df706d5ea9"
DEST="assets/fonts/NotoSansSC-Regular.otf"

mkdir -p assets/fonts
if [ ! -f "$DEST" ]; then
  echo "下载 $URL"
  curl -fsSL --retry 3 --max-time 300 -o "$DEST.part" "$URL" && mv "$DEST.part" "$DEST"
fi

actual=$(shasum -a 256 "$DEST" | awk '{print $1}')
if [ "$actual" != "$EXPECT" ]; then
  echo "SHA-256 不符：$actual != $EXPECT" >&2
  exit 1
fi
echo "字体校验通过：$DEST"
echo "许可证：SIL Open Font License 1.1（见 https://github.com/notofonts/noto-cjk/blob/main/LICENSE）"
