"""Unit and RxCpu execution tests for the ID-52E SD Card File Manager (sd_files)."""

from __future__ import annotations

import unittest
from struct import pack, unpack_from

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools._id52 import dat
from tools.analysis.paths import FIXTURES
from tools.apps import app_hub as hub
from tools.apps import sd_files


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


class SdFilesHarness:
    """Minimal RxCpu test harness for calling sd_files subroutines with mocked GRP_FS & LCD."""

    def __init__(self, version: int = 127) -> None:
        root = FIXTURES / str(version)
        stock_c1 = (root / "component1.bin").read_bytes()
        self.ctx = hub.BundleContext(bytearray(stock_c1), bytearray((root / "component4.bin").read_bytes()))
        rx = bytearray(dat.word_swap(stock_c1))
        data_va = hub.BASE + hub.DATA_POOL_START
        data_blob, self.sym = sd_files._build_data_blob(data_va)
        self.ram_base = hub.RAM_STATE_START
        self.info = sd_files.install(
            rx,
            code_off=hub.CODE_POOL_START,
            data_va=data_va,
            sym=self.sym,
            ram_base=self.ram_base,
            profile=self.ctx.profile,
        )
        patched_c1 = bytearray(dat.word_swap(rx))
        patched_c1[hub.DATA_POOL_START : hub.DATA_POOL_START + len(data_blob)] = data_blob
        # Patch trigger_sid=274, trigger_idx=1 for key_hook testing
        patched_c1[hub.DATA_POOL_START : hub.DATA_POOL_START + 4] = pack(">HH", 274, 1)

        self.mem = MemoryBus(bytes(patched_c1), b"")
        self.p = self.ctx.profile
        self.drawn: list[tuple[str, int, int, int]] = []
        self.fs_calls: list[tuple[str, tuple]] = []

        # Mock filesystem state
        self.sd_mounted = 4
        self.opendir_rc = 0
        self.dirents: list[tuple[int, str, int]] = []  # (type, name, size)
        self.files: dict[str, bytes] = {}
        self.unlink_rc = 0
        self.rmdir_rc = 0
        self._next_rc = 0
        self._file_pos = 0
        self._cur_file: bytes | None = None

    def _ret(self, cpu: RxCpu) -> None:
        cpu.pc = self.mem.read_u32(cpu.r[0])
        cpu.r[0] += 4

    def call(
        self,
        fn_key: str,
        *,
        r1: int = 0,
        r2: int = 0,
        r3: int = 0,
        r4: int = 0,
        max_steps: int = 200_000,
    ) -> RxCpu:
        self.mem.write_u8(self.p.ram_sd_state, self.sd_mounted)
        cpu = RxCpu(self.mem)
        ret_addr = 0xFFE00004
        cpu.r[0] = 0x7F000
        cpu.r[1], cpu.r[2], cpu.r[3], cpu.r[4] = r1, r2, r3, r4
        cpu.r[0] -= 4
        self.mem.write_u32(cpu.r[0], ret_addr)
        cpu.pc = hub.BASE + self.info[fn_key]

        p = self.p
        text_va = hub.BASE + self.info["text_pc"]
        blit_va = hub.BASE + p.fn_11023d
        bl_va = hub.BASE + p.ss_backlight
        wake_va = hub.BASE + p.fn_89b03
        opendir_va = hub.BASE + p.fn_fs_opendir_submit
        readdir_va = hub.BASE + p.fn_fs_readdir_submit
        closedir_va = hub.BASE + p.fn_fs_closedir_submit
        open_va = hub.BASE + p.fn_fs_open_submit
        lseek_va = hub.BASE + p.fn_fs_lseek_submit
        read_va = hub.BASE + p.fn_fs_read_submit
        close_va = hub.BASE + p.fn_fs_close
        unlink_va = hub.BASE + p.fn_fs_unlink_submit
        rmdir_va = hub.BASE + p.fn_fs_rmdir_submit
        wait_va = hub.BASE + p.fn_fs_wait

        for _ in range(max_steps):
            pc = cpu.pc
            if pc == ret_addr:
                return cpu
            if pc == text_va:
                self.drawn.append((_read_cstr(self.mem, cpu.r[1]), cpu.r[2], cpu.r[3], cpu.r[4]))
                self._ret(cpu)
                continue
            if pc in (blit_va, bl_va, wake_va):
                self._ret(cpu)
                continue
            if pc == opendir_va:
                path = _read_cstr(self.mem, cpu.r[1])
                self.fs_calls.append(("opendir", (path,)))
                self.mem.write_u32(cpu.r[2], 0x101)
                self._next_rc = self.opendir_rc
                cpu.r[1] = 1
                self._ret(cpu)
                continue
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
                    self._next_rc = 0xFFFFB9ED  # negative = end of dir
                cpu.r[1] = 2
                self._ret(cpu)
                continue
            if pc == closedir_va:
                self.fs_calls.append(("closedir", (cpu.r[1],)))
                self._next_rc = 0
                cpu.r[1] = 3
                self._ret(cpu)
                continue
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
                continue
            if pc == lseek_va:
                self._file_pos = cpu.r[2]
                self.mem.write_u32(cpu.r[4], self._file_pos)
                self._next_rc = 0
                cpu.r[1] = 5
                self._ret(cpu)
                continue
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
                continue
            if pc == close_va:
                self.fs_calls.append(("close", (cpu.r[1],)))
                cpu.r[1] = 0
                self._ret(cpu)
                continue
            if pc == unlink_va:
                path = _read_cstr(self.mem, cpu.r[1])
                self.fs_calls.append(("unlink", (path,)))
                self._next_rc = self.unlink_rc
                cpu.r[1] = 7
                self._ret(cpu)
                continue
            if pc == rmdir_va:
                path = _read_cstr(self.mem, cpu.r[1])
                self.fs_calls.append(("rmdir", (path,)))
                self._next_rc = self.rmdir_rc
                cpu.r[1] = 8
                self._ret(cpu)
                continue
            if pc == wait_va:
                cpu.r[1] = self._next_rc
                self._ret(cpu)
                continue
            cpu.step()
        raise AssertionError(f"{fn_key} did not return within {max_steps} steps (pc={cpu.pc:#x})")


class SdFilesTests(unittest.TestCase):
    def test_multi_version_build_and_menu_trigger_patch(self):
        for version in (122, 123, 125, 126, 127):
            root = FIXTURES / str(version)
            stock_c1 = (root / "component1.bin").read_bytes()
            stock_c4 = (root / "component4.bin").read_bytes()
            for mods, expected_idx in (
                (["sd_files"], 0),
                (["sd_dump", "sd_files"], 1),
            ):
                with self.subTest(version=version, mods=mods):
                    c1 = bytearray(stock_c1)
                    c4 = bytearray(stock_c4)
                    ctx = hub.BundleContext(c1, c4)
                    for fn in hub.resolve_modules(mods):
                        fn(ctx)
                    ctx.write_app_table()
                    self.assertIsNotNone(ctx.sd_files_sid_patch_off)
                    assert ctx.sd_files_sid_patch_off is not None
                    sid, idx = unpack_from(">HH", c1, ctx.sd_files_sid_patch_off)
                    self.assertEqual(sid, ctx.profile.scr_count)
                    self.assertEqual(idx, expected_idx)
                    desc = next(d for d in ctx.descriptors if d.slug == "sd_files")
                    self.assertEqual(desc.nor_res_size, 0)
                    self.assertEqual(desc.ram_state_size, sd_files.SF_STATE_SIZE)

    def test_fmt_size_r8(self):
        h = SdFilesHarness()
        cases = [
            (0, "     0 B"),
            (512, "   512 B"),
            (1023, "  1023 B"),
            (1024, "     1 K"),
            (16384, "    16 K"),
            (1024 * 1024, "     1 M"),
            (16 * 1024 * 1024, "    16 M"),
        ]
        for size, expected in cases:
            with self.subTest(size=size):
                h.mem.write_u8(sd_files.LINE_BUF + 8, 0)
                h.call("size_r8_pc", r1=sd_files.LINE_BUF, r2=size)
                self.assertEqual(_read_cstr(h.mem, sd_files.LINE_BUF), expected)

    def test_path_navigation_helpers(self):
        h = SdFilesHarness()
        # build_selected_path from root "C:\"
        _write_cstr(h.mem, sd_files.CUR_PATH, "C:\\")
        h.mem.write_u16(h.ram_base + 10, 0)  # S_SEL = 0
        _write_cstr(h.mem, sd_files.ENTRY_TABLE + 8, "ID-52")
        h.call("build_path_pc")
        self.assertEqual(_read_cstr(h.mem, sd_files.TMP_PATH), "C:\\ID-52")

        # build_selected_path from subdir "C:\ID-52"
        _write_cstr(h.mem, sd_files.CUR_PATH, "C:\\ID-52")
        _write_cstr(h.mem, sd_files.ENTRY_TABLE + 8, "Dump")
        h.call("build_path_pc")
        self.assertEqual(_read_cstr(h.mem, sd_files.TMP_PATH), "C:\\ID-52\\Dump")

        # go_parent_dir: C:\ID-52\Dump -> C:\ID-52 -> C:\ -> unchanged (0)
        _write_cstr(h.mem, sd_files.CUR_PATH, "C:\\ID-52\\Dump")
        cpu = h.call("parent_pc")
        self.assertEqual(cpu.r[1], 1)
        self.assertEqual(_read_cstr(h.mem, sd_files.CUR_PATH), "C:\\ID-52")

        cpu = h.call("parent_pc")
        self.assertEqual(cpu.r[1], 1)
        self.assertEqual(_read_cstr(h.mem, sd_files.CUR_PATH), "C:\\")

        cpu = h.call("parent_pc")
        self.assertEqual(cpu.r[1], 0)
        self.assertEqual(_read_cstr(h.mem, sd_files.CUR_PATH), "C:\\")

    def test_load_dir_lfn_skip_dots_and_partition_dirs_first(self):
        h = SdFilesHarness()
        _write_cstr(h.mem, sd_files.CUR_PATH, "C:\\")
        h.dirents = [
            (2, ".", 0),
            (2, "..", 0),
            (1, "README.TXT", 42),
            (3, "LongFolderName", 0),
            (2, "LONGFO~1", 0),
            (3, "backup_2026.bin", 65536),
            (1, "BACKUP~1.BIN", 65536),
            (2, "ID-52", 0),
        ]
        h.call("load_dir_pc")

        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_BROWSE)
        self.assertEqual(h.mem.read_u16(h.ram_base + 8), 4)   # S_COUNT
        self.assertEqual(h.mem.read_u16(h.ram_base + 40), 2)  # S_DIR_CNT

        entries = []
        for i in range(4):
            base = sd_files.ENTRY_TABLE + i * sd_files.ENTRY_STRIDE
            entries.append((
                h.mem.read_u8(base),
                _read_cstr(h.mem, base + 8),
                h.mem.read_u32(base + 4),
            ))
        # First 2 entries must be directories, next 2 regular files with LFN preserved
        self.assertEqual([e[0] for e in entries], [1, 1, 0, 0])
        self.assertEqual({e[1] for e in entries[:2]}, {"LongFolderName", "ID-52"})
        self.assertEqual({(e[1], e[2]) for e in entries[2:]}, {("README.TXT", 42), ("backup_2026.bin", 65536)})

    def test_load_dir_no_sd_error(self):
        h = SdFilesHarness()
        _write_cstr(h.mem, sd_files.CUR_PATH, "C:\\")
        h.sd_mounted = 0
        h.opendir_rc = 0xFFFFB902
        h.call("load_dir_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_ERR)
        self.assertEqual(h.mem.read_u8(h.ram_base + 5), sd_files.ERR_NO_SD)

    def test_load_view_and_render_hex_and_text(self):
        h = SdFilesHarness()
        sample = b"Hello ID-52!\r\nLine 2\x00\xFF\nThird line"
        _write_cstr(h.mem, sd_files.TMP_PATH, "C:\\NOTES.TXT")
        h.files["C:\\NOTES.TXT"] = sample
        # Populate ENTRY[0] for header filename display
        h.mem.write_u16(h.ram_base + 10, 0)  # S_SEL = 0
        _write_cstr(h.mem, sd_files.ENTRY_TABLE + 8, "NOTES.TXT")
        h.mem.write_u32(h.ram_base + 20, len(sample))  # S_VSIZE
        h.mem.write_u32(h.ram_base + 16, 0)            # S_VOFF

        # 1. HEX mode
        h.mem.write_u8(h.ram_base + 4, sd_files.VMODE_HEX)
        h.call("load_view_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_VIEW)
        self.assertEqual(h.mem.read_u16(h.ram_base + 14), len(sample))
        h.drawn.clear()
        h.call("render_pc")
        lines = [txt for txt, _, _, _ in h.drawn]
        self.assertEqual(lines[0], "[HEX] NOTES.TXT")
        self.assertEqual(lines[1], f"OFF 00000000  SIZE {len(sample)} B")
        self.assertEqual(lines[2], "0000: 48 65 6C 6C 6F 20 49 44 Hello ID")
        self.assertEqual(lines[3], "0008: 2D 35 32 21 0D 0A 4C 69 -52!..Li")

        # 2. TEXT mode
        h.mem.write_u8(h.ram_base + 4, sd_files.VMODE_TXT)
        h.call("load_view_pc")
        h.drawn.clear()
        h.call("render_pc")
        lines = [txt for txt, _, _, _ in h.drawn]
        self.assertEqual(lines[0], "[TXT] NOTES.TXT")
        self.assertEqual(lines[2], "Hello ID-52!")
        self.assertEqual(lines[3], "Line 2..")
        self.assertEqual(lines[4], "Third line")
        self.assertEqual(h.mem.read_u16(h.ram_base + 42), len(sample))  # S_VNEXT

    def test_do_delete_file_and_dir(self):
        h = SdFilesHarness()
        _write_cstr(h.mem, sd_files.CUR_PATH, "C:\\ID-52")
        h.mem.write_u16(h.ram_base + 10, 0)

        # Delete regular file -> unlink
        h.mem.write_u8(sd_files.ENTRY_TABLE, 0)
        _write_cstr(h.mem, sd_files.ENTRY_TABLE + 8, "OLD.BIN")
        h.call("del_pc")
        self.assertEqual(h.fs_calls[-1], ("unlink", ("C:\\ID-52\\OLD.BIN",)))
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_LOAD_DIR)

        # Delete directory -> rmdir (error case)
        h.mem.write_u8(sd_files.ENTRY_TABLE, 1)
        _write_cstr(h.mem, sd_files.ENTRY_TABLE + 8, "NONEMPTY")
        h.rmdir_rc = 0xFFFFB905
        h.call("del_pc")
        self.assertEqual(h.fs_calls[-1], ("rmdir", ("C:\\ID-52\\NONEMPTY",)))
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_ERR)
        self.assertEqual(h.mem.read_u8(h.ram_base + 5), sd_files.ERR_DELETE)

    def test_render_browser_del_confirm_and_error(self):
        h = SdFilesHarness()
        _write_cstr(h.mem, sd_files.CUR_PATH, "C:\\ID-52")
        h.dirents = [
            (2, "Dump", 0),
            (1, "README.TXT", 512),
        ]
        h.call("load_dir_pc")

        # ST_BROWSE render
        h.drawn.clear()
        h.call("render_pc")
        self.assertEqual(h.drawn[0][0], "SD: C:\\ID-52")
        self.assertEqual(h.drawn[1][0], "2 ITEMS   SEL 1/2")
        self.assertEqual(h.drawn[2], ("> Dump                           <DIR>", 36, sd_files.COL_YELLOW, sd_files.COL_SEL_BG))
        self.assertEqual(h.drawn[3], ("  README.TXT                     512 B", 55, sd_files.COL_WHITE, sd_files.COL_BG))

        # ST_DEL_CONFIRM render on selected dir
        h.mem.write_u8(h.ram_base + 0, sd_files.ST_DEL_CONFIRM)
        h.drawn.clear()
        h.call("render_pc")
        self.assertEqual(h.drawn[0][0], "DELETE DIRECTORY?")
        self.assertEqual(h.drawn[1][0], "Dump")
        self.assertEqual(h.drawn[3][0], "NOTE: DIRECTORY MUST BE EMPTY")

        # ST_ERR render
        h.mem.write_u8(h.ram_base + 0, sd_files.ST_ERR)
        h.mem.write_u8(h.ram_base + 5, sd_files.ERR_NO_SD)
        h.mem.write_u32(h.ram_base + 32, 0xFFFFB902)
        h.sd_mounted = 0
        h.drawn.clear()
        h.call("render_pc")
        self.assertEqual(h.drawn[1][0], "ERR: NO SD CARD DETECTED")
        self.assertEqual(h.drawn[2][0], "RC=FFFFB902  SD=00")

    def test_key_hook_navigation_viewer_delete_and_exit(self):
        h = SdFilesHarness()
        key_scan_base = h.p.g2048_key_ram + (0x4BE1F - 0x4BD67)
        key_prev_base = h.p.g2048_key_ram + (0x4BD73 - 0x4BD67)
        chain_exit = hub.BASE + h.p.g2048_key_hook + 6

        def press(row0: int = 0, row1: int = 0, row2: int = 0) -> str:
            """Invoke key_hook with given key matrix bits; return 'swallowed' or 'chained'."""
            h.mem.write_u8(key_scan_base + 0, row0)
            h.mem.write_u8(key_scan_base + 1, row1)
            h.mem.write_u8(key_scan_base + 2, row2)
            h.mem.write_u8(key_scan_base + 3, 0)
            cpu = RxCpu(h.mem)
            ret_addr = 0xFFE00004
            cpu.r[0] = 0x7F000
            # key_hook ends with popm(R6, R10) + rts when swallowing, so push 5 dummy regs + ret_addr
            cpu.r[0] -= 4
            h.mem.write_u32(cpu.r[0], ret_addr)
            cpu.r[0] -= 20
            cpu.pc = hub.BASE + h.info["key_hook_pc"]
            bl_va = hub.BASE + h.p.ss_backlight
            wake_va = hub.BASE + h.p.fn_89b03
            for _ in range(5000):
                if cpu.pc == ret_addr:
                    return "swallowed"
                if cpu.pc == chain_exit:
                    return "chained"
                if cpu.pc in (bl_va, wake_va):
                    cpu.pc = h.mem.read_u32(cpu.r[0])
                    cpu.r[0] += 4
                    continue
                cpu.step()
            raise AssertionError(f"key_hook did not finish (pc={cpu.pc:#x})")

        # 1. Trigger from App Hub screen (sid=274, menu_idx=1, ENT rising)
        h.mem.write_u16(h.p.ram_screen, 274)
        h.mem.write_u16(h.p.ram_menu_idx, 1)
        h.mem.write_u32(key_prev_base, 0)
        self.assertEqual(press(row1=1 << 1), "swallowed")  # ENT
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_LOAD_DIR)
        self.assertEqual(_read_cstr(h.mem, sd_files.CUR_PATH), "C:\\")

        # Release keys and load directory with 1 dir + 1 file (200 bytes)
        press()
        h.dirents = [(2, "ID-52", 0), (1, "DATA.BIN", 200)]
        h.call("load_dir_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_BROWSE)
        self.assertEqual(h.mem.read_u16(h.ram_base + 10), 0)

        # 2. [DOWN] moves selection to DATA.BIN (index 1)
        press(row1=1 << 0)
        press()
        self.assertEqual(h.mem.read_u16(h.ram_base + 10), 1)

        # 3. [ENT] opens DATA.BIN in viewer
        press(row1=1 << 1)
        press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_LOAD_VIEW)
        self.assertEqual(_read_cstr(h.mem, sd_files.TMP_PATH), "C:\\DATA.BIN")
        self.assertEqual(h.mem.read_u32(h.ram_base + 20), 200)

        # Simulate load_view completing -> ST_VIEW
        h.files["C:\\DATA.BIN"] = bytes(range(200))
        h.call("load_view_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_VIEW)

        # 4. [DOWN] in HEX mode advances offset by 88 bytes
        press(row1=1 << 0)
        press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_LOAD_VIEW)
        self.assertEqual(h.mem.read_u32(h.ram_base + 16), 88)
        h.call("load_view_pc")

        # 5. [MENU] toggles HEX -> TEXT mode
        press(row0=1 << 2)
        press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 4), sd_files.VMODE_TXT)
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_LOAD_VIEW)
        h.call("load_view_pc")

        # 6. [VFO] exits viewer back to browser
        press(row2=1 << 2)
        press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_BROWSE)

        # 7. [MENU] opens delete confirm, [VFO] cancels, [MENU]+[ENT] triggers ST_DO_DELETE
        press(row0=1 << 2)
        press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_DEL_CONFIRM)
        press(row2=1 << 2)
        press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_BROWSE)
        press(row0=1 << 2)
        press()
        press(row1=1 << 1)
        press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_DO_DELETE)

        # 8. Return to browse and [VFO] exits to ST_IDLE
        h.mem.write_u8(h.ram_base + 0, sd_files.ST_BROWSE)
        press(row2=1 << 2)
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_files.ST_IDLE)


if __name__ == "__main__":
    unittest.main()
