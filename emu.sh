#!/bin/sh
set -eu

root=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
python=pypy3.11
if [ "${1-}" = --python ]; then
    python=${2:?--python requires an interpreter}
    shift 2
fi

case "${1-}" in
    ui|p1) command=id52-emu-$1; shift ;;
    disasm) command=id52-disasm; shift ;;
    -h|--help)
        echo "Usage: ./emu.sh [--python VERSION] [ui|p1|disasm] [ARGS...]"
        echo "Defaults: pypy3.11, ui. Use ./emu.sh ui --help for UI options."
        exit 0 ;;
    ''|-*) command=id52-emu-ui ;;
    *) echo "Unknown emulator command: $1 (expected ui, p1 or disasm)" >&2; exit 2 ;;
esac

exec uv run --project "$root" --locked --isolated --python "$python" "$command" "$@"
