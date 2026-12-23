"""ID-52E 1.27 Screen Saver app (app_id=1).

Loads dual-theme logo PNGs from `tools/apps/screensaver/assets/`.
To re-extract PNGs from `52PLUSE113.dat`, run `python3 -m tools.apps.screensaver.extract_assets --out tools/apps/screensaver/assets`.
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
from tools.apps.rx_asm import (
    BASE,
    R0,
    R1,
    R2,
    R3,
    R4,
    R5,
    R6,
    R7,
    R8,
    R14,
    R15,
    RxAsm,
    branch,
    disp,
    idx,
    ind,
)
from tools.apps.screensaver.extract_assets import ASSETS_DIR, image_to_rgb565_be

TABLE = 0x1A2000
MENU = 0x1A8000
OPTIONS = MENU + 0x80
TICKS = MENU + 0x100
LOGOS = 0x1B0000
LOGOS_NOR_TABLE = 0x1A9800  # 64 B descriptor table when pixel data lives in component4 NOR
MODEL = 0x4504A
THEME = 0xFFA7C3
STATE = 0x74100
IDLE, SHIFT, ACTIVE, PENDING, SEED = (STATE + n for n in (0, 2, 4, 5, 6))
SETTING = 0x3BBD4 + 6984
ROM_HASH = "75bee0f8cd4ee512d83a22c27ad9d9881ac40e5c4abab40137bcb2902783a1ad"


def install(code: RxAsm, *, logos_table=LOGOS, profile=None):
    if profile is None:
        from tools.apps import fw_resolve

        profile = fw_resolve.resolve_profile(dat.word_swap(code.image))
    p = profile
    c = code
    ss_setting = p.settings_base + 6984

    # Reserve the first 16 bytes of the heap. Clear them with the timer init.
    def _clear_state() -> None:
        c.mov_l(STATE, R14)
        for off in range(0, 16, 4):
            c.mov_l(R6, disp(R14, off))

    c.startup(p, None, _clear_state)

    # Backlight activity and the 200 ms counter each displace one MOV.L.
    c.hook(p.ss_backlight)
    c.pushm(R1, R2)
    c.call(0x1A9300)
    c.popm(R1, R2)
    c.mov_l(p.ss_backlight_ram, R14)
    c.bra_a(p.ss_backlight + 6)

    c.hook(p.ss_200ms)
    c.pushm(R1, R5)
    c.call(0x1A9100)
    c.popm(R1, R5)
    c.mov_l(p.ss_200ms_ram, R1)
    c.bra_a(p.ss_200ms + 6)

    # Timer: reject invalid settings before indexing, suppress PTT and menus.
    c.pc = 0x1A9100
    c.mov_l(ss_setting, R1)
    c.movu_b(ind(R1), R2)
    c.cmp(6, R2)
    c.bleu("valid")
    c.mov_b(0, ind(R1))
    c.bra("reset")
    c.label("valid")
    c.cmp(0, R2)
    c.beq("reset")
    c.mov_l(p.ram_ptt, R1)
    c.btst(7, ind(R1))
    c.bne("reset")
    c.mov_l(p.ram_screen, R1)
    c.movu_w(ind(R1), R3)
    c.cmp(0, R3)
    c.beq("enabled")
    c.label("reset")
    c.bra_a(0x1A9300)
    c.label("enabled")
    c.mov_l(ACTIVE, R1)
    c.movu_b(ind(R1), R3)
    c.cmp(0, R3)
    c.bne("shift")
    c.mov_l(PENDING, R1)
    c.movu_b(ind(R1), R3)
    c.cmp(0, R3)
    c.bne("pending")
    c.mov_l(IDLE, R1)
    c.movu_w(ind(R1), R3)
    c.add(1, R3)
    c.mov_w(R3, ind(R1))
    c.mov_l(BASE + TICKS, R4)
    c.shll(2, R2)
    c.add(R2, R4)
    c.mov_l(ind(R4), R4)
    c.cmp(R4, R3)
    c.bltu("done")
    c.mov_l(PENDING, R1)
    c.mov_b(1, ind(R1))
    # Latch pending until the LCD is free, then count the first frame as due.
    c.label("pending")
    c.mov_l(p.ram_ss_busy, R1)
    c.movu_b(ind(R1), R3)
    c.cmp(0, R3)
    c.bne("done")
    c.mov_l(PENDING, R1)
    c.mov_b(0, ind(R1))
    c.mov_l(ACTIVE, R1)
    c.mov_b(1, ind(R1))
    c.mov_l(SHIFT, R1)
    c.mov_w(0, ind(R1))
    c.mov_l(0xFA, R3)
    c.bra("update")
    c.label("shift")
    c.mov_l(SHIFT, R1)
    c.movu_w(ind(R1), R3)
    c.add(1, R3)
    c.label("update")
    c.mov_w(R3, ind(R1))
    c.cmp(0xFA, R3)
    c.bltu("done")
    c.mov_w(0, ind(R1))
    c.mov_l(SEED, R1)
    c.movu_b(ind(R1), R2)
    c.add(1, R2)
    c.mov_b(R2, ind(R1))
    c.bra_a(p.fn_89b03)
    c.label("done")
    c.rts()

    c.pc = 0x1A9300
    c.mov_l(IDLE, R1)
    c.mov_l(0, R2)
    c.mov_l(R2, ind(R1))
    c.mov_l(PENDING, R1)
    c.mov_b(0, ind(R1))
    c.mov_l(ACTIVE, R1)
    c.movu_b(ind(R1), R2)
    c.cmp(0, R2)
    c.beq("return")
    c.mov_b(0, ind(R1))
    c.bra_a(p.fn_89b03)
    c.label("return")
    c.rts()

    # Include saver transitions in the LCD task's message equality check.
    c.pc = 0x1A9380
    c.image[p.ss_lcd_cmp : p.ss_lcd_cmp + 4] = branch(p.ss_lcd_cmp, c.pc, 5)
    c.mov_l(ACTIVE, R14)
    c.movu_b(ind(R14), R15)
    c.movu_b(disp(R14, 4), R5)
    c.cmp(R5, R15)
    c.bne("changed")
    c.cmp(0, R15)
    c.beq("compare")
    c.movu_b(disp(R14, 2), R15)
    c.movu_b(disp(R14, 5), R5)
    c.cmp(R5, R15)
    c.bne("changed")
    c.label("compare")
    c.bra_a(p.ss_lcd_cmp_target)
    c.label("changed")
    c.mov_l(1, R1)
    c.rts()

    # Restore all dirty regions on wake. While active, skip ordinary overlays.
    c.pc = 0x1A9400
    c.hook(p.ss_lcd_draw)
    c.mov_l(ACTIVE, R15)
    c.movu_b(ind(R15), R15)
    c.cmp(0, R15)
    c.bne("render")
    c.mov_l(STATE + 8, R1)
    c.movu_b(ind(R1), R2)
    c.cmp(0, R2)
    c.beq("normal")
    c.mov_b(0, ind(R1))
    c.mov_l(0xFFFF, R8)
    c.mov_l(R8, R1)
    c.call(p.fn_12d808)
    c.movu_b(R7, R14)
    c.label("normal")
    c.mov_l(p.ss_lcd_draw_imm, R15)
    c.bra_a(p.ss_lcd_draw + 6)
    c.label("render")
    c.mov_l(STATE + 8, R1)
    c.movu_b(ind(R1), R2)
    c.cmp(0, R2)
    c.beq("draw")
    c.mov_l(SEED, R2)
    c.movu_b(ind(R2), R2)
    c.movu_b(disp(R1, 1), R3)
    c.cmp(R2, R3)
    c.bne("draw")
    c.bra_a(p.fn_12b91b)
    c.label("draw")
    c.mov_b(1, ind(R1))
    c.mov_l(SEED, R2)
    c.movu_b(ind(R2), R2)
    c.mov_b(R2, disp(R1, 1))
    c.mov_l(0xFFFF, R1)
    c.call(p.fn_12d808)
    c.mov_l(0x22, R1)
    c.mov_l(p.data_159a8, R2)
    c.call(p.fn_111cb9)
    # Same model lookup as stock firmware. Clamp invalid high nibbles to slot zero.
    c.mov_l(p.model_ram, R15)
    c.movu_b(ind(R15), R14)
    c.shlr(4, R14)
    c.cmp(7, R14)
    c.bleu("model")
    c.mov_l(0, R14)
    c.label("model")
    c.shll(2, R14)
    c.mov_l(p.data_24cd4, R15)
    c.add(R14, R15)
    c.mov_l(ind(R15), R14)
    c.mov_l(p.data_03241, R5)
    c.movu_b(idx(R5, R14), R14)
    # R4 = &logos[theme][model], R5 holds the LCG state.
    c.mov_l(p.theme_ram, R4)
    c.movu_b(ind(R4), R4)
    c.shll(5, R4)
    c.shll(3, R14)
    c.add(R14, R4)
    c.mov_l(BASE + logos_table, R15)
    c.add(R15, R4)
    c.mov_l(SEED, R5)
    c.movu_b(ind(R5), R5)
    c.sub(4, R0)
    for size, load_mem, store_mem in [(320, ind(R4), ind(R0)), (280, disp(R4, 2), disp(R0, 2))]:
        c.mul(0x41C64E6D, R5)
        c.add(0x3039, R5, R5)
        c.mov_l(R5, R1)
        c.shlr(16, R1)
        c.and_(0x7FFF, R1)
        c.mov_l(size, R14)
        c.movu_w(load_mem, R2)
        c.sub(R2, R14)
        c.mov_l(R1, R15)
        c.div(R14, R15)
        c.mul(R14, R15)
        c.sub(R15, R1)
        c.mov_w(R1, store_mem)
    # Native RGB565 blitter takes height, width, Point*, pixels.
    c.movu_w(disp(R4, 2), R1)
    c.movu_w(ind(R4), R2)
    c.mov_l(R0, R3)
    c.mov_l(disp(R4, 4), R4)
    c.call(p.fn_11023d)
    c.add(4, R0)
    c.bra_a(p.fn_12b91b)
    c.finish()


def load_logos_from_assets(assets_dir: Path = ASSETS_DIR) -> tuple[bytes, list[tuple[int, int, int]]]:
    """Load deduplicated RGB565 Screen Saver logos from local PNG assets."""
    manifest_path = assets_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"Missing Screen Saver assets at {manifest_path}. "
            "Run `python3 -m tools.apps.screensaver.extract_assets --out tools/apps/screensaver/assets` to extract them."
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
    """Place local PNG logos into component1.bin @ 0x1B0000 (standalone mode)."""
    pixel_blob, entries = load_logos_from_assets(assets_dir)
    pixel_start = LOGOS + 64
    if pixel_start + len(pixel_blob) > 0x1C0000:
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
            if translated_pos + len(label) > 0x1A9000:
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
    install(RxAsm(rx, 0x1A9000), logos_table=logos_table, profile=p)
    return dat.word_swap(rx)


def install_bundle(ctx, *, assets_dir: Path = ASSETS_DIR):
    """Install Screen Saver via App Hub: 32 KiB comp1 (code+table) + 53 KiB comp4 NOR logos."""
    from tools.apps import app_hub as hub

    p = ctx.profile
    ctx.reserve_comp1(TABLE, 0x1AA000, "screensaver")
    ctx.reserve_ram(STATE, STATE + 16, "screensaver")
    ctx.ram_cursor = max(ctx.ram_cursor, STATE + 16)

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
    ctx.startup_next = 0x1A9000
    ctx.lcd_cmp_next = 0x1A9380
    ctx.lcd_draw_next = 0x1A9400
    ctx.on_activity_fns.append(0x1A9300)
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
            fn_on_render=BASE + 0x1A9400,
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
    if image[TABLE:0x1AA000].strip(b"\xff"):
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
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=PROBES / "127/screensaver/screensaver.dat")
    build_dat(parser.parse_args().out, patch)
