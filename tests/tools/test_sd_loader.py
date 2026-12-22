"""Unit and RxCpu execution tests for the ID-52E microSD Dynamic App Loader (sd_loader)."""

from __future__ import annotations

import tempfile
import unittest
import zlib
from pathlib import Path
from struct import pack, pack_into, unpack_from

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools._id52 import dat
from tools._id52.rxdis import RxDisassembler
from tools.analysis.paths import FIXTURES
from tools.apps import app_hub as hub
from tools.apps import fw_resolve, sd_loader
from tools.apps.sd_loader import demo_app, format as app_fmt


def _read_cstr(mem: MemoryBus, addr: int, limit: int = 256) -> str:
    out = bytearray()
    for i in range(limit):
        b = mem.read_u8(addr + i)
        if b == 0:
            break
        out.append(b)
    return out.decode("ascii")


def _write_cstr(mem: MemoryBus, addr: int, text: str) -> None:
    raw = text.encode("ascii") + b"\x00"
    for i, b in enumerate(raw):
        mem.write_u8(addr + i, b)


class SdLoaderHarness:
    """Minimal RxCpu test harness for sd_loader with mocked GRP_FS and LCD."""

    def __init__(self, version: int = 127) -> None:
        root = FIXTURES / str(version)
        stock_c1 = (root / "component1.bin").read_bytes()
        self.ctx = hub.BundleContext(bytearray(stock_c1), bytearray((root / "component4.bin").read_bytes()))
        rx = bytearray(dat.word_swap(stock_c1))
        data_va = hub.BASE + hub.DATA_POOL_START
        data_blob, self.sym = sd_loader._build_data_blob(data_va)
        self.ram_base = hub.RAM_STATE_START
        self.info = sd_loader.install(
            rx,
            code_off=hub.CODE_POOL_START,
            data_va=data_va,
            sym=self.sym,
            ram_base=self.ram_base,
            profile=self.ctx.profile,
        )
        patched_c1 = bytearray(dat.word_swap(rx))
        patched_c1[hub.DATA_POOL_START : hub.DATA_POOL_START + len(data_blob)] = data_blob
        # Patch trigger_sid=274, trigger_idx=2 for key_hook testing
        patched_c1[hub.DATA_POOL_START : hub.DATA_POOL_START + 4] = pack(">HH", 274, 2)
        # Populate HostApiTable v1 (all 36 slots)
        p = self.ctx.profile
        api_off = hub.DATA_POOL_START + self.sym["host_api_rel"]
        sd_loader.populate_host_api_table(patched_c1, api_off, p, self.info)

        self.patched_c1 = bytes(patched_c1)
        self.mem = MemoryBus(self.patched_c1, b"")
        self.p = p
        self.drawn: list[tuple[str, int, int, int]] = []
        self.fs_calls: list[tuple[str, tuple]] = []

        # Mock filesystem state
        self.sd_mounted = 4
        self.opendir_rc = 0
        self.dirents: list[tuple[int, str, int]] = []
        self.files: dict[str, bytes] = {}
        self._next_rc = 0
        self._file_pos = 0
        self._cur_file: bytes | None = None

    def _ret(self, cpu: RxCpu) -> None:
        cpu.pc = self.mem.read_u32(cpu.r[0])
        cpu.r[0] += 4

    def _handle_stubs(self, cpu: RxCpu) -> bool:
        pc = cpu.pc
        p = self.p
        text_va = hub.BASE + self.info["text_pc"]
        blit_va = hub.BASE + p.fn_11023d
        bl_va = hub.BASE + p.ss_backlight
        wake_va = hub.BASE + p.fn_89b03
        opendir_va = hub.BASE + p.fn_fs_opendir_submit
        readdir_va = hub.BASE + p.fn_fs_readdir_submit
        closedir_va = hub.BASE + p.fn_fs_closedir_submit
        open_va = hub.BASE + p.fn_fs_open_submit
        read_va = hub.BASE + p.fn_fs_read_submit
        close_va = hub.BASE + p.fn_fs_close
        wait_va = hub.BASE + p.fn_fs_wait

        if pc == text_va:
            self.drawn.append((_read_cstr(self.mem, cpu.r[1]), cpu.r[2], cpu.r[3], cpu.r[4]))
            self._ret(cpu)
            return True
        if pc in (blit_va, bl_va, wake_va):
            self._ret(cpu)
            return True
        if pc == opendir_va:
            path = _read_cstr(self.mem, cpu.r[1])
            self.fs_calls.append(("opendir", (path,)))
            self.mem.write_u32(cpu.r[2], 0x101)
            self._next_rc = self.opendir_rc
            cpu.r[1] = 1
            self._ret(cpu)
            return True
        if pc == readdir_va:
            dirent_ptr = cpu.r[2]
            in_off = self.mem.read_u32(dirent_ptr + 0x2C)
            if in_off < len(self.dirents):
                dtype, name, size = self.dirents[in_off]
                name_ptr = self.mem.read_u32(dirent_ptr + 0x08)
                raw = name.encode("ascii")
                for i, b in enumerate(raw):
                    self.mem.write_u8(name_ptr + i, b)
                self.mem.write_u16(dirent_ptr + 0x0C, len(raw))
                self.mem.write_u8(dirent_ptr + 0x0E, dtype)
                self.mem.write_u32(dirent_ptr + 0x14, size)
                self.mem.write_u32(dirent_ptr + 0x30, in_off + 1)
                self._next_rc = 0
            else:
                self._next_rc = 0xFFFFB9ED
            cpu.r[1] = 2
            self._ret(cpu)
            return True
        if pc == closedir_va:
            self.fs_calls.append(("closedir", (cpu.r[1],)))
            self._next_rc = 0
            cpu.r[1] = 3
            self._ret(cpu)
            return True
        if pc == open_va:
            path = _read_cstr(self.mem, cpu.r[1])
            self.fs_calls.append(("open", (path, cpu.r[2])))
            if path in self.files:
                self._cur_file = self.files[path]
                self._file_pos = 0
                self.mem.write_u32(cpu.r[3], 0x202)
                self._next_rc = 0
            else:
                self._cur_file = None
                self._next_rc = 0xFFFFB901
            cpu.r[1] = 4
            self._ret(cpu)
            return True
        if pc == read_va:
            buf_ptr, req_len, out_ptr = cpu.r[2], cpu.r[3], cpu.r[4]
            data = self._cur_file or b""
            chunk = data[self._file_pos : self._file_pos + req_len]
            for i, b in enumerate(chunk):
                self.mem.write_u8(buf_ptr + i, b)
            self._file_pos += len(chunk)
            self.mem.write_u32(out_ptr, len(chunk))
            self._next_rc = 0
            cpu.r[1] = 6
            self._ret(cpu)
            return True
        if pc == close_va:
            self.fs_calls.append(("close", (cpu.r[1],)))
            cpu.r[1] = 0
            self._ret(cpu)
            return True
        if pc == wait_va:
            cpu.r[1] = self._next_rc
            self._ret(cpu)
            return True
        return False

    def call_addr(
        self,
        pc_va: int,
        *,
        r1: int = 0,
        r2: int = 0,
        r3: int = 0,
        r4: int = 0,
        max_steps: int = 500_000,
    ) -> RxCpu:
        self.mem.write_u8(self.p.ram_sd_state, self.sd_mounted)
        cpu = RxCpu(self.mem)
        ret_addr = 0xFFE00004
        cpu.r[0] = 0x7F000
        cpu.r[1], cpu.r[2], cpu.r[3], cpu.r[4] = r1, r2, r3, r4
        cpu.r[0] -= 4
        self.mem.write_u32(cpu.r[0], ret_addr)
        cpu.pc = pc_va
        for _ in range(max_steps):
            if cpu.pc == ret_addr:
                return cpu
            if self._handle_stubs(cpu):
                continue
            cpu.step()
        raise AssertionError(f"call {pc_va:#x} did not return within {max_steps} steps (pc={cpu.pc:#x})")

    def call(self, fn_key: str, **kwargs) -> RxCpu:
        return self.call_addr(hub.BASE + self.info[fn_key], **kwargs)

    def press(self, row0: int = 0, row1: int = 0, row2: int = 0, *, max_steps: int = 50_000) -> str:
        key_scan_base = self.p.g2048_key_ram + (0x4BE1F - 0x4BD67)
        chain_exit = hub.BASE + self.p.g2048_key_hook + 6
        self.mem.write_u8(key_scan_base + 0, row0)
        self.mem.write_u8(key_scan_base + 1, row1)
        self.mem.write_u8(key_scan_base + 2, row2)
        self.mem.write_u8(key_scan_base + 3, 0)
        cpu = RxCpu(self.mem)
        ret_addr = 0xFFE00004
        cpu.r[0] = 0x7F000
        cpu.r[0] -= 4
        self.mem.write_u32(cpu.r[0], ret_addr)
        cpu.r[0] -= 20
        cpu.pc = hub.BASE + self.info["key_hook_pc"]
        for _ in range(max_steps):
            if cpu.pc == ret_addr:
                return "swallowed"
            if cpu.pc == chain_exit:
                return "chained"
            if self._handle_stubs(cpu):
                continue
            cpu.step()
        raise AssertionError(f"key_hook did not finish (pc={cpu.pc:#x})")


class SdLoaderTests(unittest.TestCase):
    def test_fw_resolve_fs_read_and_lseek_all_versions(self):
        for version in (122, 123, 125, 126, 127):
            with self.subTest(version=version):
                c1 = (FIXTURES / str(version) / "component1.bin").read_bytes()
                p = fw_resolve.resolve_profile(c1)
                self.assertGreater(p.fn_fs_read, p.fn_fs_close)
                self.assertLess(p.fn_fs_read, p.fn_fs_write)
                self.assertGreater(p.fn_fs_lseek, p.fn_fs_write)
                self.assertLess(p.fn_fs_lseek, p.fn_fs_write + 0x60)

    def test_app_container_pack_unpack_and_validation(self):
        app_bytes, meta = demo_app.build_hello_app()
        hdr, payload, assets = app_fmt.unpack_sd_app(app_bytes)
        self.assertEqual(assets, b"")
        self.assertEqual(hdr.abi_ver, app_fmt.APP_ABI_VERSION)
        self.assertEqual(hdr.flags, app_fmt.APP_FLAG_PRESWAPPED)
        self.assertEqual(hdr.title, "Hello RAM App")
        self.assertEqual(hdr.off_on_enter, meta["off_on_enter"])
        self.assertEqual(hdr.off_on_key, meta["off_on_key"])
        self.assertEqual(hdr.off_on_render, meta["off_on_render"])
        self.assertEqual(hdr.bss_size, demo_app.DEMO_BSS_SIZE)
        self.assertEqual(len(payload), hdr.code_size)
        self.assertEqual(len(app_bytes), app_fmt.APP_HEADER_SIZE + hdr.code_size)

        # Corrupted payload fails CRC32
        corrupted = bytearray(app_bytes)
        corrupted[-1] ^= 0xFF
        with self.assertRaisesRegex(ValueError, "CRC32 mismatch"):
            app_fmt.unpack_sd_app(bytes(corrupted))

        # Bad magic fails
        bad_magic = bytearray(app_bytes)
        bad_magic[0:4] = b"NOPE"
        with self.assertRaisesRegex(ValueError, "Bad .app magic"):
            app_fmt.unpack_sd_app(bytes(bad_magic))

        # Arena overflow fails at pack time
        with self.assertRaisesRegex(ValueError, "exceeds .* arena"):
            app_fmt.pack_sd_app(
                title="Too Big",
                rx_code=b"\x02\x00\x00\x00",
                off_on_enter=0,
                off_on_key=0,
                off_on_render=0,
                bss_size=app_fmt.APP_ARENA_SIZE,
            )

    def test_disassembly_zero_unknown_opcodes(self):
        # 1. Disassemble sd_loader ROM code
        h = SdLoaderHarness()
        dis = RxDisassembler(MemoryBus(h.patched_c1, b""))
        pc = hub.BASE + hub.CODE_POOL_START
        end = pc + h.info["code_bytes"]
        unknown_loader = []
        while pc < end:
            txt, length = dis.disasm(pc)
            if "???" in txt or txt.startswith(".byte"):
                unknown_loader.append((hex(pc), txt))
            pc += length
        self.assertEqual(unknown_loader, [])

        # 2. Disassemble HELLO.APP code in RAM at APP_LOAD_BASE
        app_bytes, meta = demo_app.build_hello_app()
        _, payload, _ = app_fmt.unpack_sd_app(app_bytes)
        mem = MemoryBus(h.patched_c1, b"")
        for i, b in enumerate(payload):
            mem.write_u8(app_fmt.APP_LOAD_BASE + i, b)
        dis_ram = RxDisassembler(mem)
        pc = app_fmt.APP_LOAD_BASE
        end = app_fmt.APP_LOAD_BASE + meta["code_len"]
        unknown_app = []
        while pc < end:
            txt, length = dis_ram.disasm(pc)
            if "???" in txt or txt.startswith(".byte"):
                unknown_app.append((hex(pc), txt))
            pc += length
        self.assertEqual(unknown_app, [])

    def test_multi_version_build_and_host_api_table(self):
        for version in (122, 123, 125, 126, 127):
            root = FIXTURES / str(version)
            stock_c1 = (root / "component1.bin").read_bytes()
            stock_c4 = (root / "component4.bin").read_bytes()
            for mods, expected_idx in (
                (["sd_loader"], 0),
                (["screensaver", "sd_loader"], 0),
            ):
                with self.subTest(version=version, mods=mods):
                    c1 = bytearray(stock_c1)
                    c4 = bytearray(stock_c4)
                    ctx = hub.BundleContext(c1, c4)
                    for fn in hub.resolve_modules(mods):
                        fn(ctx)
                    ctx.write_app_table()
                    self.assertIsNotNone(ctx.sd_loader_sid_patch_off)
                    assert ctx.sd_loader_sid_patch_off is not None
                    sid, idx = unpack_from(">HH", c1, ctx.sd_loader_sid_patch_off)
                    self.assertEqual(sid, ctx.profile.scr_count)
                    self.assertEqual(idx, expected_idx)

                    # Verify HostApiTable v1 entries (36 slots) immediately after trigger_sid/idx
                    api = unpack_from(f">{app_fmt.HOST_API_COUNT}I", c1, ctx.sd_loader_sid_patch_off + 4)
                    self.assertEqual(api[0], app_fmt.APP_ABI_VERSION)
                    self.assertEqual(api[1], app_fmt.APP_LOAD_BASE)
                    self.assertEqual(api[2], app_fmt.APP_ARENA_SIZE)
                    self.assertEqual(api[3], ctx.profile.theme_ram)
                    self.assertEqual(api[app_fmt.API_SD_STATE_ADDR // 4], ctx.profile.ram_sd_state)
                    self.assertEqual(api[app_fmt.API_LCD_BUF_ADDR // 4], sd_loader.LCD_BUF)
                    for slot_idx in range(4, app_fmt.HOST_API_COUNT):
                        if slot_idx in (app_fmt.API_SD_STATE_ADDR // 4, app_fmt.API_LCD_BUF_ADDR // 4):
                            continue
                        self.assertGreaterEqual(api[slot_idx], hub.BASE)

                    desc = next(d for d in ctx.descriptors if d.slug == "sd_loader")
                    self.assertGreater(desc.nor_res_size, 0)
                    self.assertTrue(desc.flags & hub.FLAG_MAIN_MENU)
                    self.assertEqual(ctx.main_menu_slots, {"sd_loader": 10})
                    self.assertEqual(ctx.main_menu_count, 11)
                    self.assertEqual(desc.ram_state_size, sd_loader.SL_STATE_SIZE)

    def test_main_menu_slot_left_of_2048_and_hook_chaining(self):
        root = FIXTURES / "127"
        stock_c1 = (root / "component1.bin").read_bytes()
        stock_c4 = (root / "component4.bin").read_bytes()

        # 1. game_2048 alone stays at slot 10 (Page 2, 2nd icon)
        ctx_2048 = hub.BundleContext(bytearray(stock_c1), bytearray(stock_c4))
        for fn in hub.resolve_modules(["game_2048"]):
            fn(ctx_2048)
        self.assertEqual(ctx_2048.main_menu_slots, {"game_2048": 10})
        self.assertEqual(ctx_2048.main_menu_count, 11)

        # 2. sd_loader + game_2048 (+ zh_cn): sd_loader at slot 10 (left), game_2048 at slot 11 (right)
        c1 = bytearray(stock_c1)
        c4 = bytearray(stock_c4)
        ctx = hub.BundleContext(c1, c4)
        for fn in hub.resolve_modules(["zh_cn", "sd_loader", "game_2048"]):
            fn(ctx)
        ctx.write_app_table()
        p = ctx.profile

        self.assertEqual(ctx.main_menu_slots, {"sd_loader": 10, "game_2048": 11})
        self.assertEqual(ctx.main_menu_count, 12)
        menu0_count = c1[p.menu_tbl]
        self.assertEqual(menu0_count, 12)

        # Verify 0 unknown opcodes in both sd_loader and game_2048 code slots
        mem = MemoryBus(bytes(c1), bytes(c4))
        dis = RxDisassembler(mem)
        for slug in ("sd_loader", "game_2048"):
            desc = next(d for d in ctx.descriptors if d.slug == slug)
            pc = desc.code_start
            end = pc + desc.code_size
            unknown = []
            while pc < end:
                txt, length = dis.disasm(pc)
                if "???" in txt or txt.startswith(".byte"):
                    unknown.append((hex(pc), txt))
                pc += length
            self.assertEqual(unknown, [], f"unknown opcodes in {slug}: {unknown}")

        # 3. RxCpu verification of chained menu_id_hook
        id_hook_va = hub.BASE + p.g2048_menu_id_hook
        id_done_va = id_hook_va + 8
        for start_r14, stock_byte, expected_r8 in (
            (0, 0x05, 0x05),   # stock slot -> preserved
            (10, 0x01, 11),    # slot 10 -> sd_loader icon ID 11
            (11, 0x01, 12),    # slot 11 -> game_2048 icon ID 12
        ):
            with self.subTest(hook="menu_id_hook", start_r14=start_r14):
                cpu = RxCpu(mem)
                cpu.r[0] = 0x7F000
                mem.write_u32(0x7E000, 0x7E010)
                mem.write_u8(0x7E010, stock_byte)
                cpu.r[7] = 0x7E000
                cpu.r[14] = start_r14
                cpu.r[5] = 0
                cpu.pc = id_hook_va
                for _ in range(100):
                    if cpu.pc == id_done_va:
                        break
                    cpu.step()
                self.assertEqual(cpu.pc, id_done_va)
                self.assertEqual(cpu.r[14], start_r14 + 1)
                self.assertEqual(cpu.r[8], expected_r8)

        # 4. RxCpu verification of chained menu_icon_hook (Light/Dark + EN/ZH + stock passthrough)
        ico_hook_va = hub.BASE + p.g2048_menu_ico_hook
        ico_stock_va = ico_hook_va + 6
        ico_done_va = hub.BASE + p.fn_12e1b9
        blit_va = hub.BASE + p.fn_11023d
        # Set up rect table at 0x7E100 (entry 0: x=10,y=20; entry 1: x=10,y=75) and slot_rects at 0x7E200
        mem.write_u16(0x7E100, 10)
        mem.write_u16(0x7E102, 20)
        mem.write_u16(0x7E108, 10)
        mem.write_u16(0x7E10A, 75)
        mem.write_u32(0x7E200, 0)
        mem.write_u32(0x7E204, 1)

        for icon_id, theme, lang, expect_blits in (
            (11, 0, 0, [(55, 106), (24, 106)]),  # sd_loader Light EN
            (11, 1, 1, [(55, 106), (24, 106)]),  # sd_loader Dark ZH
            (12, 0, 0, [(55, 106), (24, 106)]),  # game_2048 Light
            (5, 0, 0, []),                       # stock icon -> passthrough
        ):
            with self.subTest(hook="menu_icon_hook", icon_id=icon_id, theme=theme, lang=lang):
                mem.write_u8(p.theme_ram, theme)
                mem.write_u8(p.settings_base + 0x1AAF, lang)
                cpu = RxCpu(mem)
                cpu.r[0] = 0x7F000
                mem.write_u32(cpu.r[0], 10)  # selected slot = 10
                cpu.r[6] = 0x7E200
                cpu.r[10] = icon_id - 1
                cpu.r[13] = 0x7E100
                cpu.r[14] = icon_id
                cpu.pc = ico_hook_va
                blits: list[tuple[int, int]] = []
                for _ in range(200_000):
                    if cpu.pc == blit_va:
                        blits.append((cpu.r[1], cpu.r[2]))
                        cpu.pc = mem.read_u32(cpu.r[0])
                        cpu.r[0] += 4
                        continue
                    if cpu.pc in (ico_done_va, ico_stock_va):
                        break
                    cpu.step()
                if expect_blits:
                    self.assertEqual(cpu.pc, ico_done_va)
                    self.assertEqual(blits, expect_blits)
                else:
                    self.assertEqual(cpu.pc, ico_stock_va)

        # 5. RxCpu verification of Main MENU [ENT] launch for slot 10 (sd_loader) vs slot 11 (2048)
        sd_desc = next(d for d in ctx.descriptors if d.slug == "sd_loader")
        g2_desc = next(d for d in ctx.descriptors if d.slug == "game_2048")
        key_scan_base = p.g2048_key_ram + (0x4BE1F - 0x4BD67)
        key_prev_base = p.g2048_key_ram + (0x4BD73 - 0x4BD67)
        key_hook_va = hub.BASE + p.g2048_key_hook
        wake_va = hub.BASE + p.fn_89b03
        bl_va = hub.BASE + p.ss_backlight

        for slot, check_slug in ((10, "sd_loader"), (11, "game_2048")):
            with self.subTest(launch_slot=slot, app=check_slug):
                m = MemoryBus(bytes(c1), bytes(c4))
                m.write_u16(p.ram_screen, 1)
                m.write_u16(p.ram_menu_idx, slot)
                m.write_u32(key_prev_base, 0)
                m.write_u8(key_scan_base + 1, 1 << 1)  # [ENT] rising
                cpu = RxCpu(m)
                ret_addr = 0xFFE00004
                cpu.r[0] = 0x7F000
                cpu.r[0] -= 4
                m.write_u32(cpu.r[0], ret_addr)
                cpu.r[0] -= 20
                cpu.pc = key_hook_va
                for _ in range(50_000):
                    if cpu.pc in (wake_va, bl_va):
                        cpu.pc = m.read_u32(cpu.r[0])
                        cpu.r[0] += 4
                        continue
                    if cpu.pc == ret_addr:
                        break
                    cpu.step()
                self.assertEqual(cpu.pc, ret_addr)
                if check_slug == "sd_loader":
                    self.assertEqual(m.read_u8(sd_desc.ram_state_addr), sd_loader.ST_LOAD_DIR)
                    self.assertEqual(m.read_u8(g2_desc.ram_state_addr + 20), 0)
                else:
                    self.assertEqual(m.read_u8(g2_desc.ram_state_addr + 20), 1)
                    self.assertEqual(m.read_u8(sd_desc.ram_state_addr), sd_loader.ST_IDLE)

    def test_crc32_update_matches_zlib(self):
        h = SdLoaderHarness()
        for sample in (b"", b"123456789", bytes(range(256))):
            with self.subTest(n=len(sample)):
                buf_addr = sd_loader.LINE_BUF
                for i, b in enumerate(sample):
                    h.mem.write_u8(buf_addr + i, b)
                cpu = h.call("crc_pc", r1=0xFFFFFFFF, r2=buf_addr, r3=len(sample))
                got = (~cpu.r[1]) & 0xFFFFFFFF
                self.assertEqual(got, zlib.crc32(sample) & 0xFFFFFFFF)

    def test_load_dir_filters_app_files_and_handles_errors(self):
        h = SdLoaderHarness()
        h.dirents = [
            (2, ".", 0),
            (2, "..", 0),
            (2, "SUBDIR.APP", 0),        # directory, must be skipped
            (1, "README.TXT", 128),      # non-.APP, must be skipped
            (1, "HELLO.APP", 640),
            (3, "snake_game.app", 1024), # LFN lowercase .app
            (1, "SNAKE_~1.APP", 1024),
        ]
        h.call("load_dir_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_BROWSE)
        self.assertEqual(h.mem.read_u16(h.ram_base + 6), 2)  # S_COUNT
        names = [
            _read_cstr(h.mem, sd_loader.ENTRY_TABLE + i * sd_loader.ENTRY_STRIDE + 4)
            for i in range(2)
        ]
        self.assertEqual(names, ["HELLO.APP", "snake_game.app"])

        # No SD card error
        h.sd_mounted = 0
        h.opendir_rc = 0xFFFFB902
        h.call("load_dir_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_ERR)
        self.assertEqual(h.mem.read_u8(h.ram_base + 4), sd_loader.ERR_NO_SD)

    def test_load_app_error_paths(self):
        h = SdLoaderHarness()
        good_app, _ = demo_app.build_hello_app()

        # 1. Missing file -> ERR_OPENFILE
        _write_cstr(h.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\MISSING.APP")
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_ERR)
        self.assertEqual(h.mem.read_u8(h.ram_base + 4), sd_loader.ERR_OPENFILE)

        # 2. Bad magic -> ERR_BAD_MAGIC
        bad_magic = bytearray(good_app)
        bad_magic[0:4] = b"XXXX"
        h.files["C:\\ID-52\\Apps\\BADMAG.APP"] = bytes(bad_magic)
        _write_cstr(h.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\BADMAG.APP")
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 4), sd_loader.ERR_BAD_MAGIC)

        # 3. Bad ABI -> ERR_BAD_ABI
        bad_abi = bytearray(good_app)
        pack_into(">H", bad_abi, 8, 99)
        h.files["C:\\ID-52\\Apps\\BADABI.APP"] = bytes(bad_abi)
        _write_cstr(h.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\BADABI.APP")
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 4), sd_loader.ERR_BAD_ABI)

        # 4. Too large -> ERR_TOO_LARGE
        too_big = bytearray(good_app)
        pack_into(">I", too_big, 16, app_fmt.APP_ARENA_SIZE)
        h.files["C:\\ID-52\\Apps\\BIG.APP"] = bytes(too_big)
        _write_cstr(h.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\BIG.APP")
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 4), sd_loader.ERR_TOO_LARGE)

        # 5. Bad CRC32 -> ERR_BAD_CRC (without jumping into corrupted code)
        bad_crc = bytearray(good_app)
        bad_crc[-1] ^= 0x55
        h.files["C:\\ID-52\\Apps\\BADCRC.APP"] = bytes(bad_crc)
        _write_cstr(h.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\BADCRC.APP")
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_ERR)
        self.assertEqual(h.mem.read_u8(h.ram_base + 4), sd_loader.ERR_BAD_CRC)

    def test_end_to_end_hello_app_ram_execution_and_controls(self):
        h = SdLoaderHarness()
        good_app, meta = demo_app.build_hello_app()
        bad_crc = bytearray(good_app)
        bad_crc[-1] ^= 0xFF

        h.dirents = [
            (1, "BADCRC.APP", len(bad_crc)),
            (1, "HELLO.APP", len(good_app)),
        ]
        h.files["C:\\ID-52\\Apps\\BADCRC.APP"] = bytes(bad_crc)
        h.files["C:\\ID-52\\Apps\\HELLO.APP"] = good_app

        key_prev_base = h.p.g2048_key_ram + (0x4BD73 - 0x4BD67)
        h.mem.write_u16(h.p.ram_screen, 274)
        h.mem.write_u16(h.p.ram_menu_idx, 2)
        h.mem.write_u32(key_prev_base, 0)

        # 1. Enter SD App Loader from App Hub
        self.assertEqual(h.press(row1=1 << 1), "swallowed")  # [ENT]
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_LOAD_DIR)
        h.press()

        # 2. Scan directory & render browser
        h.call("load_dir_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_BROWSE)
        h.drawn.clear()
        h.call("render_pc")
        self.assertEqual(h.drawn[0][0], "SD APP LOADER  C:\\ID-52\\Apps")
        self.assertEqual(h.drawn[1][0], "2 APPS   SEL 1/2")
        self.assertTrue(h.drawn[2][0].startswith("> BADCRC.APP"))
        self.assertTrue(h.drawn[3][0].startswith("  HELLO.APP"))

        # 3. Try launching BADCRC.APP -> ST_ERR (ERR_BAD_CRC), then [VFO] returns to ST_LOAD_DIR
        h.press(row1=1 << 1)  # [ENT]
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_LOAD_APP)
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_ERR)
        self.assertEqual(h.mem.read_u8(h.ram_base + 4), sd_loader.ERR_BAD_CRC)
        h.drawn.clear()
        h.call("render_pc")
        self.assertEqual(h.drawn[1][0], "ERR: CRC32 CHECKSUM MISMATCH")

        h.press(row2=1 << 2)  # [VFO] -> back to ST_LOAD_DIR
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_LOAD_DIR)
        h.call("load_dir_pc")

        # 4. Select HELLO.APP ([DOWN]), launch ([ENT]) -> loads into SRAM & executes on_enter
        h.press(row1=1 << 0)  # [DOWN]
        h.press()
        self.assertEqual(h.mem.read_u16(h.ram_base + 8), 1)
        h.press(row1=1 << 1)  # [ENT]
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_LOAD_APP)

        # Pre-poison .bss area to prove load_app zeroes .bss before calling on_enter
        bss_va = meta["bss_va"]
        for i in range(demo_app.DEMO_BSS_SIZE):
            h.mem.write_u8(bss_va + i, 0xAA)

        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_RUNNING)
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_MAGIC_RAN), demo_app.DEMO_MAGIC_RAN)
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_COUNTER), 0)
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_COLOR_IDX), 0)
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_API_PTR), h.sym["host_api"])

        # 5. Execute HELLO.APP on_render(HostApiTable) from SRAM
        app_render_va = h.mem.read_u32(h.ram_base + 36)
        h.drawn.clear()
        h.call_addr(app_render_va, r1=h.sym["host_api"])
        lines = [txt for txt, _, _, _ in h.drawn]
        self.assertEqual(lines[0], "HELLO FROM MICROSD RAM!")
        self.assertEqual(lines[1], "EXEC @ 0x0005FD40 (ABI V1)")
        self.assertEqual(lines[2], "COUNTER: 0")
        self.assertEqual(h.drawn[2][2], demo_app.COL_CYAN)

        # 6. Interactive keys dispatched through sd_loader key_hook -> RAM on_key
        h.press(row1=1 << 2)  # [UP] -> 1
        h.press()
        h.press(row1=1 << 2)  # [UP] -> 2
        h.press()
        h.press(row1=1 << 0)  # [DOWN] -> 1
        h.press()
        h.press(row2=1 << 1)  # [RIGHT] -> color_idx = 1 (GREEN)
        h.press()
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_COUNTER), 1)
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_COLOR_IDX), 1)

        h.drawn.clear()
        h.call_addr(app_render_va, r1=h.sym["host_api"])
        self.assertEqual(h.drawn[2][0], "COUNTER: 1")
        self.assertEqual(h.drawn[2][2], demo_app.COL_GREEN)

        # [ENT] resets counter to 0
        h.press(row1=1 << 1)
        h.press()
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_COUNTER), 0)

        # 6b. Cooperative request_tick sets S_TICK_REQ = 1
        req_tick_va = h.mem.read_u32(h.sym["host_api"] + app_fmt.API_FN_REQUEST_TICK)
        self.assertEqual(h.mem.read_u8(h.ram_base + 52), 0)
        h.call_addr(req_tick_va)
        self.assertEqual(h.mem.read_u8(h.ram_base + 52), 1)

        # 7. Emergency exit chord [MENU]+[VFO] exits app to ST_LOAD_DIR and clears S_TICK_REQ
        h.press(row0=1 << 2, row2=1 << 2)
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_LOAD_DIR)
        self.assertEqual(h.mem.read_u8(h.ram_base + 52), 0)

        # 8. Re-launch HELLO.APP and test normal [VFO] exit -> ST_LOAD_DIR -> ST_BROWSE -> ST_IDLE
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_RUNNING)
        h.press(row2=1 << 2)  # [VFO] -> app returns 2 -> loader switches to ST_LOAD_DIR
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_LOAD_DIR)
        h.call("load_dir_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_BROWSE)
        h.press(row2=1 << 2)  # [VFO] -> ST_IDLE
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_IDLE)

    def test_demo_app_cli_writes_valid_app_file(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as td:
            out = Path(td) / "HELLO.APP"
            rc = demo_app.main(["--out", str(out)])
            self.assertEqual(rc, 0)
            raw = out.read_bytes()
            hdr, payload, assets = app_fmt.unpack_sd_app(raw)
            self.assertEqual(hdr.title, "Hello RAM App")
            self.assertEqual(len(payload), hdr.code_size)
            self.assertEqual(assets, b"")


if __name__ == "__main__":
    unittest.main()
