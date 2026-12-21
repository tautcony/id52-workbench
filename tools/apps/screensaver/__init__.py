"""ID-52E 1.27 Screen Saver app (app_id=1).

Loads dual-theme logo PNGs from `tools/apps/screensaver/assets/`.
To re-extract PNGs from `52PLUSE113.dat`, run `python3 -m tools.apps.screensaver.extract_assets`.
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

    def startup(self, profile, next_pc, *clear_state):
        self.hook(profile.ss_startup)
        # MOV.L #imm,R1 leaves R14 live for the following MOV.B R6,[R14].
        preserve = profile.ss_startup_op == b"\xfb\x12"
        if preserve:
            self.emit("6eef")
        self.emit(*clear_state)
        if preserve:
            self.emit("6fef")
        if next_pc is None:
            self.emit(profile.ss_startup_op + pack("<I", profile.ss_startup_ram))
            next_pc = profile.ss_startup + 6
        self.emit(branch(self.pc, next_pc))

    def finish(self):
        for pc, label in self.fixups:
            self.image[pc + 1] = pack("b", self.labels[label] - pc)[0]


def install(code, *, logos_table=LOGOS, profile=None):
    if profile is None:
        from tools.apps import fw_resolve

        profile = fw_resolve.resolve_profile(dat.word_swap(code.image))
    p = profile
    ss_setting = p.settings_base + 6984

    # Reserve the first 16 bytes of the heap. Clear them with the timer init.
    code.startup(p, None, mov(14, STATE), "e3e6 e7e601 e7e602 e7e603")

    # Backlight activity and the 200 ms counter each displace one MOV.L.
    code.hook(p.ss_backlight)
    code.emit("6e12")
    code.call(0x197300)
    code.emit("6f12", mov(14, p.ss_backlight_ram))
    code.emit(branch(code.pc, p.ss_backlight + 6))

    code.hook(p.ss_200ms)
    code.emit("6e15")
    code.call(0x197100)
    code.emit("6f15", mov(1, p.ss_200ms_ram))
    code.emit(branch(code.pc, p.ss_200ms + 6))

    # Timer: reject invalid settings before indexing, suppress PTT and menus.
    code.pc = 0x197100
    code.emit(mov(1, ss_setting), "5812 6162")
    code.jump(0x25, "valid")
    code.emit("f81400")
    code.jump(0x2E, "reset")
    code.label("valid")
    code.emit("6102")
    code.jump(0x20, "reset")
    code.emit(mov(1, p.ram_ptt), "f417")
    code.jump(0x21, "reset")
    code.emit(mov(1, p.ram_screen), "5c13 6103")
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
    code.emit(mov(1, p.ram_ss_busy), "5813 6103")
    code.jump(0x21, "done")
    code.emit(mov(1, PENDING), "f81400", mov(1, ACTIVE), "f81401", mov(1, SHIFT), "f81500", "7543fa")
    code.jump(0x2E, "update")
    code.label("shift")
    code.emit(mov(1, SHIFT), "5c13 6213")
    code.label("update")
    code.emit("d313 7553fa")
    code.jump(0x23, "done")
    code.emit("f81500", mov(1, SEED), "5812 6212 c312")
    code.emit(branch(code.pc, p.fn_89b03))
    code.label("done")
    code.emit("02")

    code.pc = 0x197300
    code.emit(mov(1, IDLE), "6602 e312", mov(1, PENDING), "f81400", mov(1, ACTIVE), "5812 6102")
    code.jump(0x20, "return")
    code.emit("f81400")
    code.emit(branch(code.pc, p.fn_89b03))
    code.label("return")
    code.emit("02")

    # Include saver transitions in the LCD task's message equality check.
    code.pc = 0x197380
    code.image[p.ss_lcd_cmp : p.ss_lcd_cmp + 4] = branch(p.ss_lcd_cmp, code.pc, 5)
    code.emit(mov(14, ACTIVE), "58ef 59e504 475f")
    code.jump(0x21, "changed")
    code.emit("610f")
    code.jump(0x20, "compare")
    code.emit("59ef02 59e505 475f")
    code.jump(0x21, "changed")
    code.label("compare")
    code.emit(branch(code.pc, p.ss_lcd_cmp_target))
    code.label("changed")
    code.emit("6611 02")

    # Restore all dirty regions on wake. While active, skip ordinary overlays.
    code.pc = 0x197400
    code.hook(p.ss_lcd_draw)
    code.emit(mov(15, ACTIVE), "58ff 610f")
    code.jump(0x21, "render")
    code.emit(mov(1, STATE + 8), "5812 6102")
    code.jump(0x20, "normal")
    code.emit("f81400", mov(8, 0xFFFF), "ef81")
    code.call(p.fn_12d808)
    code.emit("5b7e")
    code.label("normal")
    code.emit(mov(15, p.ss_lcd_draw_imm))
    code.emit(branch(code.pc, p.ss_lcd_draw + 6))
    code.label("render")
    code.emit(mov(1, STATE + 8), "5812 6102")
    code.jump(0x20, "draw")
    code.emit(mov(2, SEED), "5822 591301 4723")
    code.jump(0x21, "draw")
    code.emit(branch(code.pc, p.fn_12b91b))
    code.label("draw")
    code.emit("f81401", mov(2, SEED), "5822 c71201", mov(1, 0xFFFF))
    code.call(p.fn_12d808)
    code.emit(mov(1, 0x22), mov(2, p.data_159a8))
    code.call(p.fn_111cb9)
    # Same model lookup as stock firmware. Clamp invalid high nibbles to slot zero.
    code.emit(mov(15, p.model_ram), "58fe 684e 617e")
    code.jump(0x25, "model")
    code.emit("660e")
    code.label("model")
    code.emit("6c2e", mov(15, p.data_24cd4), "4bef ecfe", mov(5, p.data_03241), "fec5ee")
    # R4 = &logos[theme][model], R5 holds the LCG state.
    code.emit(mov(4, p.theme_ram), "5844 6c54 6c3e 4be4", mov(15, BASE + logos_table), "4bf4")
    code.emit(mov(5, SEED), "5855 6040")
    for size, load, store in [(320, "5c42", "d301"), (280, "5d4201", "9009")]:
        code.emit("74156d4ec641 72553930 ef51 6901 7621ff7f", mov(14, size), load, "432e ef1f fc23ef 4fef 43f1", store)
    # Native RGB565 blitter takes height, width, Point*, pixels.
    code.emit("5d4101 5c42 ef03 a84c")
    code.call(p.fn_11023d)
    code.emit("6240")
    code.emit(branch(code.pc, p.fn_12b91b))
    code.finish()


def load_logos_from_assets(assets_dir: Path = ASSETS_DIR) -> tuple[bytes, list[tuple[int, int, int]]]:
    """Load deduplicated RGB565 Screen Saver logos from local PNG assets."""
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
    """Place local PNG logos into component1.bin @ 0x198000 (standalone mode)."""
    pixel_blob, entries = load_logos_from_assets(assets_dir)
    pixel_start = LOGOS + 64
    if pixel_start + len(pixel_blob) > 0x1A8000:
        raise ValueError("Screen Saver logos overflow comp1 area")
    image[pixel_start : pixel_start + len(pixel_blob)] = pixel_blob
    for idx, (w, h, rel_off) in enumerate(entries):
        pack_into(">HHI", image, LOGOS + idx * 8, w, h, BASE + pixel_start + rel_off)


def _apply_common(image, *, logos_table=LOGOS, profile=None, translations=None):
    """Relocate settings table, append Screen Saver item, and emit RX hooks."""
    if profile is None:
        from tools.apps import fw_resolve

        profile = fw_resolve.resolve_profile(image)
    p = profile
    tbl_size = p.settings_count * 68
    ss_idx = p.settings_count
    ss_setting = p.settings_base + 6984

    # Append Screen Saver cloning Dim Timer, using the setting pointer as the record base.
    image[TABLE : TABLE + tbl_size] = image[p.settings_tbl : p.settings_tbl + tbl_size]
    row = bytearray(image[p.dim_timer_off : p.dim_timer_off + 68])
    for offset, value in [
        (0, ss_setting),
        (16, 6 << 24),
        (44, BASE + MENU + 80),
        (56, BASE + MENU + 80),
        (64, BASE + OPTIONS),
    ]:
        pack_into(">I", row, offset, value)
    image[TABLE + ss_idx * 68 : TABLE + (ss_idx + 1) * 68] = row
    m_off = p.menu_ss_items
    image[MENU : MENU + 75] = image[m_off : m_off + 18] + pack(">BH", 2, ss_idx) + image[m_off + 18 : m_off + 72]
    translations = translations or {}
    title = b"Screen Saver"
    image[MENU + 80 : MENU + 93] = title + b"\0"
    if title in translations:
        translated = translations[title] + b"\0"
        if MENU + 93 + len(translated) > OPTIONS:
            raise ValueError("Screen Saver title exceeds reserved space")
        image[MENU + 93 : MENU + 93 + len(translated)] = translated
        pack_into(">I", image, TABLE + ss_idx * 68 + 56, BASE + MENU + 93)
    pack_into(">B3xI", image, p.menu_tbl + p.menu_ss_idx * 12, 25, BASE + MENU)
    minutes = (0, 1, 2, 5, 15, 30, 60)
    pos = OPTIONS + 56
    translated_pos = TICKS + 4 * len(minutes)
    for i, minute in enumerate(minutes):
        source = (f"{minute}min" if minute else "OFF").encode()
        pack_into(">I", image, OPTIONS + 4 * i, BASE + pos)
        image[pos : pos + len(source) + 1] = source + b"\0"
        second = pos
        if source in translations:
            label = translations[source] + b"\0"
            if translated_pos + len(label) > 0x197000:
                raise ValueError("Screen Saver options exceed reserved space")
            second = translated_pos
            image[second : second + len(label)] = label
            translated_pos += len(label)
        pack_into(">I", image, OPTIONS + 4 * (len(minutes) + i), BASE + second)
        pos += len(source) + 1
        pack_into(">I", image, TICKS + 4 * i, minute * 300)
    rx = bytearray(dat.word_swap(image))
    # Redirect only MOV.L immediates in the executable area.
    old_base = pack("<I", BASE + p.settings_tbl)
    sites = list(re.finditer(re.escape(old_base), rx[:TABLE]))
    if len(sites) != p.settings_refs:
        raise ValueError(f"Unexpected descriptor reference count: {len(sites)} != {p.settings_refs}")
    for match in sites:
        pc = match.start()
        if rx[pc - 2] != 0xFB or rx[pc - 1] & 15 != 2:
            raise ValueError(f"Unexpected descriptor reference at {pc:#x}")
        pack_into("<I", rx, pc, BASE + TABLE)
    install(Code(rx, 0x197000), logos_table=logos_table, profile=p)
    return dat.word_swap(rx)


def install_bundle(ctx, *, assets_dir: Path = ASSETS_DIR):
    """Install Screen Saver via App Hub: 32 KiB comp1 (code+table) + 53 KiB comp4 NOR logos."""
    from tools.apps import app_hub as hub

    p = ctx.profile
    ctx.reserve_comp1(TABLE, 0x198000, "screensaver")
    ctx.reserve_ram(STATE, STATE + 16, "screensaver")

    app_id = ctx.alloc_app_id()
    pixel_blob, entries = load_logos_from_assets(assets_dir)
    nor_blob = hub.pack_nor_resource(app_id, 1, pixel_blob, flags=hub.NOR_FLAG_RGB565_DIRECT)
    nor_va, nor_size = ctx.alloc_nor(nor_blob, "screensaver")
    pixel_base = nor_va + hub.NOR_RES_HDR_SIZE
    for idx, (w, h, rel_off) in enumerate(entries):
        pack_into(">HHI", ctx.comp1, LOGOS_NOR_TABLE + idx * 8, w, h, pixel_base + rel_off)

    ctx.comp1[:] = _apply_common(
        ctx.comp1, logos_table=LOGOS_NOR_TABLE, profile=p, translations=ctx.app_labels.get("screensaver")
    )
    ctx.settings_table_relocated = True
    ctx.next_setting_idx = p.settings_count + 1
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
        f"Screen Saver (App Hub): comp1={0x8000} B @ {BASE + TABLE:#010x}, "
        f"comp4 NOR={nor_size} B @ {nor_va:#010x}, RAM=16 B @ {STATE:#x}"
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
