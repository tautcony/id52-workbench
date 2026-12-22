"""Probe vector 144 from the repository root with python -m tools.analysis.probe_vector144."""
import argparse
from pathlib import Path

from tools.analysis.paths import FIXTURES, PROBES
from tools.analysis.probe_hw import create_session

parser = argparse.ArgumentParser()
parser.add_argument("--start", type=int, default=0)
parser.add_argument("--correct-store", action="store_true")
parser.add_argument("--correct-boot-store", action="store_true")
parser.add_argument("--freeze-vol", action="store_true")
parser.add_argument("--out", type=Path, default=PROBES / "127/vector144")
args = parser.parse_args()
if not 0 <= args.start <= 3000:
    parser.error("--start must be between 0 and 3000")
s = create_session("127", str(FIXTURES / "52_JPN_250909.icf"), args.start)
visits = []


def observe(cpu, mem):
    pc = cpu.pc
    if pc == 0xFFEAF6F3:
        visits.append(s.ticks)
    elif pc in (0xFFEFA725, 0xFFECE29C):
        op, operand, value = (mem.fetch_u8(pc + i) for i in range(3))
        assert op == 0x3C and operand & 128
        address = cpu.r[operand >> 4 & 7] + 16 + (operand & 15)
        print(s.ticks, hex(pc), 'old', hex(cpu.r[operand >> 4 & 7] + (operand & 15)),
              'RX', hex(address), 'value', value, 'timer', mem.read_u16(0x44F62))
        if (args.correct_store if pc == 0xFFEFA725 else args.correct_boot_store):
            mem.write_u8(address, value)
            cpu.pc += 3
            return True
    elif pc == 0xFFEB8CD8:
        if mem.read_u8(0x4BE0A):
            print(s.ticks, 'exit flag', mem.read_u8(0x4BE0A))
    elif pc == 0xFFEB8138:
        print(s.ticks, 'boot flags', hex(mem.read_u8(0x4BDFF)))
    else:
        print(s.ticks, hex(pc), 'VOL timers', mem.read_u16(0x44F86), mem.read_u16(0x44F88))
    return False

for pc in (0xFFEAF6F3, 0xFFEFA725, 0xFFECE29C, 0xFFEB8CD8, 0xFFEB8138, 0xFFE8A352, 0xFFE8A034):
    s.hooks.register(pc, observe)
for t in range(args.start, 5500):
    if t == 3000:
        s.schedule_encoder({"encoder": "VOL", "delta": 1})
    prev = s.mem.read_u16(0x44F86)
    s._advance_ticks(1)
    if args.freeze_vol and s.mem.read_u16(0x44F86) > prev:
        s.mem.write_u16(0x44F86, prev)
    if s.status.startswith("trap"):
        raise RuntimeError(s.status)
print('vec144', s.icu.delivered[144], 'UI calls', len(visits), 'last', visits[-3:], 'PC', hex(s.cpu.pc))
name = f'v144-session-{args.start}-{int(args.correct_store)}-{int(args.correct_boot_store)}-{int(args.freeze_vol)}'
out = args.out
out.mkdir(parents=True, exist_ok=True)
(out / (name + ".png")).write_bytes(s.render_png())
