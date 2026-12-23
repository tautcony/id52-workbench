"""Unit and RxCpu execution tests for the ID-52E SD Card File Manager (SD_FILES.APP)."""

from __future__ import annotations

import unittest

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools._id52 import dat
from tools._id52.rxdis import RxDisassembler
from tools.analysis.paths import FIXTURES
from tools.apps import app_hub as hub
from tools.apps import sd_files, sd_loader
from tools.apps.sd_loader import format as app_fmt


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
    """RxCpu test harness running SD_FILES.APP from SRAM @ APP_LOAD_BASE via HostApiTable."""

    def __init__(self, version: int = 127) -> None:
        root = FIXTURES / str(version)
        stock_c1 = (root / "component1.bin").read_bytes()
        self.ctx = hub.BundleContext(bytearray(stock_c1), bytearray((root / "component4.bin").read_bytes()))
        rx = bytearray(dat.word_swap(stock_c1))
        data_va = hub.BASE + hub.DATA_POOL_START
        data_blob, self.loader_sym = sd_loader._build_data_blob(data_va)
        self.loader_ram = hub.RAM_STATE_START
        self.loader_info = sd_loader.install(
            rx,
            code_off=hub.CODE_POOL_START,
            data_va=data_va,
            sym=self.loader_sym,
            ram_base=self.loader_ram,
            profile=self.ctx.profile,
        )
        patched_c1 = bytearray(dat.word_swap(rx))
        patched_c1[hub.DATA_POOL_START : hub.DATA_POOL_START + len(data_blob)] = data_blob
        api_off = hub.DATA_POOL_START + self.loader_sym["host_api_rel"]
        sd_loader.populate_host_api_table(patched_c1, api_off, self.ctx.profile, self.loader_info)

        self.app_bytes, self.meta = sd_files.build_sd_files_app_with_info()
        self.hdr, self.payload, _ = app_fmt.unpack_sd_app(self.app_bytes)
        self.host_api = self.loader_sym["host_api"]
        self.bss_base = self.meta["bss_base"]
        self.cur_path = self.bss_base + sd_files.OFF_CUR_PATH
        self.tmp_path = self.bss_base + sd_files.OFF_TMP_PATH
        self.entry_table = self.bss_base + sd_files.OFF_ENTRY_TABLE
        self.line_buf = self.bss_base + sd_files.OFF_LINE_BUF

        self.mem = MemoryBus(bytes(patched_c1), b"")
        # Initialize loader managed handle tables (matches startup_clr on hardware)
        for i in range(app_fmt.MAX_OPEN_FILES):
            self.mem.write_u32(
                self.loader_ram + sd_loader.OFF_S_FILE_HANDLES + i * 4,
                app_fmt.FD_INVALID,
            )
        for i in range(app_fmt.MAX_OPEN_DIRS):
            self.mem.write_u32(
                self.loader_ram + sd_loader.OFF_S_DIR_HANDLES + i * 4,
                app_fmt.FD_INVALID,
            )
        for i, b in enumerate(self.payload):
            self.mem.write_u8(app_fmt.APP_LOAD_BASE + i, b)
        for i in range(self.hdr.bss_size):
            self.mem.write_u8(self.bss_base + i, 0)
        self.mem.write_u32(self.bss_base + sd_files.OFF_S_API, self.host_api)

        self.p = self.ctx.profile
        self.drawn: list[tuple[str, int, int, int]] = []
        self.fs_calls: list[tuple[str, tuple]] = []

        # Mock filesystem state
        self.sd_mounted = 4
        self.utc_offset_q = 0  # signed 15-min units (+32 = UTC+8)
        self.opendir_rc = 0
        self.dirents: list[tuple] = []  # (type, name, size[, mtime])
        self.media_info: tuple[str, int, int, int] | None = None  # (fs_type, clst_size, total_clst, free_clst)
        self.media_info_rc = 0
        self.files: dict[str, bytes] = {}
        self.unlink_rc = 0
        self.rmdir_rc = 0
        self._next_rc = 0
        self._file_pos = 0
        self._cur_file: bytes | None = None

    def _ret(self, cpu: RxCpu) -> None:
        cpu.pc = self.mem.read_u32(cpu.r[0])
        cpu.r[0] += 4

    def call_va(
        self,
        pc_va: int,
        *,
        r1: int = 0,
        r2: int = 0,
        r3: int = 0,
        r4: int = 0,
        max_steps: int = 250_000,
    ) -> RxCpu:
        self.mem.write_u8(self.p.ram_sd_state, self.sd_mounted)
        self.mem.write_u8(self.p.ram_utc_offset, self.utc_offset_q & 0xFF)
        cpu = RxCpu(self.mem)
        ret_addr = 0xFFE00004
        cpu.r[0] = 0x7F000
        cpu.r[1], cpu.r[2], cpu.r[3], cpu.r[4] = r1, r2, r3, r4
        cpu.r[0] -= 4
        self.mem.write_u32(cpu.r[0], ret_addr)
        cpu.pc = pc_va

        p = self.p
        text_va = hub.BASE + self.loader_info["text_pc"]
        fill_va = hub.BASE + self.loader_info["fill_pc"]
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
        media_info_va = hub.BASE + p.fn_fs_media_info_submit
        wait_va = hub.BASE + p.fn_fs_wait

        for _ in range(max_steps):
            pc = cpu.pc
            if pc == ret_addr:
                return cpu
            if pc == text_va:
                self.drawn.append((_read_cstr(self.mem, cpu.r[1]), cpu.r[2], cpu.r[3], cpu.r[4]))
                self._ret(cpu)
                continue
            if pc in (fill_va, blit_va, bl_va, wake_va):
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
                    ent = self.dirents[in_off]
                    dtype, name, size = ent[0], ent[1], ent[2]
                    mtime = ent[3] if len(ent) > 3 else 0
                    name_ptr = self.mem.read_u32(dirent_ptr + 0x08)
                    raw = name.encode("ascii")
                    for i, b in enumerate(raw):
                        self.mem.write_u8(name_ptr + i, b)
                    self.mem.write_u16(dirent_ptr + 0x0C, len(raw))
                    self.mem.write_u8(dirent_ptr + 0x0E, dtype)
                    self.mem.write_u32(dirent_ptr + 0x14, size)
                    self.mem.write_u32(dirent_ptr + 0x1C, mtime)
                    self.mem.write_u32(dirent_ptr + 0x30, in_off + 1)
                    self._next_rc = 0
                else:
                    self._next_rc = app_fmt.GRP_FS_EOF  # end of dir (0xFFFFB97E)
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
                attr_ptr = cpu.r[2]
                attr_bytes = bytes(self.mem.read_u8(attr_ptr + i) for i in range(64)) if attr_ptr else b""
                self.fs_calls.append(("rmdir", (path, attr_ptr, attr_bytes)))
                self._next_rc = self.rmdir_rc
                cpu.r[1] = 8
                self._ret(cpu)
                continue
            if pc == media_info_va:
                buf_ptr, cnt_ptr = cpu.r[2], cpu.r[3]
                self.fs_calls.append(("media_info", (cpu.r[1], buf_ptr, cnt_ptr)))
                if self.media_info is not None and self.media_info_rc == 0:
                    fs_type, clst_size, total_clst, free_clst = self.media_info
                    _write_cstr(self.mem, buf_ptr + sd_files.MI_OFF_FS_TYPE, fs_type)
                    self.mem.write_u32(buf_ptr + sd_files.MI_OFF_CLST_SIZE, clst_size)
                    self.mem.write_u32(buf_ptr + sd_files.MI_OFF_TOTAL_CLST, total_clst)
                    self.mem.write_u32(buf_ptr + sd_files.MI_OFF_FREE_CLST, free_clst)
                    self.mem.write_u32(cnt_ptr, 1)
                else:
                    self.mem.write_u32(cnt_ptr, 0)
                self._next_rc = self.media_info_rc
                cpu.r[1] = 9
                self._ret(cpu)
                continue
            if pc == wait_va:
                cpu.r[1] = self._next_rc
                self._ret(cpu)
                continue
            cpu.step()
        raise AssertionError(f"call {pc_va:#x} did not return within {max_steps} steps (pc={cpu.pc:#x})")

    def call(self, fn_key: str, **kwargs) -> RxCpu:
        return self.call_va(app_fmt.APP_LOAD_BASE + self.meta[fn_key], **kwargs)

    def on_enter(self) -> RxCpu:
        return self.call_va(app_fmt.APP_LOAD_BASE + self.hdr.off_on_enter, r1=self.host_api)

    def on_key(self, *, row0: int = 0, row1: int = 0, row2: int = 0) -> int:
        cpu = self.call_va(app_fmt.APP_LOAD_BASE + self.hdr.off_on_key, r1=row0, r2=row1, r3=row2)
        return cpu.r[1]

    def on_render(self) -> RxCpu:
        return self.call_va(app_fmt.APP_LOAD_BASE + self.hdr.off_on_render, r1=self.host_api)


class SdFilesTests(unittest.TestCase):
    def test_pack_and_disassembly_zero_unknown(self):
        h = SdFilesHarness()
        self.assertEqual(h.hdr.title, "SD_FILES")
        self.assertLessEqual(h.hdr.code_size + h.hdr.bss_size, app_fmt.APP_ARENA_SIZE)
        dis = RxDisassembler(h.mem)
        pc = app_fmt.APP_LOAD_BASE
        end = app_fmt.APP_LOAD_BASE + h.meta["code_len"]
        unknown = []
        while pc < end:
            txt, length = dis.disasm(pc)
            if "???" in txt or txt.startswith(".byte"):
                unknown.append((hex(pc), txt))
            pc += length
        self.assertEqual(unknown, [])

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
                h.mem.write_u8(h.line_buf + 8, 0)
                h.call("size_r8_pc", r1=h.line_buf, r2=size)
                self.assertEqual(_read_cstr(h.mem, h.line_buf), expected)

    def test_path_navigation_helpers(self):
        h = SdFilesHarness()
        # build_selected_path from root "C:\"
        _write_cstr(h.mem, h.cur_path, "C:\\")
        h.mem.write_u16(h.bss_base + sd_files.OFF_S_SEL, 0)
        _write_cstr(h.mem, h.entry_table + sd_files.ENTRY_NAME_OFF, "ID-52")
        h.call("build_path_pc")
        self.assertEqual(_read_cstr(h.mem, h.tmp_path), "C:\\ID-52")

        # build_selected_path from subdir "C:\ID-52"
        _write_cstr(h.mem, h.cur_path, "C:\\ID-52")
        _write_cstr(h.mem, h.entry_table + sd_files.ENTRY_NAME_OFF, "Dump")
        h.call("build_path_pc")
        self.assertEqual(_read_cstr(h.mem, h.tmp_path), "C:\\ID-52\\Dump")

        # go_parent_dir: C:\ID-52\Dump -> C:\ID-52 -> C:\ -> unchanged (0)
        _write_cstr(h.mem, h.cur_path, "C:\\ID-52\\Dump")
        cpu = h.call("parent_pc")
        self.assertEqual(cpu.r[1], 1)
        self.assertEqual(_read_cstr(h.mem, h.cur_path), "C:\\ID-52")

        cpu = h.call("parent_pc")
        self.assertEqual(cpu.r[1], 1)
        self.assertEqual(_read_cstr(h.mem, h.cur_path), "C:\\")

        cpu = h.call("parent_pc")
        self.assertEqual(cpu.r[1], 0)
        self.assertEqual(_read_cstr(h.mem, h.cur_path), "C:\\")

    def test_load_dir_lfn_skip_dots_and_partition_dirs_first(self):
        h = SdFilesHarness()
        _write_cstr(h.mem, h.cur_path, "C:\\")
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

        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_BROWSE)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_COUNT), 4)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_DIR_CNT), 2)

        entries = []
        for i in range(4):
            base = h.entry_table + i * sd_files.ENTRY_STRIDE
            entries.append((
                h.mem.read_u8(base),
                _read_cstr(h.mem, base + sd_files.ENTRY_NAME_OFF),
                h.mem.read_u32(base + 4),
            ))
        # First 2 entries must be directories, next 2 regular files with LFN preserved
        self.assertEqual([e[0] for e in entries], [1, 1, 0, 0])
        self.assertEqual({e[1] for e in entries[:2]}, {"LongFolderName", "ID-52"})
        self.assertEqual({(e[1], e[2]) for e in entries[2:]}, {("README.TXT", 42), ("backup_2026.bin", 65536)})

    def test_load_dir_no_sd_error(self):
        h = SdFilesHarness()
        _write_cstr(h.mem, h.cur_path, "C:\\")
        h.sd_mounted = 0
        h.opendir_rc = 0xFFFFB902
        h.call("load_dir_pc")
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_ERR)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_ERR_KIND), sd_files.ERR_NO_SD)

    def test_load_view_and_render_hex_and_text(self):
        h = SdFilesHarness()
        sample = b"Hello ID-52!\r\nLine 2\x00\xFF\nThird line"
        _write_cstr(h.mem, h.tmp_path, "C:\\NOTES.TXT")
        h.files["C:\\NOTES.TXT"] = sample
        # Populate ENTRY[0] for header filename display
        h.mem.write_u16(h.bss_base + sd_files.OFF_S_SEL, 0)
        _write_cstr(h.mem, h.entry_table + sd_files.ENTRY_NAME_OFF, "NOTES.TXT")
        h.mem.write_u32(h.bss_base + sd_files.OFF_S_VSIZE, len(sample))
        h.mem.write_u32(h.bss_base + sd_files.OFF_S_VMTIME, 1766231520)  # 2025-12-20 11:52 UTC
        h.mem.write_u32(h.bss_base + sd_files.OFF_S_VOFF, 0)

        # 1. HEX mode (14 rows x 10 bytes/row, 24-bit offset)
        h.mem.write_u8(h.bss_base + sd_files.OFF_S_VMODE, sd_files.VMODE_HEX)
        h.call("load_view_pc")
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_VIEW)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_VLEN), len(sample))
        h.drawn.clear()
        h.on_render()
        lines = [txt for txt, _, _, _ in h.drawn]
        self.assertEqual(lines[0], "[HEX] NOTES.TXT")
        self.assertEqual(lines[1], f"OFF 00000000 / {len(sample)}B  25-12-20 11:52")
        self.assertEqual(lines[2], "000000: 48 65 6C 6C 6F 20 49 44 2D 35 Hello ID-5")
        self.assertEqual(lines[3], "00000A: 32 21 0D 0A 4C 69 6E 65 20 32 2!..Line 2")

        # 2. TEXT mode
        h.mem.write_u8(h.bss_base + sd_files.OFF_S_VMODE, sd_files.VMODE_TXT)
        h.call("load_view_pc")
        h.drawn.clear()
        h.on_render()
        lines = [txt for txt, _, _, _ in h.drawn]
        self.assertEqual(lines[0], "[TXT] NOTES.TXT")
        self.assertEqual(lines[2], "Hello ID-52!")
        self.assertEqual(lines[3], "Line 2..")
        self.assertEqual(lines[4], "Third line")
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_VNEXT), len(sample))

    def test_do_delete_file_and_dir(self):
        h = SdFilesHarness()
        _write_cstr(h.mem, h.cur_path, "C:\\ID-52")
        h.mem.write_u16(h.bss_base + sd_files.OFF_S_SEL, 0)

        # Delete regular file -> unlink
        h.mem.write_u8(h.entry_table, 0)
        _write_cstr(h.mem, h.entry_table + sd_files.ENTRY_NAME_OFF, "OLD.BIN")
        h.call("del_pc")
        self.assertEqual(h.fs_calls[-1], ("unlink", ("C:\\ID-52\\OLD.BIN",)))
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_LOAD_DIR)

        # Delete directory -> rmdir (error case; must pass non-NULL zeroed 64-byte attr buf in R2)
        h.mem.write_u8(h.entry_table, 1)
        _write_cstr(h.mem, h.entry_table + sd_files.ENTRY_NAME_OFF, "NONEMPTY")
        # Pre-fill FS_ATTR_BUF with non-zero bytes to prove do_delete zeroes it
        attr_buf = h.bss_base + sd_files.OFF_FS_ATTR_BUF
        for i in range(64):
            h.mem.write_u8(attr_buf + i, 0xAA)
        h.rmdir_rc = 0xFFFFB97D
        h.call("del_pc")
        op, args = h.fs_calls[-1]
        self.assertEqual(op, "rmdir")
        self.assertEqual(args[0], "C:\\ID-52\\NONEMPTY")
        self.assertEqual(args[1], attr_buf)
        self.assertEqual(args[2], b"\x00" * 64)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_ERR)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_ERR_KIND), sd_files.ERR_DELETE)

        # Verify sd_loader wrap_fs_rmdir NULL-guards R2=0 for ABI callers
        rmdir_api = h.mem.read_u32(h.host_api + app_fmt.API_FN_FS_RMDIR)
        _write_cstr(h.mem, h.tmp_path, "C:\\EMPTY")
        h.rmdir_rc = 0
        cpu = h.call_va(rmdir_api, r1=h.tmp_path, r2=0)
        self.assertEqual(cpu.r[1], 0)
        op, args = h.fs_calls[-1]
        self.assertEqual(op, "rmdir")
        self.assertEqual(args[0], "C:\\EMPTY")
        self.assertNotEqual(args[1], 0)
        self.assertEqual(args[2], b"\x00" * 64)

    def test_render_browser_del_confirm_and_error(self):
        h = SdFilesHarness()
        _write_cstr(h.mem, h.cur_path, "C:\\ID-52")
        h.utc_offset_q = 32  # UTC+8
        h.media_info = ("fat32", 32768, 976562, 488281)  # ~14.9G / 29.8G
        h.dirents = [
            (2, "Dump", 0, 1766231520),       # 2025-12-20 19:52 UTC+8
            (1, "README.TXT", 512, 0),
        ]
        h.call("load_dir_pc")

        # ST_BROWSE render (50 chars/line with mtime & SD status sub-header)
        h.drawn.clear()
        h.on_render()
        self.assertEqual(h.drawn[0][0], "SD: C:\\ID-52")
        self.assertTrue(h.drawn[1][0].startswith("FAT32 "))
        self.assertIn("2 ITM 1/2", h.drawn[1][0])
        self.assertEqual(
            h.drawn[2],
            ("> Dump                     25-12-20 19:52    <DIR>", 34, sd_files.COL_YELLOW, sd_files.COL_SEL_BG),
        )
        self.assertEqual(
            h.drawn[3],
            ("  README.TXT               --/--/-- --:--    512 B", 50, sd_files.COL_WHITE, sd_files.COL_BG),
        )

        # ST_DEL_CONFIRM render on selected dir
        h.mem.write_u8(h.bss_base + sd_files.OFF_S_STATE, sd_files.ST_DEL_CONFIRM)
        h.drawn.clear()
        h.on_render()
        self.assertEqual(h.drawn[0][0], "DELETE DIRECTORY?")
        self.assertEqual(h.drawn[1][0], "Dump")
        self.assertEqual(h.drawn[3][0], "NOTE: DIRECTORY MUST BE EMPTY")

        # ST_ERR render
        h.mem.write_u8(h.bss_base + sd_files.OFF_S_STATE, sd_files.ST_ERR)
        h.mem.write_u8(h.bss_base + sd_files.OFF_S_ERR_KIND, sd_files.ERR_NO_SD)
        h.mem.write_u32(h.bss_base + sd_files.OFF_S_RC, 0xFFFFB902)
        h.sd_mounted = 0
        h.drawn.clear()
        h.on_render()
        self.assertEqual(h.drawn[1][0], "ERR: NO SD CARD DETECTED")
        self.assertEqual(h.drawn[2][0], "RC=FFFFB902  SD=00")

    def test_on_key_navigation_viewer_delete_and_exit(self):
        h = SdFilesHarness()
        h.dirents = [(2, "ID-52", 0), (1, "DATA.BIN", 200)]
        h.files["C:\\DATA.BIN"] = bytes(range(200))

        # 1. on_enter sets ST_LOAD_DIR + "C:\"
        h.on_enter()
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_LOAD_DIR)
        self.assertEqual(_read_cstr(h.mem, h.cur_path), "C:\\")

        # First on_render executes load_dir -> ST_BROWSE
        h.on_render()
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_BROWSE)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_SEL), 0)

        # 2. [DOWN] moves selection to DATA.BIN (index 1)
        self.assertEqual(h.on_key(row1=1 << 0), 1)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_SEL), 1)

        # 3. [ENT] opens DATA.BIN in viewer
        self.assertEqual(h.on_key(row1=1 << 1), 1)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_LOAD_VIEW)
        self.assertEqual(_read_cstr(h.mem, h.tmp_path), "C:\\DATA.BIN")
        self.assertEqual(h.mem.read_u32(h.bss_base + sd_files.OFF_S_VSIZE), 200)

        h.on_render()
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_VIEW)

        # 4. [DOWN] in HEX mode advances offset by 140 bytes (14 rows x 10 B/row)
        self.assertEqual(h.on_key(row1=1 << 0), 1)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_LOAD_VIEW)
        self.assertEqual(h.mem.read_u32(h.bss_base + sd_files.OFF_S_VOFF), sd_files.VIEW_PAGE_HEX)
        h.on_render()

        # 5. [MENU] toggles HEX -> TEXT mode
        self.assertEqual(h.on_key(row0=1 << 2), 1)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_VMODE), sd_files.VMODE_TXT)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_LOAD_VIEW)
        h.on_render()

        # 6. [VFO] exits viewer back to browser
        self.assertEqual(h.on_key(row2=1 << 2), 1)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_BROWSE)

        # 7. [MENU] opens delete confirm, [VFO] cancels, [MENU]+[ENT] triggers ST_DO_DELETE
        self.assertEqual(h.on_key(row0=1 << 2), 1)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_DEL_CONFIRM)
        self.assertEqual(h.on_key(row2=1 << 2), 1)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_BROWSE)
        self.assertEqual(h.on_key(row0=1 << 2), 1)
        self.assertEqual(h.on_key(row1=1 << 1), 1)
        self.assertEqual(h.mem.read_u8(h.bss_base + sd_files.OFF_S_STATE), sd_files.ST_DO_DELETE)

        # 8. Return to browse at root "C:\" and [VFO] returns 2 (exit to SD App Loader)
        h.mem.write_u8(h.bss_base + sd_files.OFF_S_STATE, sd_files.ST_BROWSE)
        self.assertEqual(h.on_key(row2=1 << 2), 2)
        # 9. Verify managed FS wrapper left zero open handles and zero in-flight ops
        self.assertEqual(h.mem.read_u8(h.loader_ram + sd_loader.OFF_S_ACTIVE_FILES), 0)
        self.assertEqual(h.mem.read_u8(h.loader_ram + sd_loader.OFF_S_ACTIVE_DIRS), 0)
        self.assertEqual(h.mem.read_u8(h.loader_ram + sd_loader.OFF_S_INFLIGHT), 0)

    def test_dir_back_restores_cursor_and_scroll(self):
        h = SdFilesHarness()
        root_entries = [(2, f"DIR{i:02d}", 0) for i in range(20)]
        sub_entries = [(2, f"SUB{i}", 0) for i in range(5)]
        leaf_entries = [(1, "LEAF.TXT", 12)]

        # 1. Enter root C:\ with 20 directories, scroll to DIR16 (sel=16, top=3 with 14 visible rows)
        h.dirents = root_entries
        h.on_enter()
        h.on_render()
        for _ in range(16):
            self.assertEqual(h.on_key(row1=1 << 0), 1)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_SEL), 16)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_TOP), 3)

        # 2. Enter C:\DIR16 via [ENT]; cursor resets to (0, 0) and depth becomes 1
        h.dirents = sub_entries
        self.assertEqual(h.on_key(row1=1 << 1), 1)
        self.assertEqual(_read_cstr(h.mem, h.cur_path), "C:\\DIR16")
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_DEPTH), 1)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_SEL), 0)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_TOP), 0)
        h.on_render()

        # 3. Move to SUB2 (sel=2, top=0) and enter C:\DIR16\SUB2 via [RIGHT]
        for _ in range(2):
            self.assertEqual(h.on_key(row1=1 << 0), 1)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_SEL), 2)
        h.dirents = leaf_entries
        self.assertEqual(h.on_key(row2=1 << 1), 1)
        self.assertEqual(_read_cstr(h.mem, h.cur_path), "C:\\DIR16\\SUB2")
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_DEPTH), 2)
        h.on_render()

        # 4. [LEFT] returns to C:\DIR16 and restores (sel=2, top=0)
        h.dirents = sub_entries
        self.assertEqual(h.on_key(row0=1 << 1), 1)
        self.assertEqual(_read_cstr(h.mem, h.cur_path), "C:\\DIR16")
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_DEPTH), 1)
        h.on_render()
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_SEL), 2)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_TOP), 0)

        # 5. [LEFT] returns to C:\ and restores scrolled (sel=16, top=3)
        h.dirents = root_entries
        self.assertEqual(h.on_key(row0=1 << 1), 1)
        self.assertEqual(_read_cstr(h.mem, h.cur_path), "C:\\")
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_DEPTH), 0)
        h.on_render()
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_SEL), 16)
        self.assertEqual(h.mem.read_u16(h.bss_base + sd_files.OFF_S_TOP), 3)


if __name__ == "__main__":
    unittest.main()
