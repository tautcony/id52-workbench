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

say "5. 字形注入（字体 0、3、4）"
run "$PY" tools/id52_zh_proto.py inject

say "5a. P1 字库兼容产物（从主产物派生）"
mkdir -p build/p1_font0
cp "$OUT/component4.patched.bin" "$OUT/glyphs.json" build/p1_font0/

say "6. 未注入字形时的效果（缺字对照）"
run "$PY" tools/id52_zh_proto.py render --variant zh_stock

say "7. 注入字形后的单页效果"
run "$PY" tools/id52_zh_proto.py render --variant zh --injected \
    --patched "$OUT/component4.patched.bin" --mapping "$OUT/glyphs.json"

say "8. 字形对照图"
run "$PY" tools/id52_zh_proto.py glyphsheet --chars 显 示 设 置 背 光 定 时 器 亮 度 暗 屏

say "9. 把中文写回 component1 的真实槽位"
run "$PY" tools/id52_zh_proto.py patch

say "10. 直接用改后固件的字节渲染该页"
run "$PY" tools/id52_zh_proto.py render-real

say "10a. P1 原厂渲染对照（丢弃旧帧、旧字形计数后重建）"
rm -f build/p1_render/spec.txt build/p1_render/text.bin build/p1_render/text.png \
    build/p1_render/text.log build/p1_render/normal.bin build/p1_render/ramp3.bin \
    build/p1_render/normal.log build/p1_render/ramp3.log
run bash tools/p1_render.sh

say "10b. 官方TIME SET基线、跨语言原厂图层与多页滚动条验证"
if [ -f build/inventory/basic-ui-001.png ]; then
    run "$PY" tools/check_menu_screen.py --report "$OUT/menu-screen-validation.json" \
        --comparison-image "$OUT/time_set_reference_vs_render.png"
else
    "$PY" - "$OUT/menu-screen-validation.json" <<'PY'
import json, pathlib, sys
path = pathlib.Path(sys.argv[1])
report = {
    "status": "unverified",
    "reason": "official TIME SET screenshot missing; no screenshot comparison was run",
    "missing_reference": "build/inventory/basic-ui-001.png",
    "preview_generated_from_firmware": ["build/zh/page_en.png", "build/zh/page_jp.png",
                                         "build/zh/page_zh_real.png"],
    "reproducible_command": "python tools/check_menu_screen.py --screenshot build/inventory/basic-ui-001.png --reference wordlists/time_set_reference.json --components build/127 --report build/zh/menu-screen-validation.json --comparison-image build/zh/time_set_reference_vs_render.png",
    "official_source": "https://www.icomeurope.com/wp-content/uploads/2024/07/ID-52PLUS_A_E_ENG_BM_0.pdf"
}
path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(report, ensure_ascii=False, indent=2))
PY
fi

say "10c. 横向拼接主流程生成的三语整屏"
run "$PY" tools/splice_main_outputs.py --build-dir "$OUT"

say "11. 回归：缺字与英文页"
run "$PY" tools/id52_zh_proto.py regress --patched-dir "$OUT/pack_input"

say "12. 重新封装并回读校验"
run "$PY" tools/id52_pack.py --base 52E127.dat --src "$OUT/pack_input" --out "$OUT/52E127-zh-proto-verify-only.dat"

say "13. 单元测试"
run "$PY" -m unittest discover -s tests -p "test_*.py"

say "完成。产物目录 $OUT"
ls -1 "$OUT"
