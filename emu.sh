#!/bin/sh
set -eu

root=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
python=pypy3.11
if [ "${1-}" = --python ]; then
    python=${2:?--python requires an interpreter}
    shift 2
fi

case "${1-}" in
    --*=*) ;;
    *.[dD][aA][tT]) set -- --dat "$@" ;;
    -h|--help) echo '用法: ./emu.sh [--python VERSION] [固件.dat] [界面参数...]（默认 PyPy 3.11）' ;;
esac

exec uv run --project "$root" --locked --isolated --python "$python" id52-emu "$@"
