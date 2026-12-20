"""ID-52E 1.27 Screen Saver app (app_id=1).

Loads its dual-theme logo PNGs directly from `tools/apps/screensaver/assets/`
(with ZERO runtime dependency on `52PLUSE113.dat`). To re-extract PNGs from
`52PLUSE113.dat`, run `python3 -m tools.apps.screensaver.extract_assets`.
"""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path
from struct import pack, pack_into

from PIL import Image

from tools._id52 import dat
from tools.analysis.paths import PROBES
from tools.apps.screensaver.extract_assets import ASSETS_DIR, image_to_rgb565_be

BASE = 0xFFE00000
TABLE = 0x190000
MENU = 0x196000
OPTIONS = MENU + 0x80
TICKS = MENU + 0x100
LOGOS = 0x198000
LOGOS_NOR_TABLE = 0x197800  # 64 B descriptor table when pixel data lives in component4 NOR
MODEL = 0x4504A
THEME = 0xFFA7C3
STATE = 0x5F300
IDLE, SHIFT, ACTIVE, PENDING, SEED = (STATE + n for n in (0, 2, 4, 5, 6))
SETTING = 0x3BBD4 + 6984
ROM_HASH = "75bee0f8cd4ee512d83a22c27ad9d9881ac40e5c4abab40137bcb2902783a1ad"


def mov(reg, value):
    return bytes((0xFB, reg * 16 + 2)) + pack("<I", value)


def branch(pc, target, opcode=4):
    return bytes([opcode]) + (target - pc).to_bytes(3, "little", signed=True)


class Code:
    """Emit RX fetch-order bytes at component1 offsets, resolving local BRA.B labels."""

    def __init__(self, image, pc):
        self.image = image
        self.pc = pc
        self.labels = {}
        self.fixups = []

    def emit(self, *parts):
        for part in parts:
            data = bytes.fromhex(part) if isinstance(part, str) else part
            self.image[self.pc : self.pc + len(data)] = data
            self.pc += len(data)

    def label(self, name):
        self.labels[name] = self.pc

    def jump(self, opcode, label):
        self.fixups.append((self.pc, label))
        self.emit(bytes([opcode, 0]))

    def call(self, target):
        self.emit(branch(self.pc, target, 5))

    def hook(self, pc):
        self.image[pc : pc + 6] = branch(pc, self.pc) + b"\x03\x03"

    def finish(self):
        for pc, label in self.fixups:
            self.image[pc + 1] = pack("b", self.labels[label] - pc)[0]


def install(code, *, logos_table=LOGOS):
    # Reserve the first 16 bytes of the heap. Clear them with the timer init.
    code.hook(0xA4BDB)
    code.emit(mov(14, STATE), "e3e6 e7e601 e7e602 e7e603", mov(14, 0x4BA45))
    code.emit(branch(code.pc, 0xA4BE1))

    # Backlight activity and the 200 ms counter each displace one MOV.L.
    code.hook(0xFDCDA)
    code.emit("6e12")
    code.call(0x197300)
    code.emit("6f12", mov(14, 0x4F0B8))
    code.emit(branch(code.pc, 0xFDCE0))

    code.hook(0xA59E0)
    code.emit("6e15")
    code.call(0x197100)
    code.emit("6f15", mov(1, 0x44FB6))
    code.emit(branch(code.pc, 0xA59E6))

    # Timer: reject invalid settings before indexing, suppress PTT and menus.
    code.pc = 0x197100
    code.emit(mov(1, SETTING), "5812 6162")
    code.jump(0x25, "valid")
    code.emit("f81400")
    code.jump(0x2E, "reset")
    code.label("valid")
    code.emit("6102")
    code.jump(0x20, "reset")
    code.emit(mov(1, 0x47665), "f417")
    code.jump(0x21, "reset")
    code.emit(mov(1, 0x3D932), "5c13 6103")
    code.jump(0x20, "enabled")
    code.label("reset")
    code.emit(branch(code.pc, 0x197300))
    code.label("enabled")
    code.emit(mov(1, ACTIVE), "5813 6103")
    code.jump(0x21, "shift")
    code.emit(mov(1, PENDING), "5813 6103")
    code.jump(0x21, "pending")
    code.emit(mov(1, IDLE), "5c13 6213 d313", mov(4, BASE + TICKS), "6c22 4b24 ec44 4743")
    code.jump(0x23, "done")
    code.emit(mov(1, PENDING), "f81401")
    # Latch pending until the LCD is free, then count the first frame as due.
    code.label("pending")
    code.emit(mov(1, 0x47991), "5813 6103")
    code.jump(0x21, "done")
    code.emit(mov(1, PENDING), "f81400", mov(1, ACTIVE), "f81401", mov(1, SHIFT), "f81500", "7543fa")
    code.jump(0x2E, "update")
    code.label("shift")
    code.emit(mov(1, SHIFT), "5c13 6213")
    code.label("update")
    code.emit("d313 7553fa")
    code.jump(0x23, "done")
    code.emit("f81500", mov(1, SEED), "5812 6212 c312")
    code.emit(branch(code.pc, 0x89B03))
    code.label("done")
    code.emit("02")

    code.pc = 0x197300
    code.emit(mov(1, IDLE), "6602 e312", mov(1, PENDING), "f81400", mov(1, ACTIVE), "5812 6102")
    code.jump(0x20, "return")
    code.emit("f81400")
    code.emit(branch(code.pc, 0x89B03))
    code.label("return")
    code.emit("02")

    # Include saver transitions in the LCD task's message equality check.
    code.pc = 0x197380
    code.image[0x12B951:0x12B955] = branch(0x12B951, code.pc, 5)
    code.emit(mov(14, ACTIVE), "58ef 59e504 475f")
    code.jump(0x21, "changed")
    code.emit("610f")
    code.jump(0x20, "compare")
    code.emit("59ef02 59e505 475f")
    code.jump(0x21, "changed")
    code.label("compare")
    code.emit(branch(code.pc, 0x18BB06))
    code.label("changed")
    code.emit("6611 02")

    # Restore all dirty regions on wake. While active, skip ordinary overlays.
    code.pc = 0x197400
    code.hook(0x12B732)
    code.emit(mov(15, ACTIVE), "58ff 610f")
    code.jump(0x21, "render")
    code.emit(mov(1, STATE + 8), "5812 6102")
    code.jump(0x20, "normal")
    code.emit("f81400", mov(8, 0xFFFF), "ef81")
    code.call(0x12D808)
    code.emit("5b7e")
    code.label("normal")
    code.emit(mov(15, 0xFFE1B6AC))
    code.emit(branch(code.pc, 0x12B738))
    code.label("render")
    code.emit(mov(1, STATE + 8), "5812 6102")
    code.jump(0x20, "draw")
    code.emit(mov(2, SEED), "5822 591301 4723")
    code.jump(0x21, "draw")
    code.emit(branch(code.pc, 0x12B91B))
    code.label("draw")
    code.emit("f81401", mov(2, SEED), "5822 c71201", mov(1, 0xFFFF))
    code.call(0x12D808)
    code.emit(mov(1, 0x22), mov(2, 0xFFE159A8))
    code.call(0x111CB9)
    # Same model lookup as 0xFFE8A87D. Clamp invalid high nibbles to slot zero.
    code.emit(mov(15, MODEL), "58fe 684e 617e")
    code.jump(0x25, "model")
    code.emit("660e")
    code.label("model")
    code.emit("6c2e", mov(15, 0xFFE24CD4), "4bef ecfe", mov(5, 0xFFE03241), "fec5ee")
    # R4 = &logos[theme][model], R5 holds the LCG state.
    code.emit(mov(4, THEME), "5844 6c54 6c3e 4be4", mov(15, BASE + logos_table), "4bf4")
    code.emit(mov(5, SEED), "5855 6040")
    for size, load, store in [(320, "5c42", "d301"), (280, "5d4201", "9009")]:
        code.emit("74156d4ec641 72553930 ef51 6901 7621ff7f", mov(14, size), load, "432e ef1f fc23ef 4fef 43f1", store)
    # Native RGB565 blitter takes height, width, Point*, pixels.
    code.emit("5d4101 5c42 ef03 a84c")
    code.call(0x11023D)
    code.emit("6240")
    code.emit(branch(code.pc, 0x12B91B))
    code.finish()


def load_logos_from_assets(assets_dir: Path = ASSETS_DIR) -> tuple[bytes, list[tuple[int, int, int]]]:
    """Load deduplicated RGB565 Screen Saver logos from local PNG assets (no DAT needed)."""
    manifest_path = assets_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"Missing Screen Saver assets at {manifest_path}. "
            "Run `python3 -m tools.apps.screensaver.extract_assets` to extract them."
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    blob = bytearray()
    file_offsets: dict[str, int] = {}
    entries: list[tuple[int, int, int]] = []
    for slot in manifest["slots"]:
        fname = str(slot["file"])
        w, h = int(slot["width"]), int(slot["height"])
        if fname not in file_offsets:
            with Image.open(assets_dir / fname) as img:
                if img.size != (w, h):
                    raise ValueError(f"Logo {fname} size {img.size} != expected {(w, h)}")
                pixels = image_to_rgb565_be(img)
            file_offsets[fname] = len(blob)
            blob.extend(pixels)
        entries.append((w, h, file_offsets[fname]))
    return bytes(blob), entries


def install_logos(image, *, assets_dir: Path = ASSETS_DIR):
    """Place local PNG logos directly into component1.bin @ 0x198000 (legacy standalone mode)."""
    pixel_blob, entries = load_logos_from_assets(assets_dir)
    pixel_start = LOGOS + 64
    if pixel_start + len(pixel_blob) > 0x1A8000:
        raise ValueError("Screen Saver logos overflow legacy comp1 area")
    image[pixel_start : pixel_start + len(pixel_blob)] = pixel_blob
    for idx, (w, h, rel_off) in enumerate(entries):
        pack_into(">HHI", image, LOGOS + idx * 8, w, h, BASE + pixel_start + rel_off)


def _apply_common(image, *, logos_table=LOGOS):
    """Relocate settings table, append Screen Saver item, and emit RX hooks."""
    # Index 311 clones Dim Timer, using the setting pointer as the record base.
    image[TABLE : TABLE + 311 * 68] = image[0x2AF58:0x301F4]
    row = bytearray(image[0x2E07C:0x2E0C0])
    for offset, value in [
        (0, SETTING),
        (16, 6 << 24),
        (44, BASE + MENU + 80),
        (56, BASE + MENU + 80),
        (64, BASE + OPTIONS),
    ]:
        pack_into(">I", row, offset, value)
    image[TABLE + 311 * 68 : TABLE + 312 * 68] = row
    image[MENU : MENU + 75] = image[0x26DC:0x26EE] + pack(">BH", 2, 311) + image[0x26EE:0x2724]
    image[MENU + 80 : MENU + 93] = b"Screen Saver\0"
    pack_into(">B3xI", image, 0x200D4, 25, BASE + MENU)
    minutes = (0, 1, 2, 5, 15, 30, 60)
    pos = OPTIONS + 56
    for i, minute in enumerate(minutes):
        label = (f"{minute}min" if minute else "OFF").encode() + b"\0"
        for lang in (0, 7):
            pack_into(">I", image, OPTIONS + 4 * (lang + i), BASE + pos)
        image[pos : pos + len(label)] = label
        pos += len(label)
        pack_into(">I", image, TICKS + 4 * i, minute * 300)
    rx = bytearray(dat.word_swap(image))
    # Redirect only MOV.L immediates in the executable area.
    old_base = pack("<I", 0xFFE2AF58)
    sites = list(re.finditer(re.escape(old_base), rx[:TABLE]))
    if len(sites) != 56:
        raise ValueError("Unexpected descriptor reference count")
    for match in sites:
        pc = match.start()
        if rx[pc - 2] != 0xFB or rx[pc - 1] & 15 != 2:
            raise ValueError(f"Unexpected descriptor reference at {pc:#x}")
        pack_into("<I", rx, pc, BASE + TABLE)
    install(Code(rx, 0x197000), logos_table=logos_table)
    return dat.word_swap(rx)


def install_bundle(ctx, *, assets_dir: Path = ASSETS_DIR):
    """Install Screen Saver via App Hub: 32 KiB comp1 (code+table) + 53 KiB comp4 NOR logos."""
    from tools.apps import app_hub as hub

    ctx.reserve_comp1(TABLE, 0x198000, "screensaver")
    ctx.reserve_ram(STATE, STATE + 16, "screensaver")

    app_id = ctx.alloc_app_id()
    pixel_blob, entries = load_logos_from_assets(assets_dir)
    nor_blob = hub.pack_nor_resource(app_id, 1, pixel_blob, flags=hub.NOR_FLAG_RGB565_DIRECT)
    nor_va, nor_size = ctx.alloc_nor(nor_blob, "screensaver")
    pixel_base = nor_va + hub.NOR_RES_HDR_SIZE
    for idx, (w, h, rel_off) in enumerate(entries):
        pack_into(">HHI", ctx.comp1, LOGOS_NOR_TABLE + idx * 8, w, h, pixel_base + rel_off)

    ctx.comp1[:] = _apply_common(ctx.comp1, logos_table=LOGOS_NOR_TABLE)
    ctx.settings_table_relocated = True
    ctx.next_setting_idx = 312
    # Register generic hook-chain targets for downstream apps
    ctx.startup_next = 0x197000
    ctx.lcd_cmp_next = 0x197380
    ctx.lcd_draw_next = 0x197400
    ctx.on_activity_fns.append(0x197300)
    ctx.register_app(
        hub.AppDescriptor(
            app_id=app_id,
            flags=hub.FLAG_DUAL_THEME | hub.FLAG_USES_EEPROM,
            app_ver=0x00020000,
            slug="screensaver",
            code_start=BASE + TABLE,
            code_size=0x8000,
            nor_res_addr=nor_va,
            nor_res_size=nor_size,
            ram_state_addr=STATE,
            ram_state_size=16,
            eeprom_slot=0,
            fn_on_render=BASE + 0x197400,
        )
    )
    print(
        f"Screen Saver (App Hub + NOR): comp1={0x8000} B @ {BASE + TABLE:#010x} "
        f"(freed 64 KiB comp1), comp4 NOR={nor_size} B @ {nor_va:#010x}, RAM=16 B @ {STATE:#x}"
    )


def patch(original, *, assets_dir: Path = ASSETS_DIR):
    if sha256(original).hexdigest() != ROM_HASH:
        raise ValueError("Expected factory 52E127 component1")
    image = bytearray(original)
    if image[TABLE:0x1A8000].strip(b"\xff"):
        raise ValueError("Injection area occupied")
    install_logos(image, assets_dir=assets_dir)
    image[0x51FF0:0x51FF4] = pack(">I", STATE + 16)
    return _apply_common(image, logos_table=LOGOS)


def build_dat(path, transform):
    raw = Path("52E127.dat").read_bytes()
    if sha256(raw).hexdigest() != "e89a917dc934fcb975f1021babf449006901f464fd0816d8a2c564403b67c9ce":
        raise ValueError("Expected unmodified 52E127.dat")
    components, report = dat.unpack(raw)
    images = [data for _, data in components]
    images[0] = transform(images[0])
    blocks = [raw[c["offset"] : c["offset"] + c["stored_size"]] for c in report["components"]]
    out = dat.pack(images, report["header_versions"], preserved=[None, *blocks[1:]])
    if [data for _, data in dat.unpack(out)[0]] != images:
        raise ValueError("DAT readback mismatch")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out)
    print(f"{path}  SHA-256 {sha256(out).hexdigest()}")


if __name__ == "__main__":
    build_dat(PROBES / "127/screensaver/screensaver.dat", patch)
