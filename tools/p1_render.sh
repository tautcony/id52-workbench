#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
GHIDRA=${GHIDRA:-/Users/tautcony/Tools/ghidra_12.0_PUBLIC/support/analyzeHeadless}
PY=${PY:-python3}
OUT=build/p1_render
mkdir -p "$OUT"
"$PY" tools/p1_render.py
SPECS=$(cat "$OUT/spec.txt")
PROJ=$(mktemp -d "$OUT/ghproj.XXXXXX")
trap 'rm -rf "$PROJ"' EXIT
rm -f "$OUT/text.bin"
"$GHIDRA" "$PROJ" p1 -import build/127/component1.elf -noanalysis \
  -scriptPath tools/ghidra -postScript PcodeRunLine.java 0 "$OUT/text.bin" "$SPECS" build/zh/component4.patched.bin >"$OUT/text.log" 2>&1
test "$(wc -c < "$OUT/text.bin" | tr -d ' ')" = 179200
"$PY" tools/id52_fb2png.py "$OUT/text.bin" "$OUT/text.png"
"$PY" tools/p1_render.py --verify "$OUT/text.bin"
