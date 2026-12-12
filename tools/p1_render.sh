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
rm -f "$OUT/normal.bin" "$OUT/ramp3.bin"
"$GHIDRA" "$PROJ" p1 -import build/127/component1.elf -noanalysis \
  -scriptPath tools/ghidra -postScript PcodeRunLine.java 0 "$OUT/normal.bin" "$SPECS" build/zh/component4.patched.bin >"$OUT/normal.log" 2>&1
grep -q 'drawn=23/23' "$OUT/normal.log"
test "$(wc -c < "$OUT/normal.bin" | tr -d ' ')" = 179200
"$GHIDRA" "$PROJ" p1 -process component1.elf -noanalysis \
  -scriptPath tools/ghidra -postScript PcodeRunLine.java 3 "$OUT/ramp3.bin" "$SPECS" build/zh/component4.patched.bin >"$OUT/ramp3.log" 2>&1
grep -q 'drawn=23/23' "$OUT/ramp3.log"
test "$(wc -c < "$OUT/ramp3.bin" | tr -d ' ')" = 179200
"$PY" tools/id52_fb2png.py "$OUT/normal.bin" "$OUT/normal.png"
"$PY" tools/id52_fb2png.py "$OUT/ramp3.bin" "$OUT/ramp3.png"
"$PY" tools/p1_render.py --verify "$OUT/normal.bin" --ramp 0
"$PY" tools/p1_render.py --verify "$OUT/ramp3.bin" --ramp 3
