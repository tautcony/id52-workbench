"""End-to-end emulator verification of the unified 5-in-1 App Hub bundle & optional builds.

Verifies:
  1. Full 5-in-1 bundle (`zh_cn + screensaver + mem_scope + game_2048 + app_info`):
     - Screen Saver reading logos zero-copy from component4 NOR
     - Main MENU Page 2 launching & playing 2048
     - Native menu navigation: SET -> Others -> Information -> App Hub (English + Chinese)
  2. Partial bundle without Screen Saver (`zh_cn + app_info`):
     - Native menu App Hub still works independently, accurately displaying Installed vs Skipped
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from struct import unpack_from

sys.path.append(".venv/lib/python3.12/site-packages")

from emu.runtime.session import EmuSession
from tools._id52.dat import unpack
from tools.analysis.paths import DEFAULT_EEPROM, PROBES
from tools.apps import app_hub as hub
from tools.apps import app_info
from tools.apps import game_2048 as g
from tools.apps import screensaver as ss
from tools.apps.fw_resolve import resolve_profile


def _enter_app_hub(session: EmuSession, profile, snap, prefix: str) -> None:
    """Navigate from VFO/MENU via native menus: MENU -> SET -> Others -> Information -> App Hub."""
    mem = session.mem

    def press(key: str, wait: int = 350) -> None:
        session.handle_action({"type": "key", "key": key, "ticks": 100})
        session._advance_ticks(wait)

    # Ensure we are at Main MENU (sid=1)
    if mem.read_u16(profile.ram_screen) != 1:
        press("MENU", wait=450)
    assert mem.read_u16(profile.ram_screen) == 1, f"Expected Main MENU (1), got {mem.read_u16(profile.ram_screen)}"

    # Select SET (index 8 in Main MENU 3x3 grid: bottom-right)
    # Navigate cursor to 8 from current cursor
    for _ in range(15):
        if mem.read_u16(profile.ram_menu_idx) == 8:
            break
        press("RIGHT", wait=250)
    assert mem.read_u16(profile.ram_menu_idx) == 8, f"Expected SET cursor 8, got {mem.read_u16(profile.ram_menu_idx)}"
    press("ENT", wait=450)
    assert mem.read_u16(profile.ram_screen) == 78, f"Expected SET (78), got {mem.read_u16(profile.ram_screen)}"

    # In SET (menu[45]), scroll DOWN to Others (index 15, last item)
    for _ in range(20):
        cur = mem.read_u16(profile.ram_menu_idx)
        press("DOWN", wait=200)
        if mem.read_u16(profile.ram_menu_idx) == cur:
            break
    press("ENT", wait=450)
    assert mem.read_u16(profile.ram_screen) == 195, f"Expected OTHERS (195), got {mem.read_u16(profile.ram_screen)}"

    # In OTHERS (menu[121]), item 0 is Information (196)
    while mem.read_u16(profile.ram_menu_idx) > 0:
        press("UP", wait=200)
    press("ENT", wait=450)
    assert mem.read_u16(profile.ram_screen) == 196, f"Expected INFORMATION (196), got {mem.read_u16(profile.ram_screen)}"
    snap(f"{prefix}_information")

    # In INFORMATION (menu[122]), items are [0:Voltage, 1:Version, 2:App Hub]
    for _ in range(5):
        if mem.read_u16(profile.ram_menu_idx) == 2:
            break
        press("DOWN", wait=250)
    assert mem.read_u16(profile.ram_menu_idx) == 2, f"Expected App Hub cursor 2, got {mem.read_u16(profile.ram_menu_idx)}"
    press("ENT", wait=450)
    assert mem.read_u16(profile.ram_screen) == app_info.SCR_APP_INFO_SID, (
        f"Expected App Hub sid={app_info.SCR_APP_INFO_SID}, got {mem.read_u16(profile.ram_screen)}"
    )
    def select(index):
        for _ in range(12):
            current = mem.read_u16(profile.ram_menu_idx)
            if current == index:
                return
            press("UP" if current > index else "DOWN", wait=220)
        raise AssertionError(f"Could not select row {index}")

    select(0)
    snap(f"{prefix}_apphub_top")
    press("ENT")
    assert mem.read_u16(profile.ram_screen) == profile.scr_count + 1
    select(0)
    snap(f"{prefix}_pools_used")
    select(11)
    snap(f"{prefix}_pools_free")
    press("LEFT")
    assert mem.read_u16(profile.ram_screen) == profile.scr_count
    select(6)
    press("ENT")
    assert mem.read_u16(profile.ram_screen) > profile.scr_count + 1
    snap(f"{prefix}_appinfo_detail")
    press("LEFT")
    assert mem.read_u16(profile.ram_screen) == profile.scr_count
    select(7)
    snap(f"{prefix}_apphub_bottom")
    press("ENT")
    press("LEFT")
    press("LEFT")
    assert mem.read_u16(profile.ram_screen) == 196, f"Expected LEFT to INFORMATION (196), got {mem.read_u16(profile.ram_screen)}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fw", choices=("122", "123", "125", "126", "127"), default="127")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    fw = args.fw
    chinese = fw == "127"
    out = args.out or PROBES / fw / "bundle"
    out.mkdir(parents=True, exist_ok=True)

    # =========================================================================
    # Only 1.27 supports zh_cn.
    # =========================================================================
    dat_path = out / "id52-bundle.dat"
    names = (["zh_cn"] if chinese else []) + ["screensaver", "mem_scope", "game_2048", "app_info"]
    base = Path(f"52E{fw}.dat")
    profile = resolve_profile(unpack(base.read_bytes())[0][0][1])
    stats = hub.build_bundle_dat(dat_path, hub.resolve_modules(names), base_dat=base)
    apps = hub.inspect_dat(dat_path)
    assert [a.slug for a in apps] == names
    assert stats["bank1_version"].startswith("3.31.") and stats["bank1_version"] != "3.31"
    print(f"[bundle] inspect_dat OK: {[a.slug for a in apps]} (Bank1={stats['bank1_version']})", flush=True)

    components, _ = unpack(dat_path.read_bytes())
    rom, _, dsp, flash = [data for _, data in components]

    # Static cross-module integration checks
    if chinese:
        (dl_opt_ptr,) = unpack_from(">I", rom, ss.TABLE + 209 * 68 + 64)
        assert dl_opt_ptr == ss.BASE + hub.DATA_POOL_START
    ss_desc = next(a for a in apps if a.slug == "screensaver")
    for i in range(8):
        w, h, ptr = unpack_from(">HHI", rom, ss.LOGOS_NOR_TABLE + i * 8)
        assert 0 < w < 320 and 0 < h < 280
        assert ss_desc.nor_res_addr + hub.NOR_RES_HDR_SIZE <= ptr < ss_desc.nor_res_addr + ss_desc.nor_res_size

    session = EmuSession(rom, flash, dsp_rom=dsp, eeprom=DEFAULT_EEPROM.read_bytes(), diagnostics=False)
    session._advance_ticks(6500)
    mem = session.mem

    def press(key: str, wait: int = 350) -> None:
        session.handle_action({"type": "key", "key": key, "ticks": 100})
        session._advance_ticks(wait)

    def snap(name: str) -> None:
        p = out / f"{name}.png"
        p.write_bytes(session.render_png())
        print(
            f"[{name}] ticks={session.ticks} screen={mem.read_u16(profile.ram_screen)} "
            f"cursor={mem.read_u16(profile.ram_menu_idx)} lang={mem.read_u8(profile.settings_base + 0x1AAF)}",
            flush=True,
        )

    # 1. Trigger Screen Saver (1min) and verify zero-copy NOR logo rendering
    mem.write_u8(profile.settings_base + 6984, 1)
    mem.write_u16(ss.IDLE, 299)
    session._advance_ticks(1200)
    snap("01_screensaver_nor_active")
    assert mem.read_u8(ss.ACTIVE) == 1

    press("MENU", wait=450)
    assert mem.read_u8(ss.ACTIVE) == 0

    # 2. Launch 2048 from Main MENU Page 2, play, exit
    if mem.read_u16(profile.ram_screen) != 1:
        press("MENU", wait=450)
    press("LEFT", wait=450)
    assert mem.read_u8(0xFF800A) == 1 and mem.read_u16(profile.ram_menu_idx) == 10
    press("ENT", wait=500)
    assert mem.read_u8(g.ACTIVE) == 1
    for mv in ["LEFT", "DOWN", "RIGHT", "UP"]:
        press(mv, wait=280)
    snap("02_bundle_2048_playing")
    press("V_MHZ", wait=450)
    assert mem.read_u8(g.ACTIVE) == 0 and mem.read_u16(profile.ram_screen) == 1

    # 3. Native menu App Hub (English)
    _enter_app_hub(session, profile, snap, "03_en_full")

    if not chinese:
        print(f"{fw} four-module bundle checks passed")
        return

    # 4. Switch Display Language to Simplified Chinese (0x3D683 = 1) & re-enter App Hub
    press("MENU", wait=450)  # back to VFO
    mem.write_u8(0x3D684, 1)  # Enable double-byte text decoding.
    mem.write_u8(0x3D683, 1)
    session._advance_ticks(400)
    _enter_app_hub(session, profile, snap, "04_zh_full")

    # =========================================================================
    # Part 2: Partial build (zh_cn + app_info only)
    # =========================================================================
    partial_path = out / "id52-zh-info.dat"
    p_stats = hub.build_bundle_dat(partial_path, hub.resolve_modules(["zh_cn", "app_info"]))
    p_apps = hub.inspect_dat(partial_path)
    assert [a.slug for a in p_apps] == ["zh_cn", "app_info"]
    print(f"[partial] inspect_dat OK: {[a.slug for a in p_apps]} (Bank1={p_stats['bank1_version']})", flush=True)

    p_comp, _ = unpack(partial_path.read_bytes())
    p_rom, _, p_dsp, p_flash = [data for _, data in p_comp]
    p_sess = EmuSession(p_rom, p_flash, dsp_rom=p_dsp, eeprom=DEFAULT_EEPROM.read_bytes(), diagnostics=False)
    p_sess._advance_ticks(6500)
    p_mem = p_sess.mem

    def p_snap(name: str) -> None:
        p = out / f"{name}.png"
        p.write_bytes(p_sess.render_png())
        print(f"[{name}] screen={p_mem.read_u16(profile.ram_screen)} cursor={p_mem.read_u16(profile.ram_menu_idx)}", flush=True)

    # Set Chinese language and open App Hub to confirm "2/5 已安装" & "未安装" rows
    p_mem.write_u8(0x3D684, 1)
    p_mem.write_u8(0x3D683, 1)
    p_sess._advance_ticks(400)
    _enter_app_hub(p_sess, profile, p_snap, "05_zh_partial")

    print("ALL 5-IN-1 & PARTIAL BUNDLE EMULATOR CHECKS PASSED!", flush=True)


if __name__ == "__main__":
    main()
