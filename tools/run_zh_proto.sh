#!/usr/bin/env bash
# ID-52 SET > Display 简体中文单页原型的完整复现流程。
# 只读原厂 52E127.dat，所有产物落在 build/zh/。
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PY:-python3}
OUT=build/zh
LOG=$OUT/run.log
mkdir -p "$OUT"

say() { printf '\n=== %s ===\n' "$*" | tee -a "$LOG"; }
run() { "$@" 2>&1 | tee -a "$LOG"; }

: > "$LOG"

say "0. 环境"
"$PY" - <<'EOF' 2>&1 | tee -a build/zh/run.log
import sys
print("python", sys.version.split()[0])
try:
    import PIL; print("Pillow", PIL.__version__, "(字形栅格化需要)")
except ModuleNotFoundError:
    print("Pillow 未安装：注入步骤会失败。pip install Pillow==12.3.0")
EOF

say "1. 字体来源与校验"
"$PY" - <<'EOF' 2>&1 | tee -a build/zh/run.log
import hashlib, pathlib
p = pathlib.Path("assets/fonts/NotoSansSC-Regular.otf")
print("font:", p, "exists" if p.exists() else "MISSING")
if p.exists():
    print("sha256:", hashlib.sha256(p.read_bytes()).hexdigest())
EOF

say "2. 拆包（若 build/127 不存在）"
[ -f build/127/component1.bin ] || run "$PY" tools/id52_unpack.py 52E127.dat build/127

say "3. 字符编码可行性分析"
run "$PY" tools/id52_zh_proto.py analyze

say "4. 原厂英文 / 原厂日文基线"
run "$PY" tools/id52_zh_proto.py baseline

say "5. 参考项目俄文基线（ID52Mod menu-proof）"
if [ -d /tmp/ID52Mod ]; then
  rm -rf "$OUT/ref_id52mod"
  run "$PY" /tmp/ID52Mod/tools/id52_research.py menu-proof \
      build/127/component1.bin build/127/component4.bin \
      /tmp/ID52Mod/examples/night-amber/menu.json "$OUT/ref_id52mod"
else
  echo "跳过：/tmp/ID52Mod 不存在" | tee -a "$LOG"
fi

say "6. 字形注入（component4，6 字）"
run "$PY" tools/id52_zh_proto.py inject

say "7. 未注入字形时的效果（缺字对照）"
run "$PY" tools/id52_zh_proto.py render --variant zh_stock

say "8. 注入字形后的单页效果"
run "$PY" tools/id52_zh_proto.py render --variant zh --injected \
    --patched "$OUT/component4.patched.bin" --mapping "$OUT/glyphs.json"

say "9. 字形对照图"
run "$PY" tools/id52_zh_proto.py glyphsheet --chars 设 显 频 对 语 统

say "10. 把中文写回 component1 的真实槽位"
run "$PY" tools/id52_zh_proto.py patch

say "11. 直接用改后固件的字节渲染该页"
run "$PY" tools/id52_zh_proto.py render-real

say "12. 回归：缺字、长文本裁切、英文页"
run "$PY" tools/id52_zh_proto.py regress --patched-dir "$OUT/pack_input"

say "13. 重新封装并回读校验"
run "$PY" tools/id52_pack.py --base 52E127.dat --src "$OUT/pack_input" --out "$OUT/52E127-zh-proto-verify-only.dat"

say "14. 单元测试"
run "$PY" -m unittest discover -s tests -p "test_*.py"

say "完成。产物目录 $OUT"
ls -1 "$OUT"
