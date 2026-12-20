"""ID-52E Memory Channel Scope app (dynamically resolved across v1.22 / v1.25 / v1.27+).

Loads its pre-extracted PLUS RX code snippets & menu labels directly from
`tools/apps/memory_scope/assets/plus_snippets.json` (with ZERO runtime
dependency on `52PLUSE113.dat`). To re-extract from `52PLUSE113.dat`, run
`python3 -m tools.apps.memory_scope.extract_assets`.
"""

from __future__ import annotations

import json
from pathlib import Path
from struct import pack, pack_into

from tools._id52 import dat
from tools.analysis.paths import PROBES
from tools.apps import fw_resolve, screensaver as ss
from tools.apps.memory_scope.extract_assets import ASSETS_DIR
from tools.apps.screensaver import BASE, Code, branch, mov

STATE = 0x5F310
STRIDE = 0xF8
SLOTS = 0x16
FREQ = 0x1A8000
MODE = FREQ + 0x100
UPDATE = FREQ + 0x200
CENTER = FREQ + 0x400
GROUP = FREQ + 0x500
STEP = FREQ + 0x700
LINEAR = FREQ + 0x800
COUNT = FREQ + 0xA00
SCOPE = 0x40118
OUT = PROBES / "127/memory-scope"


def near(pc, target):
    return b"\x39" + pack("<h", target - pc)


def _load_assets(assets_dir: Path = ASSETS_DIR) -> dict:
    p = assets_dir / "plus_snippets.json"
    if not p.exists():
        raise FileNotFoundError(
            f"Missing Memory Scope assets at {p}. "
            "Run `python3 -m tools.apps.memory_scope.extract_assets` to extract them."
        )
    return json.loads(p.read_text(encoding="utf-8"))


def install(
    rx,
    snippets: dict,
    *,
    profile: fw_resolve.FirmwareProfile | None = None,
    startup_next: int | None = None,
):
    p = profile if profile is not None else fw_resolve.resolve_profile(dat.word_swap(rx))

    def port(name: str, dest: int, calls: dict[int, int]):
        info = snippets[name]
        start = int(info["start"])
        raw = bytes.fromhex(info["hex"])
        rx[dest : dest + len(raw)] = raw
        for pc, target in calls.items():
            rel = pc - start
            site = dest + rel
            if raw[rel] == 5:
                rx[site : site + 4] = branch(site, target, 5)
            elif raw[rel] == 0x39:
                rx[site : site + 3] = near(site, target)
            else:
                raise ValueError(f"Unexpected call at {pc:#x}")

    # Grouped memories use mode 2. Recenter on the actual group/channel.
    port(
        "center",
        CENTER,
        {
            0xC3D1C: p.fn_98693,
            0xC3D28: p.fn_ee3e2,
            0xC3D30: p.fn_ee402,
            0xC3D3A: p.fn_98d1b,
            0xC3D42: p.fn_98cc3,
        },
    )
    port("group", GROUP, {0xC46ED: COUNT + 4, 0xC4702: CENTER, 0xC471D: CENTER, 0xC4773: STEP, 0xC47F5: STEP})
    for pc in (0xC4758, 0xC47DA):
        site = GROUP + pc - 0xC46E0
        rx[site : site + 6] = mov(1, p.settings_base)
    port("step", STEP, {0xD6463: p.fn_9e8df, 0xD6473: p.fn_9ec65, 0xD6493: p.fn_9e8df})
    port(
        "linear",
        LINEAR,
        {
            0xF00B1: p.fn_ecfed,
            0xF00B9: p.fn_ee402,
            0xF00C1: p.fn_ee3e2,
            0xF0104: p.fn_ee23b,
            0xF017C: p.fn_ee23b,
        },
    )
    c = Code(rx, COUNT)
    c.emit(branch(c.pc, p.fn_b5830))
    c.emit(branch(c.pc, p.fn_b5983))

    # R1 = band. Return a pointer to the selected slot in R1, or zero for VFO/CALL.
    c.pc = UPDATE
    c.emit("6e6b ef16")
    c.call(p.fn_b593c)
    c.emit("6101")
    c.jump(0x20, "skip")
    c.emit("ef61")
    c.call(p.fn_98693)
    c.emit("ef17 6101")
    c.jump(0x20, "supported")
    c.emit("6121")
    c.jump(0x21, "skip")
    c.label("supported")
    c.emit("ef61")
    c.call(p.fn_b5a0e)
    c.emit("ef18")
    c.call(p.fn_b5830)
    c.emit("ef19 4798")
    c.jump(0x22, "skip")
    c.emit("ef6a 761af800", mov(11, STATE), "4bab ef61")
    c.call(CENTER)
    # Cache key: packed group/channel, mode and count. Refresh on sweep wrap.
    c.emit("ecb2 4721")
    c.jump(0x21, "fill")
    c.emit("59b204 4772")
    c.jump(0x21, "fill")
    c.emit("59b205 4792")
    c.jump(0x21, "fill")
    c.emit("59b206 4728")
    c.jump(0x22, "ready")
    c.label("fill")
    c.emit("e3b1 c7b704 c7b905 71b116 ef92 ef63 6107")
    c.jump(0x20, "linear")
    c.call(GROUP)
    c.jump(0x2E, "ready")
    c.label("linear")
    c.call(LINEAR)
    c.label("ready")
    c.emit("c7b806 6c28 4b8b 71b116 3f6b06")
    c.label("skip")
    c.emit("6601 3f6b06")

    # Frequency and modulation share the native sweep cursor.
    for start, original, read, center, grouped, linear in [
        (FREQ, FREQ + 0x80, p.fn_b5a0e, p.fn_98a2b, p.fn_9b300, p.fn_ed1a1),
        (MODE, p.fn_fc84c, p.fn_b5a0e, p.fn_fc84c, p.fn_9b309, p.fn_ed30e),
    ]:
        c.pc = start
        name = str(start)
        c.emit("6e68 ef16")
        c.call(UPDATE)
        c.emit("6101")
        c.jump(0x21, name + "slot")
        c.emit("ef61 6f68")
        c.emit(branch(c.pc, original))
        c.label(name + "slot")
        c.emit("5817 5d1801 ef61")
        c.call(read)
        c.emit("ef12")
        c.call(p.fn_b5830)
        c.emit("6811 4712")
        c.jump(0x21, name + "other")
        c.emit("ef61 6f68")
        c.emit(branch(c.pc, center))
        c.label(name + "other")
        c.emit("7708ffff00")
        c.jump(0x20, name + "empty")
        c.emit("ef61")
        c.call(p.fn_98693)
        c.emit("6101")
        c.jump(0x20, name + "dr")
        c.emit("ef71 ef82")
        c.call(p.fn_9ec65)
        c.emit("6101")
        c.jump(0x21, name + "empty")
        c.emit("ef71 ef82 6f68")
        c.emit(branch(c.pc, grouped))
        c.label(name + "dr")
        c.emit("ef81")
        c.call(linear)
        if start == MODE:
            c.emit(mov(14, BASE + COUNT + 8), "fece11")
        c.emit("3f6803")
        c.label(name + "empty")
        c.emit("6601 3f6803")
    rx[COUNT + 8 : COUNT + 12] = bytes([5, 0, 1, 5])[::-1]
    # The LCD task passes the address of the language-specific Quick label in R14.
    c.pc = FREQ + 0xC00
    rx[p.scope_quick : p.scope_quick + 5] = branch(p.scope_quick, c.pc) + b"\x03"
    c.emit("6e16 efe6", mov(1, p.data_1c604), "4716")
    c.jump(0x20, "scope_label")
    c.emit(mov(1, p.data_1c608), "4716")
    c.jump(0x21, "original_label")
    c.label("scope_label")
    c.emit("7eaf")
    c.call(p.fn_af503)
    c.call(p.fn_98693)
    c.emit("7ebf 6101")
    c.jump(0x20, "memory_label")
    c.emit("6121")
    c.jump(0x21, "original_label")
    c.label("memory_label")
    c.emit(mov(1, p.data_1c604), "4716", mov(14, BASE + FREQ + 0xE00))
    c.jump(0x20, "label_done")
    c.emit("62de")
    c.jump(0x2E, "label_done")
    c.label("original_label")
    c.emit("ec6e")
    c.label("label_done")
    c.emit("6f16 fb36ff")
    c.emit(branch(c.pc, p.scope_quick + 5))
    # Hide the VFO/CALL mode editor when the active scope follows memories.
    c.pc = FREQ + 0xC80
    rx[p.scope_hide_mode : p.scope_hide_mode + 4] = branch(p.scope_hide_mode, c.pc, 5)
    c.emit("ef61")
    c.call(p.fn_98693)
    c.emit("6101")
    c.jump(0x20, "hide_mode")
    c.emit("6121")
    c.jump(0x20, "hide_mode")
    c.emit("ef61")
    c.emit(branch(c.pc, p.fn_b593c))
    c.label("hide_mode")
    c.emit("6601 02")
    # Validation and hardware dispatch must agree on the frequency.
    rx[p.scope_freq : p.scope_freq + 5] = branch(p.scope_freq, FREQ) + b"\x03"
    # Original entry trampoline for the non-memory paths.
    rx[FREQ + 0x80 : FREQ + 0x89] = bytes.fromhex("6e68 7100f0") + branch(FREQ + 0x85, p.scope_freq + 5)
    c.pc = COUNT + 0x10
    rx[p.scope_disp1 : p.scope_disp1 + 4] = branch(p.scope_disp1, c.pc, 5)
    c.emit("6e67 ef16")
    c.call(FREQ)
    c.emit("ef17 ef61")
    c.call(p.fn_98693)
    c.emit("6101")
    c.jump(0x20, "read_mode")
    c.emit("6121")
    c.jump(0x21, "keep_mode")
    c.label("read_mode")
    c.emit("ef61")
    c.call(MODE)
    c.emit("ef1b")
    c.label("keep_mode")
    c.emit("ef71 3f6702")
    c.finish()
    rx[p.scope_disp2 : p.scope_disp2 + 7] = branch(p.scope_disp2, c.pc) + bytes(3)
    c.call(MODE)
    c.emit("661e ef1b")
    c.emit(branch(c.pc, p.scope_disp2 + 7))
    # Clear per-band cache keys during startup via generic hook chain.
    c.pc = COUNT + 0x80
    startup_pc = c.pc
    if startup_next is not None:
        rx[p.ss_startup : p.ss_startup + 6] = branch(p.ss_startup, startup_pc) + b"\x03\x03"
        c.emit(mov(14, STATE), "e7e601", mov(14, STATE + STRIDE), "e7e601")
        c.emit(branch(c.pc, startup_next))
    else:
        c.hook(p.ss_startup)
        c.emit(mov(14, STATE), "e7e601", mov(14, STATE + STRIDE), "e7e601")
        c.emit(p.ss_startup_op + pack("<I", p.ss_startup_ram))
        c.emit(branch(c.pc, p.ss_startup + 6))
    return startup_pc


def _apply_scope(
    image,
    assets: dict,
    *,
    profile: fw_resolve.FirmwareProfile,
    startup_next: int | None = None,
):
    # Scope Mode (VFO/CALL) in the relocated settings descriptor.
    text = FREQ + 0xD00
    labels = assets["labels"]
    for offset, key in [(44, "en_hex"), (56, "jp_hex")]:
        label = bytes.fromhex(labels[key])
        image[text : text + len(label)] = label
        pack_into(">I", image, ss.TABLE + 14 * 68 + offset, BASE + text)
        text += len(label)
    quick = bytes.fromhex(labels["quick_hex"])
    image[FREQ + 0xE00 : FREQ + 0xE00 + len(quick)] = quick
    rx = bytearray(dat.word_swap(image))
    startup_pc = install(rx, assets["rx_snippets"], profile=profile, startup_next=startup_next)
    return dat.word_swap(rx), startup_pc


def install_bundle(ctx, *, assets_dir: Path = ASSETS_DIR):
    """Install Memory Scope via App Hub (auto-relocates settings table if needed)."""
    from tools.apps import app_hub as hub

    hub.ensure_settings_table_relocated(ctx)
    ctx.reserve_comp1(FREQ, FREQ + 0x1000, "mem_scope")
    ctx.reserve_ram(STATE, STATE + 2 * STRIDE, "mem_scope")

    assets = _load_assets(assets_dir)
    ctx.comp1[:], startup_pc = _apply_scope(
        ctx.comp1,
        assets,
        profile=ctx.profile,
        startup_next=ctx.startup_next,
    )
    ctx.startup_next = startup_pc
    app_id = ctx.alloc_app_id()
    ctx.register_app(
        hub.AppDescriptor(
            app_id=app_id,
            flags=0,
            app_ver=0x00010000,
            slug="mem_scope",
            code_start=BASE + FREQ,
            code_size=0x1000,
            ram_state_addr=STATE,
            ram_state_size=2 * STRIDE,
        )
    )
    print(f"Memory Scope (App Hub): comp1=4096 B @ {BASE + FREQ:#010x}, RAM={2 * STRIDE} B @ {STATE:#x}")


def patch(rom, *, assets_dir: Path = ASSETS_DIR):
    p = fw_resolve.resolve_profile(rom)
    image = bytearray(ss.patch(rom))
    if image[FREQ : FREQ + 0x1000].strip(b"\xff"):
        raise ValueError("Occupied scope code area")
    pack_into(">I", image, p.heap_start_ptr, STATE + 2 * STRIDE)
    patched, _ = _apply_scope(image, _load_assets(assets_dir), profile=p, startup_next=0x197000)
    return patched


if __name__ == "__main__":
    ss.build_dat(OUT / "memory-scope.dat", patch)
