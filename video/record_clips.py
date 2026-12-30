"""Record real emulator LCD frame sequences for the ID-52 intro video.

Run from repo root with PyPy:
    uv run --locked --isolated --python pypy3.11 python video/record_clips.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageDraw
from emu.runtime.session import EmuSession
from tests.support.firmware_cache import restore_id50_j105
from tools._id52 import dat as datmod
from tools._id52 import text as firmware_text
from tools._id52.dat import unpack
from tools.analysis.paths import DEFAULT_EEPROM
from tools.apps import app_hub, fw_resolve, nes, sd_files, sd_loader, storage_dump
from tools.apps.game_2048 import SEQ as G2048_SEQ, SCORE as G2048_SCORE
from tools.apps.nes.cpu import FAULT as NES_FAULT
from tools.apps.nes.demo import demo_rom
from tools.apps.nes.video import PRESENTED as NES_PRESENTED
from tools.apps.sd_loader.demo_app import build_hello_app
from tools.apps.sd_loader.sd_app_tui import write_fat16_apps_image
from tools.apps.zh_cn.patcher import DEFAULT_FONT as ZH_DEFAULT_FONT

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_ROOT = REPO_ROOT / "build" / "video" / "clips"


def save_step(out_dir: Path, steps: list[dict], idx: int, session: EmuSession, key: str, label: str, hold_sec: float):
    fn = f"{idx:03d}.png"
    (out_dir / fn).write_bytes(session.render_png())
    steps.append({"file": fn, "key": key, "label": label, "hold": hold_sec, "ticks": session.ticks})
    print(f"  [{out_dir.name}] {fn} key={key or '-':<6} hold={hold_sec:.2f}s {label}", flush=True)


def press(session: EmuSession, key: str, wait: int = 380):
    session.handle_action({"type": "key", "key": key, "ticks": 100})
    session._advance_ticks(wait)


def record_act1_and_apphub():
    bundle_dat = REPO_ROOT / "build" / "probes" / "127" / "bundle-regression" / "id52-bundle.dat"
    if not bundle_dat.exists():
        raise FileNotFoundError(f"Missing {bundle_dat}")

    components, _ = unpack(bundle_dat.read_bytes())
    rom, _, dsp, flash = [data for _, data in components]
    stock_rom = unpack((REPO_ROOT / "52E127.dat").read_bytes())[0][0][1]
    profile = fw_resolve.resolve_profile(stock_rom)

    session = EmuSession(rom, flash, dsp_rom=dsp, eeprom=DEFAULT_EEPROM.read_bytes(), diagnostics=False)
    session._advance_ticks(6500)
    mem = session.mem

    # Switch System & Display Language to Simplified Chinese for the showcase
    mem.write_u8(0x3D684, 1)
    mem.write_u8(0x3D683, 1)
    session._advance_ticks(400)
    out = OUT_ROOT / "act1_nav_2048"
    out.mkdir(parents=True, exist_ok=True)
    steps: list[dict] = []
    idx = 0

    # 1. Home screen
    save_step(out, steps, idx, session, "", "主屏待机", 1.1); idx += 1

    # 2. MENU -> Page 1
    press(session, "MENU", 450)
    save_step(out, steps, idx, session, "MENU", "打开主菜单", 0.9); idx += 1

    # 3. Navigate smoothly across 9-grid to SET (cursor 8)
    for _ in range(12):
        cur = mem.read_u16(profile.ram_menu_idx)
        if cur == 8:
            break
        press(session, "RIGHT", 280)
        save_step(out, steps, idx, session, "→", "移动光标", 0.22); idx += 1

    # 4. Enter SET (Settings)
    press(session, "ENT", 480)
    save_step(out, steps, idx, session, "ENT", "进入设置", 0.75); idx += 1

    # 5. Scroll down a couple of items in Settings so viewer sees Chinese menu navigation
    for _ in range(3):
        press(session, "DOWN", 280)
        save_step(out, steps, idx, session, "↓", "浏览设置项", 0.35); idx += 1

    # 6. Return to Main MENU (Page 1) and advance to Page 2
    press(session, "MENU", 420)
    if mem.read_u16(profile.ram_screen) != 1:
        press(session, "MENU", 420)
    save_step(out, steps, idx, session, "MENU", "返回主菜单", 0.55); idx += 1

    for _ in range(14):
        if mem.read_u8(0xFF800A) == 1:
            break
        press(session, "RIGHT", 250)
    save_step(out, steps, idx, session, "→", "主菜单第 2 页", 0.7); idx += 1

    # Select 2048 (cursor 10 = slot 1 on Page 2)
    for _ in range(5):
        if mem.read_u16(profile.ram_menu_idx) == 10:
            break
        press(session, "RIGHT", 260)
    save_step(out, steps, idx, session, "→", "选中 2048", 0.65); idx += 1

    # 7. Launch 2048 & play real moves!
    press(session, "ENT", 580)
    save_step(out, steps, idx, session, "ENT", "启动 2048", 0.85); idx += 1

    moves = [
        ("LEFT", "←"),
        ("DOWN", "↓"),
        ("RIGHT", "→"),
        ("DOWN", "↓"),
        ("LEFT", "←"),
        ("UP", "↑"),
        ("LEFT", "←"),
        ("DOWN", "↓"),
        ("RIGHT", "→"),
        ("DOWN", "↓"),
        ("LEFT", "←"),
    ]
    prev_seq = mem.read_u8(G2048_SEQ)
    for key, sym in moves:
        press(session, key, 340)
        cur_seq = mem.read_u8(G2048_SEQ)
        if cur_seq != prev_seq:
            score = mem.read_u32(G2048_SCORE)
            save_step(out, steps, idx, session, sym, f"游玩 2048 · 得分 {score}", 0.48)
            idx += 1
            prev_seq = cur_seq

    # Hold last frame briefly
    if steps:
        steps[-1]["hold"] = 1.2

    (out / "timeline.json").write_text(json.dumps(steps, ensure_ascii=False, indent=2), encoding="utf-8")

    # Now record App Hub status screen (SET -> Others -> Information -> App Hub)
    out_hub = OUT_ROOT / "act5_apphub"
    out_hub.mkdir(parents=True, exist_ok=True)
    hub_steps: list[dict] = []
    hidx = 0
    press(session, "V_MHZ", 450)  # Exit 2048
    press(session, "MENU", 450)
    if mem.read_u16(profile.ram_screen) != 1:
        press(session, "MENU", 450)
    for _ in range(15):
        if mem.read_u16(profile.ram_menu_idx) == 8:
            break
        press(session, "RIGHT", 220)
    press(session, "ENT", 450)  # SET
    for _ in range(20):
        cur = mem.read_u16(profile.ram_menu_idx)
        press(session, "DOWN", 180)
        if mem.read_u16(profile.ram_menu_idx) == cur:
            break
    press(session, "ENT", 450)  # Others
    while mem.read_u16(profile.ram_menu_idx) > 0:
        press(session, "UP", 180)
    press(session, "ENT", 450)  # Information
    save_step(out_hub, hub_steps, hidx, session, "ENT", "信息菜单", 0.7); hidx += 1
    for _ in range(5):
        if mem.read_u16(profile.ram_menu_idx) == 2:
            break
        press(session, "DOWN", 220)
    press(session, "ENT", 450)  # App Hub
    save_step(out_hub, hub_steps, hidx, session, "ENT", "App Hub 概览", 1.1); hidx += 1
    for _ in range(4):
        press(session, "DOWN", 240)
        save_step(out_hub, hub_steps, hidx, session, "↓", "查看已安装模块", 0.65); hidx += 1
    (out_hub / "timeline.json").write_text(json.dumps(hub_steps, ensure_ascii=False, indent=2), encoding="utf-8")


def record_plus():
    plus_dir = REPO_ROOT / "build" / "radio_plus"
    if not plus_dir.exists():
        print("Skipping ID-52 PLUS (build/radio_plus not found)")
        return
    out = OUT_ROOT / "act3_plus"
    out.mkdir(parents=True, exist_ok=True)
    steps: list[dict] = []
    from emu.runtime.storage import load_runtime_dir
    rt = load_runtime_dir(plus_dir)
    session = EmuSession(
        rt["rom"],
        rt["parallel"],
        dsp_rom=rt.get("spi"),
        eeprom=rt.get("eeprom"),
        diagnostics=False,
    )
    session._advance_ticks(7000)
    idx = 0
    save_step(out, steps, idx, session, "", "ID-52 PLUS 主屏", 1.0); idx += 1
    press(session, "MENU", 500)
    save_step(out, steps, idx, session, "MENU", "主菜单", 0.9); idx += 1
    press(session, "RIGHT", 320)
    save_step(out, steps, idx, session, "→", "切换图标", 0.65); idx += 1
    press(session, "RIGHT", 320)
    save_step(out, steps, idx, session, "→", "切换图标", 0.65); idx += 1
    (out / "timeline.json").write_text(json.dumps(steps, ensure_ascii=False, indent=2), encoding="utf-8")


def record_id50():
    session = restore_id50_j105(6500)
    if session is None:
        print("Skipping ID-50 (50J105.dat not found)")
        return
    out = OUT_ROOT / "act3_id50"
    out.mkdir(parents=True, exist_ok=True)
    steps: list[dict] = []
    idx = 0
    save_step(out, steps, idx, session, "", "ID-50 单色主屏", 1.0); idx += 1
    press(session, "MENU", 500)
    save_step(out, steps, idx, session, "MENU", "ID-50 主菜单", 0.9); idx += 1
    press(session, "RIGHT", 320)
    save_step(out, steps, idx, session, "→", "切换菜单", 0.65); idx += 1
    press(session, "RIGHT", 320)
    save_step(out, steps, idx, session, "→", "切换菜单", 0.65); idx += 1
    (out / "timeline.json").write_text(json.dumps(steps, ensure_ascii=False, indent=2), encoding="utf-8")


def _ensure_sd_loader_bundle() -> Path:
    """Return a 1.27 DAT with sd_loader (reusing existing probe build or building fresh)."""
    candidates = [
        REPO_ROOT / "build" / "probes" / "127" / "nes" / "test.dat",
        REPO_ROOT / "build" / "video" / "sd_loader_bundle.dat",
    ]
    for path in candidates:
        if path.exists():
            try:
                if any(a.slug == "sd_loader" for a in app_hub.inspect_dat(path)):
                    return path
            except Exception:
                pass
    out = REPO_ROOT / "build" / "video" / "sd_loader_bundle.dat"
    out.parent.mkdir(parents=True, exist_ok=True)
    app_hub.build_bundle(
        base_dat=REPO_ROOT / "52E127.dat",
        out_dat=out,
        selected=["sd_loader"],
        plain=True,
    )
    return out


def _boot_to_sd_apps(bundle: Path, sd_img_bytes: bytes) -> tuple[EmuSession, int]:
    """Boot 1.27 sd_loader bundle and navigate to SD Apps browser."""
    parts, _ = unpack(bundle.read_bytes())
    loader = next(a for a in app_hub.inspect_dat(bundle) if a.slug == "sd_loader")
    state = loader.ram_state_addr
    session = EmuSession(
        parts[0][1],
        parts[3][1],
        dsp_rom=parts[2][1],
        eeprom=DEFAULT_EEPROM.read_bytes(),
        sd_image=bytearray(sd_img_bytes),
        diagnostics=False,
    )
    session._advance_ticks(6500)
    press(session, "MENU", 300)
    press(session, "LEFT", 300)
    press(session, "ENT", 450)
    assert session.mem.read_u8(state) == sd_loader.ST_BROWSE, f"Expected ST_BROWSE, got {session.mem.read_u8(state)}"
    return session, state


def _is_nes_playfield_black(session: EmuSession) -> bool:
    """Return True if the 256x240 NES viewport (center of 320x280) is mostly black."""
    raw = session.frame_raw()
    bpp = len(raw) // (320 * 280)
    lit = 0
    total = 0
    for y in range(40, 220, 12):
        row_off = y * 320 * bpp
        for x in range(40, 280, 16):
            p = row_off + x * bpp
            if bpp == 2:
                if raw[p] != 0 or raw[p + 1] != 0:
                    lit += 1
            else:
                if raw[p] > 16 or raw[p + 1] > 16 or raw[p + 2] > 16:
                    lit += 1
            total += 1
    return lit * 20 < total  # <5% lit pixels => transition black frame


def record_nes_clip(bundle: Path | None = None):
    """Record smooth high-FPS NES.APP clip for Act 5d PiP."""
    if bundle is None:
        bundle = _ensure_sd_loader_bundle()
    tmp_dir = REPO_ROOT / "build" / "video" / "sd_imgs"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    nes_blob, nes_meta = nes.build_nes_app()
    mario_path = REPO_ROOT / "MARIO.nes"
    use_mario = mario_path.exists()
    rom_bytes = mario_path.read_bytes() if use_mario else demo_rom()
    img_nes = write_fat16_apps_image([("NES.APP", nes_blob), ("GAME.NES", rom_bytes)], tmp_dir / "sd_nes.img")
    session, state = _boot_to_sd_apps(bundle, img_nes.read_bytes())

    out_n = OUT_ROOT / "act5_nes"
    out_n.mkdir(parents=True, exist_ok=True)
    for old_png in out_n.glob("*.png"):
        old_png.unlink()

    n_steps: list[dict] = []
    nidx = 0
    bss = nes_meta["bss_va"]
    press(session, "ENT", 900)  # Launch NES.APP
    assert session.mem.read_u8(state) == sd_loader.ST_RUNNING
    assert session.mem.read_u32(bss + NES_FAULT) == 0

    def wait_nes_frame(target: int, max_iters: int = 1200):
        for _ in range(max_iters):
            assert session.mem.read_u32(bss + NES_FAULT) == 0
            if session.mem.read_u32(bss + nes.FRAMES) >= target:
                return
            session._advance_ticks(50)
        raise AssertionError(f"NES did not reach frame {target}")

    def capture_continuous(target_frames: int, key_sym: str, label: str, step_ticks: int = 35, hold_sec: float = 0.11):
        """Advance until target logic frame, saving every newly presented non-black LCD frame."""
        nonlocal nidx
        last_pres = session.mem.read_u32(bss + NES_PRESENTED)
        last_raw = None
        for _ in range(3000):
            assert session.mem.read_u32(bss + NES_FAULT) == 0
            cur_f = session.mem.read_u32(bss + nes.FRAMES)
            cur_pres = session.mem.read_u32(bss + NES_PRESENTED)
            if cur_pres != last_pres:
                last_pres = cur_pres
                if not _is_nes_playfield_black(session):
                    raw = session.frame_raw()
                    if raw != last_raw:
                        last_raw = raw
                        save_step(out_n, n_steps, nidx, session, key_sym, label, hold_sec)
                        nidx += 1
            if cur_f >= target_frames:
                break
            session._advance_ticks(step_ticks)

    if use_mario:
        wait_nes_frame(40)
        save_step(out_n, n_steps, nidx, session, "", "标题画面", 1.8); nidx += 1
        press(session, "MENU", 250)  # Start
        wait_nes_frame(68)
        save_step(out_n, n_steps, nidx, session, "MENU", "WORLD 1-1 开场", 1.1); nidx += 1
        # Wait past black transition into playable WORLD 1-1
        wait_nes_frame(230)
        for _ in range(120):
            if not _is_nes_playfield_black(session):
                break
            session._advance_ticks(40)

        # Segment 1: run right smoothly across WORLD 1-1 (~15s real 60Hz gameplay -> ~350-450 frames @ ~25fps)
        # Choreographed jumps clear Goombas and pipes so playback stays lively without dying!
        session.begin_hold({"key": "RIGHT"})
        capture_continuous(295, "→", "持续跑动 · 横向滚屏", step_ticks=20, hold_sec=0.04)
        # Jump 1: hit ? block / clear first area
        session.begin_hold({"key": "MAIN"})
        capture_continuous(318, "MAIN", "跑跳 (A 键)", step_ticks=20, hold_sec=0.04)
        session.end_hold(key="MAIN")
        capture_continuous(375, "→", "条带增量刷新 · 滚屏", step_ticks=20, hold_sec=0.04)
        # Jump 2: leap over first Goomba
        session.begin_hold({"key": "MAIN"})
        capture_continuous(402, "MAIN", "起跳越障 (A 键)", step_ticks=20, hold_sec=0.04)
        session.end_hold(key="MAIN")
        capture_continuous(465, "→", "6502 + PPU 连续运行", step_ticks=20, hold_sec=0.04)
        # Jump 3: leap over first pipe
        session.begin_hold({"key": "MAIN"})
        capture_continuous(495, "MAIN", "跨越水管 (A 键)", step_ticks=20, hold_sec=0.04)
        session.end_hold(key="MAIN")
        capture_continuous(560, "→", "高速横向滚屏", step_ticks=20, hold_sec=0.04)
        # Jump 4: clear second pipe
        session.begin_hold({"key": "MAIN"})
        capture_continuous(592, "MAIN", "连续起跳 (A 键)", step_ticks=20, hold_sec=0.04)
        session.end_hold(key="MAIN")
        capture_continuous(680, "→", "TPU2 硬件定时器限速", step_ticks=20, hold_sec=0.04)
        # Jump 5: clear third pipe / Goombas
        session.begin_hold({"key": "MAIN"})
        capture_continuous(712, "MAIN", "腾空跳跃 (A 键)", step_ticks=20, hold_sec=0.04)
        session.end_hold(key="MAIN")
        capture_continuous(820, "→", "6502 + PPU 流畅运行", step_ticks=20, hold_sec=0.04)
        # Jump 6: final jump
        session.begin_hold({"key": "MAIN"})
        capture_continuous(852, "MAIN", "冲刺起跳 (A 键)", step_ticks=20, hold_sec=0.04)
        session.end_hold(key="MAIN")
        capture_continuous(960, "→", "整卡入 RAM · 运行期零读卡", step_ticks=20, hold_sec=0.04)
        session.end_hold()
    else:
        save_step(out_n, n_steps, nidx, session, "", "NES Demo 启动", 1.2); nidx += 1
        session.begin_hold({"key": "RIGHT"})
        capture_continuous(160, "→", "飞船连续移动", step_ticks=35, hold_sec=0.11)
        session.end_hold()
    (out_n / "timeline.json").write_text(json.dumps(n_steps, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  [act5_nes] Total captured frames: {len(n_steps)}", flush=True)


def record_sd_apps():
    """Record Act 5 PiP clips for SD_FILES.APP, SD_DUMP.APP, and NES.APP."""
    bundle = _ensure_sd_loader_bundle()
    tmp_dir = REPO_ROOT / "build" / "video" / "sd_imgs"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    def _as_bytes(res) -> bytes:
        return res[0] if isinstance(res, tuple) else res

    hello_blob = _as_bytes(build_hello_app())
    files_blob = _as_bytes(sd_files.build_sd_files_app())
    dump_blob = _as_bytes(storage_dump.build_sd_dump_app())
    nes_blob, _ = nes.build_nes_app()

    # ------------------------------------------------------------------
    # 5b: SD_FILES.APP — browse C:\ -> ID-52 -> Apps -> HEX -> TEXT
    # ------------------------------------------------------------------
    readme_txt = (
        "ID-52E microSD Dynamic Apps (ABI v1.1)\r\n"
        "======================================\r\n"
        "Arena  : 32 KiB SRAM (0x6C000..0x73FFF)\r\n"
        "API    : 40-slot HostApiTable (160 B)\r\n"
        "Apps   :\r\n"
        "  - SD_FILES.APP  v2.1.0  File Manager\r\n"
        "  - SD_DUMP.APP   v1.4.0  Storage Dump\r\n"
        "  - NES.APP       v0.3.0  NES Emulator\r\n"
        "  - HELLO.APP     v1.0.0  ABI Demo\r\n"
        "\r\n"
        "Zero Flash footprint. Plug & run.\r\n"
    ).encode("ascii")

    img_files = write_fat16_apps_image(
        [
            ("SD_FILES.APP", files_blob),
            ("SD_DUMP.APP", dump_blob),
            ("NES.APP", nes_blob),
            ("HELLO.APP", hello_blob),
            ("README.TXT", readme_txt),
        ],
        tmp_dir / "sd_files.img",
    )
    session, state = _boot_to_sd_apps(bundle, img_files.read_bytes())
    out_f = OUT_ROOT / "act5_sd_files"
    out_f.mkdir(parents=True, exist_ok=True)
    f_steps: list[dict] = []
    fidx = 0
    press(session, "ENT", 750)  # Launch SD_FILES.APP (first entry)
    assert session.mem.read_u8(state) == sd_loader.ST_RUNNING
    save_step(out_f, f_steps, fidx, session, "ENT", "根目录 C:\\", 0.95); fidx += 1
    press(session, "ENT", 500)  # Enter ID-52
    press(session, "ENT", 500)  # Enter Apps
    save_step(out_f, f_steps, fidx, session, "ENT", "浏览 ID-52\\Apps", 1.15); fidx += 1
    for _ in range(4):
        press(session, "DOWN", 260)
    save_step(out_f, f_steps, fidx, session, "↓", "选中 README.TXT", 0.85); fidx += 1
    press(session, "ENT", 550)  # Open README.TXT in HEX mode
    save_step(out_f, f_steps, fidx, session, "ENT", "HEX 十六进制预览", 1.25); fidx += 1
    press(session, "MENU", 500)  # Toggle to TEXT mode
    save_step(out_f, f_steps, fidx, session, "MENU", "TEXT 文本预览", 1.35); fidx += 1
    press(session, "V_MHZ", 450)  # Back to directory
    save_step(out_f, f_steps, fidx, session, "VFO", "返回目录列表", 0.9); fidx += 1
    (out_f / "timeline.json").write_text(json.dumps(f_steps, ensure_ascii=False, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------
    # 5c: SD_DUMP.APP — presets (NVM / ALL) + OSIS toggle + live dump progress
    # ------------------------------------------------------------------
    img_dump = write_fat16_apps_image([("SD_DUMP.APP", dump_blob)], tmp_dir / "sd_dump.img")
    session, state = _boot_to_sd_apps(bundle, img_dump.read_bytes())
    out_d = OUT_ROOT / "act5_sd_dump"
    out_d.mkdir(parents=True, exist_ok=True)
    d_steps: list[dict] = []
    didx = 0
    press(session, "ENT", 750)  # Launch SD_DUMP.APP
    assert session.mem.read_u8(state) == sd_loader.ST_RUNNING
    save_step(out_d, d_steps, didx, session, "ENT", "NVM 10 项预设", 1.15); didx += 1
    press(session, "LEFT", 380)  # Switch preset to ALL (13)
    save_step(out_d, d_steps, didx, session, "←", "切换 ALL 13 项 (+RAM)", 1.15); didx += 1
    press(session, "MENU", 380)  # Reveal OSIS ID
    save_step(out_d, d_steps, didx, session, "MENU", "显示 RX71M OSIS ID", 1.0); didx += 1
    press(session, "LEFT", 320)  # NONE
    press(session, "LEFT", 320)  # Back to NVM (10)
    press(session, "ENT", 500)   # Start dumping
    save_step(out_d, d_steps, didx, session, "ENT", "开始转储 · 进度条", 1.1); didx += 1
    session._advance_ticks(1200)
    save_step(out_d, d_steps, didx, session, "", "导出 Flash / EEPROM", 1.2); didx += 1
    session._advance_ticks(1400)
    save_step(out_d, d_steps, didx, session, "", "持续写入 microSD", 1.2); didx += 1
    (out_d / "timeline.json").write_text(json.dumps(d_steps, ensure_ascii=False, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------
    # 5d: NES.APP — smooth high-FPS capture
    # ------------------------------------------------------------------
    record_nes_clip(bundle)


def record_font_comparison():
    """Render real Font 0 (34 px, gray4) bitmap samples directly from 52E127.dat + NotoSansSC-Regular.otf.

    Produces two transparent-background RGBA PNGs under build/video/clips/act3_fonts/:
      - mixed.png   : redraw_hanzi=False (stock Japanese bitmaps for 置/送/史 + Noto patches for 设/发/历)
      - unified.png : redraw_hanzi=True  (all 6 characters rendered with real firmware Noto Sans SC pipeline)
    """
    stock_parts, _ = unpack((REPO_ROOT / "52E127.dat").read_bytes())
    orig_c1, orig_c4 = stock_parts[0][1], stock_parts[3][1]
    fonts = [f for f in datmod.read_fonts(orig_c1, orig_c4) if f["index"] == 0]
    assert len(fonts) == 1
    f0 = fonts[0]

    sample_groups = ["频偏", "语言", "画质"]
    hanzi = sorted({ch for grp in sample_groups for ch in grp})

    unified_c4, unified_info = firmware_text.inject(hanzi, fonts, orig_c4, str(ZH_DEFAULT_FONT), redraw_hanzi=True)
    unified_map = {ch: int(code, 0) for ch, code in unified_info["mapping"].items()}

    def render_bitmap_line(
        *,
        use_stock_when_present: bool,
        ink_rgb: tuple[int, int, int],
        mark_origin: bool = False,
        scale: int = 4,
    ) -> Image.Image:
        lh = f0["line_height"]  # 34 px
        dot_w = 14
        char_gap = 3
        pad_x = 8
        pad_top = 4
        pad_bot = 10 if mark_origin else 4

        # First pass: measure width
        items = []
        total_w = 0
        for gi, grp in enumerate(sample_groups):
            if gi > 0:
                items.append(("dot", dot_w))
                total_w += dot_w
            for ch in grp:
                sjis_code = datmod.encode_sjis(ch)
                if use_stock_when_present and sjis_code is not None:
                    src_c4 = orig_c4
                    code = sjis_code
                    is_patched = False
                else:
                    src_c4 = unified_c4
                    code = unified_map[ch]
                    is_patched = True
                g = datmod.glyph_of(f0, src_c4, code)
                rows = datmod.glyph_raster(f0, src_c4, code)
                assert g is not None and rows is not None, f"Missing glyph for {ch}"
                items.append(("glyph", g, rows, is_patched))
                total_w += g["advance"] + char_gap

        w_px = total_w + pad_x * 2
        h_px = lh + pad_top + pad_bot
        bg_rgb = (19, 22, 27)  # Matches SURFACE (#13161B) in id52_intro.py
        canvas = Image.new("RGBA", (w_px, h_px), (*bg_rgb, 255))
        px = canvas.load()
        assert px is not None
        draw = ImageDraw.Draw(canvas)

        x = pad_x
        for item in items:
            if item[0] == "dot":
                cx = x + item[1] // 2
                cy = pad_top + lh // 2
                draw.ellipse([cx - 2, cy - 2, cx + 2, cy + 2], fill=(138, 145, 156, 255))
                x += item[1]
            else:
                _, g, rows, is_patched = item
                top = g["top"]
                adv = g["advance"]
                bits = 4 if f0["pixel_format"] == "gray4" else 2
                maxv = (1 << bits) - 1
                # Firmware polarity: v=0 is full ink, v=maxv is background
                for ry, row in enumerate(rows):
                    py = pad_top + top + ry
                    if not (0 <= py < h_px):
                        continue
                    for rx, v in enumerate(row):
                        cov = (maxv - v) / float(maxv)
                        if cov > 0.0 and 0 <= x + rx < w_px:
                            col = (217, 145, 91) if (mark_origin and is_patched) else ink_rgb
                            r = int(round(bg_rgb[0] * (1.0 - cov) + col[0] * cov))
                            g_c = int(round(bg_rgb[1] * (1.0 - cov) + col[1] * cov))
                            b = int(round(bg_rgb[2] * (1.0 - cov) + col[2] * cov))
                            px[x + rx, py] = (r, g_c, b, 255)
                if mark_origin:
                    ul_y = pad_top + lh + 3
                    ul_col = (200, 90, 84, 255) if is_patched else (105, 114, 126, 255)
                    draw.rectangle([x + 2, ul_y, x + adv - 3, ul_y + 1], fill=ul_col)
                x += adv + char_gap

        return canvas.resize((w_px * scale, h_px * scale), Image.Resampling.NEAREST)

    out_dir = OUT_ROOT / "act3_fonts"
    out_dir.mkdir(parents=True, exist_ok=True)
    mixed_img = render_bitmap_line(use_stock_when_present=True, ink_rgb=(205, 212, 222), mark_origin=True, scale=4)
    unified_img = render_bitmap_line(use_stock_when_present=False, ink_rgb=(234, 236, 239), mark_origin=False, scale=4)
    mixed_img.save(out_dir / "mixed.png")
    unified_img.save(out_dir / "unified.png")
    print(f"  [act3_fonts] Saved mixed.png ({mixed_img.size}) and unified.png ({unified_img.size}) -> {out_dir}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--only",
        choices=["all", "act1", "fonts", "sd_apps", "nes", "plus", "id50"],
        default="all",
        help="Record only a subset of clips",
    )
    args = parser.parse_args()
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    if args.only in ("all", "act1"):
        print("Recording Act 1 (nav + 2048) & Act 5 (App Hub)...")
        record_act1_and_apphub()
    if args.only in ("all", "fonts"):
        print("Rendering Act 3d real firmware font comparison...")
        record_font_comparison()
    if args.only in ("all", "sd_apps"):
        print("Recording Act 5 (SD_FILES / SD_DUMP / NES)...")
        record_sd_apps()
    elif args.only == "nes":
        print("Recording Act 5d (NES high-FPS)...")
        record_nes_clip()
    if args.only in ("all", "plus"):
        print("Recording Act 3 (ID-52 PLUS)...")
        record_plus()
    if args.only in ("all", "id50"):
        print("Recording Act 3 (ID-50)...")
        record_id50()
    print("Done! Clips saved to", OUT_ROOT)


if __name__ == "__main__":
    main()
