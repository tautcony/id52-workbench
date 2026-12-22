"""End-to-end emulator verification of Main MENU Page 2 + native RX71M 2048 game."""

from __future__ import annotations

import argparse
from pathlib import Path

from emu.runtime.session import EmuSession
from tools._id52.dat import unpack
from tools.analysis.paths import DEFAULT_EEPROM, PROBES
from tools.apps import app_hub as hub
from tools.apps import fw_resolve
from tools.apps import game_2048 as g


def dump_board(mem) -> tuple[list[int], int]:
    cells = [mem.read_u8(g.BOARD + i) for i in range(16)]
    score = mem.read_u32(g.SCORE)
    return cells, score


def fmt_board(cells: list[int]) -> str:
    rows = []
    for r in range(4):
        vals = [str(1 << cells[r * 4 + c]) if cells[r * 4 + c] else "." for c in range(4)]
        rows.append(" ".join(f"{v:>4}" for v in vals))
    return "\n  ".join(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fw", choices=("122", "123", "125", "126", "127"), default="127")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    base = Path(f"52E{args.fw}.dat")
    out = args.out or PROBES / args.fw / "game2048"
    out.mkdir(parents=True, exist_ok=True)
    dat_path = out / "game2048.dat"
    stats = hub.build_bundle_dat(
        dat_path,
        hub.resolve_modules(["screensaver", "mem_scope", "game_2048"]),
        base_dat=base,
    )
    apps = hub.inspect_dat(dat_path)
    print(f"  [inspect_dat] Verified {len(apps)} apps (CRC32 OK):")
    for a in apps:
        print(
            f"    id={a.app_id} slug={a.slug:<12} ver=0x{a.app_ver:08x} "
            f"code={a.code_start:#010x} ({a.code_size} B) "
            f"nor={a.nor_res_addr:#010x} ({a.nor_res_size} B) "
            f"ram={a.ram_state_addr:#x} ({a.ram_state_size} B)"
        )
    assert stats["code_free"] >= 315 * 1024, f"Expected >=315 KiB comp1 code free, got {stats['code_free']}"
    g_desc = next(a for a in apps if a.slug == "game_2048")
    assert g_desc.nor_res_addr >= hub.NOR_BASE + hub.NOR_POOL_START
    ss_desc = next(a for a in apps if a.slug == "screensaver")
    assert ss_desc.nor_res_addr == hub.NOR_BASE + hub.NOR_POOL_START

    components, _ = unpack(dat_path.read_bytes())
    rom, _, dsp, flash = [data for _, data in components]
    profile = fw_resolve.resolve_profile(unpack(base.read_bytes())[0][0][1])
    session = EmuSession(rom, flash, dsp_rom=dsp, eeprom=DEFAULT_EEPROM.read_bytes(), diagnostics=False)
    session._advance_ticks(6500)
    mem = session.mem

    def press(key: str, wait: int = 450) -> None:
        session.handle_action({"type": "key", "key": key, "ticks": 100})
        session._advance_ticks(wait)

    def snap(name: str) -> None:
        p = out / f"{name}.png"
        p.write_bytes(session.render_png())
        print(
            f"[{name}] ticks={session.ticks} screen={mem.read_u16(profile.ram_screen)} "
            f"cursor={mem.read_u16(profile.ram_menu_idx)} page={mem.read_u8(0xFF800A)} "
            f"slot={mem.read_u8(0xFF800C)} active={mem.read_u8(g.ACTIVE)} "
            f"seq={mem.read_u8(g.SEQ)} score={mem.read_u32(g.SCORE)}",
            flush=True,
        )

    assert mem.read_u8(g.ACTIVE) == 0, "2048 should be inactive at boot"

    # 1. Open Main MENU (Page 1)
    press("MENU")
    snap("01_menu_p1")
    assert mem.read_u16(profile.ram_screen) == 1, f"Expected Main MENU (1), got {mem.read_u16(profile.ram_screen)}"
    assert mem.read_u8(0xFF800A) == 0, "Expected Page 1 (0)"

    # 2. Navigate to Main MENU Page 2 (cursor 9 = slot 0 on Page 2)
    # In ID-52E 3x3 Main MENU, RIGHT advances sequentially across slots & wraps to Page 2.
    for _ in range(12):
        if mem.read_u8(0xFF800A) == 1:
            break
        press("RIGHT")
    snap("02_menu_p2")
    assert mem.read_u8(0xFF800A) == 1, f"Failed to reach Page 2, cursor={mem.read_u16(profile.ram_menu_idx)}"
    page2_icons = bytes(mem.read_u8(0xFF800D + i) for i in range(9))
    print(f"  Page 2 icon IDs: {list(page2_icons)}", flush=True)
    assert page2_icons[0] == 4 and page2_icons[1] == 11, f"Unexpected Page 2 icons: {list(page2_icons)}"

    # 3. Move to slot 1 (cursor 10 = 2048)
    for _ in range(15):
        if mem.read_u16(profile.ram_menu_idx) == 10:
            break
        press("RIGHT")
    assert mem.read_u16(profile.ram_menu_idx) == 10, "Could not select menu slot 10"
    snap("03_menu_p2_2048_sel")
    assert mem.read_u8(0xFF800C) == 1, "Expected slot 1 selected on Page 2"

    # 4. Launch 2048 with ENT
    press("ENT", wait=600)
    snap("04_game_start")
    assert mem.read_u8(g.ACTIVE) == 1, "2048 did not activate on ENT"
    cells, score = dump_board(mem)
    nz = sum(1 for c in cells if c > 0)
    print(f"  Start board (nz={nz}, score={score}):\n  {fmt_board(cells)}", flush=True)
    assert nz == 2 and score == 0, f"Expected 2 initial tiles & score 0, got nz={nz}, score={score}"

    # 5. Play moves via D-pad (LEFT, DOWN, RIGHT, UP, ...)
    moves = ["LEFT", "DOWN", "RIGHT", "UP", "LEFT", "DOWN", "LEFT", "DOWN", "RIGHT", "DOWN", "LEFT", "DOWN"]
    prev_seq = mem.read_u8(g.SEQ)
    moved_count = 0
    for mv in moves:
        press(mv, wait=350)
        cur_seq = mem.read_u8(g.SEQ)
        if cur_seq != prev_seq:
            moved_count += 1
            prev_seq = cur_seq
    snap("05_game_playing")
    cells_after, score_after = dump_board(mem)
    print(
        f"  After {len(moves)} keys ({moved_count} effective moves), score={score_after}:\n  {fmt_board(cells_after)}",
        flush=True,
    )
    assert moved_count >= 4, f"Expected at least 4 effective moves, got {moved_count}"
    assert cells_after != cells, "Board did not change after moves"

    # 6. Verify BEST score tracking & Restart with MENU (ENT is ignored in-game)
    best_after = mem.read_u32(g.BEST)
    print(f"  BEST after playing: {best_after} (score={score_after})", flush=True)
    assert best_after == score_after, f"Expected BEST == {score_after}, got {best_after}"

    seq_before_ent = mem.read_u8(g.SEQ)
    press("ENT", wait=400)
    assert mem.read_u8(g.ACTIVE) == 1 and mem.read_u8(g.SEQ) == seq_before_ent, "ENT should be a no-op while playing"

    press("MENU", wait=500)
    snap("06_game_restart")
    cells_rst, score_rst = dump_board(mem)
    best_rst = mem.read_u32(g.BEST)
    nz_rst = sum(1 for c in cells_rst if c > 0)
    print(f"  Restart board (nz={nz_rst}, score={score_rst}, best={best_rst}):\n  {fmt_board(cells_rst)}", flush=True)
    assert mem.read_u8(g.ACTIVE) == 1 and nz_rst == 2 and score_rst == 0
    assert best_rst == best_after, f"BEST should persist across restart: expected {best_after}, got {best_rst}"

    # 7. Exit cleanly with VFO (V_MHZ) back to Main MENU Page 2
    press("V_MHZ", wait=600)
    snap("07_game_exit")
    assert mem.read_u8(g.ACTIVE) == 0, "2048 did not exit on V_MHZ"
    assert mem.read_u16(profile.ram_screen) == 1 and mem.read_u16(profile.ram_menu_idx) == 10, "Did not return cleanly to Main MENU Page 2"

    # 8. Select Background Color > Black from a fresh boot.
    session = EmuSession(rom, flash, dsp_rom=dsp, eeprom=DEFAULT_EEPROM.read_bytes(), diagnostics=False)
    session._advance_ticks(6500)
    mem = session.mem
    for key in ["MENU", "DOWN", "DOWN", "RIGHT", "RIGHT", "ENT"] + ["DOWN"] * 10 + ["ENT"] + ["DOWN"] * 6:
        press(key)
    for key in ["ENT", "DOWN", "ENT", "DOWN", "ENT", "UP", "ENT"]:
        press(key)
    assert mem.read_u8(profile.theme_ram) == 1, f"Background Color did not switch to Black (theme={mem.read_u8(profile.theme_ram)})"
    press("MENU")  # exit Display menu to VFO
    press("MENU", wait=500)  # reopen Main MENU in Dark Theme
    for _ in range(12):
        if mem.read_u16(profile.ram_menu_idx) == 10:
            break
        press("RIGHT")
    snap("08_dark_menu_p2_2048_sel")
    assert mem.read_u8(profile.theme_ram) == 1 and mem.read_u16(profile.ram_menu_idx) == 10

    press("ENT", wait=600)
    for mv in ["LEFT", "DOWN", "RIGHT", "UP", "LEFT", "DOWN", "LEFT", "DOWN"]:
        press(mv, wait=350)
    snap("09_dark_game_playing")
    assert mem.read_u8(g.ACTIVE) == 1

    print("ALL 2048 EMULATOR CHECKS PASSED (LIGHT + DARK)!", flush=True)


if __name__ == "__main__":
    main()
