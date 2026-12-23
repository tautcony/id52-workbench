"""Unit and RxCpu execution tests for the ID-52E microSD Dynamic App Loader (frozen ABI v1)."""

from __future__ import annotations

import tempfile
import unittest
import zlib
from collections.abc import Callable
from pathlib import Path
from struct import pack_into, unpack_from

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools._id52 import dat
from tools._id52.rxdis import RxDisassembler
from tools.analysis.paths import FIXTURES
from tools.apps import app_hub as hub
from tools.apps import fw_resolve, sd_files, sd_loader, storage_dump
from tools.apps.rx_asm import R0, R1, R2, R3, R4, R5, R6, R7, R14, RxAsm, disp, ind
from tools.apps.sd_loader import abi_spec, demo_app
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


def _build_mini_app(
    *,
    title: str = "MINI",
    bss_size: int = 16,
    required_caps: int = app_fmt.CAP_CORE_UI,
    emit_enter=None,
    emit_key=None,
    emit_render=None,
    emit_exit=None,
) -> tuple[bytes, dict[str, int]]:
    """Build a small frozen ABI v1 RX71M RAM app for lifecycle/cleanup testing."""
    buf = bytearray(0x600)
    c = RxAsm(buf, 0)

    c.label("on_enter")
    off_enter = c.pc
    if emit_enter is not None:
        emit_enter(c)
    else:
        c.mov_l(0, R1)
        c.rts()

    c.label("on_key")
    off_key = c.pc
    if emit_key is not None:
        emit_key(c)
    else:
        # [VFO] (row2 bit 2) -> exit (2), else 0
        c.btst(2, R3)
        c.beq("mk_none")
        c.mov_l(2, R1)
        c.rts()
        c.label("mk_none")
        c.mov_l(0, R1)
        c.rts()

    c.label("on_render")
    off_render = c.pc
    if emit_render is not None:
        emit_render(c)
    else:
        c.rts()

    c.label("on_exit")
    off_exit = c.pc
    if emit_exit is not None:
        emit_exit(c)
    else:
        c.rts()

    c.finish()
    code_len = c.pc
    while c.pc & 3:
        buf[c.pc] = 0
        c.pc += 1
    code_size = c.pc
    app_bytes = app_fmt.pack_sd_app(
        title=title,
        rx_code=bytes(buf[:code_size]),
        off_on_enter=off_enter,
        off_on_key=off_key,
        off_on_render=off_render,
        off_on_exit=off_exit,
        bss_size=bss_size,
        required_caps=required_caps,
    )
    return app_bytes, {
        "code_len": code_len,
        "code_size": code_size,
        "bss_va": app_fmt.APP_LOAD_BASE + code_size,
        "off_on_enter": off_enter,
        "off_on_key": off_key,
        "off_on_render": off_render,
        "off_on_exit": off_exit,
    }


class SdLoaderHarness:
    """RxCpu test harness for sd_loader with mocked GRP_FS, LCD, EEPROM, and SPI."""

    def __init__(self, version: int = 127) -> None:
        root = FIXTURES / str(version)
        stock_c1 = (root / "component1.bin").read_bytes()
        self.ctx = hub.BundleContext(bytearray(stock_c1), bytearray((root / "component4.bin").read_bytes()))
        rx = bytearray(dat.word_swap(stock_c1))
        data_va = hub.BASE + hub.DATA_POOL_START
        data_blob, self.sym = sd_loader._build_data_blob(data_va)
        self.ram_base = hub.RAM_STATE_START
        self.launch_sid = self.ctx.profile.scr_count + hub.EXTRA_SCREEN_SLOTS - 1
        self.info = sd_loader.install(
            rx,
            launch_sid=self.launch_sid,
            code_off=hub.CODE_POOL_START,
            data_va=data_va,
            sym=self.sym,
            ram_base=self.ram_base,
            profile=self.ctx.profile,
        )
        patched_c1 = bytearray(dat.word_swap(rx))
        patched_c1[hub.DATA_POOL_START : hub.DATA_POOL_START + len(data_blob)] = data_blob
        # Populate frozen HostApiTable v1 (all 34 slots)
        p = self.ctx.profile
        api_off = hub.DATA_POOL_START + self.sym["host_api_rel"]
        sd_loader.populate_host_api_table(patched_c1, api_off, p, self.info)

        self.patched_c1 = bytes(patched_c1)
        self.mem = MemoryBus(self.patched_c1, b"")
        self.p = p
        self._init_handle_tables()

        self.drawn: list[tuple[str, int, int, int]] = []
        self.fs_calls: list[tuple[str, tuple]] = []
        self.spi_calls: list[str] = []
        self.wake_count = 0
        self.on_render_hook: Callable[[SdLoaderHarness], None] | None = None

        # Mock filesystem state
        self.sd_mounted = 4
        self.opendir_rc = 0
        self.readdir_error_rc: int | None = None
        self.dirents: list[tuple[int, str, int]] = []
        self.files: dict[str, bytes] = {}
        self.written_files: dict[str, bytearray] = {}
        self._next_rc = 0
        self._next_fd = 0x200
        self._next_dir_fd = 0x100
        self._open_files: dict[int, tuple[str, int]] = {}  # fd -> (path, pos)
        self._open_dirs: set[int] = set()

    def _init_handle_tables(self) -> None:
        for i in range(app_fmt.MAX_OPEN_FILES):
            self.mem.write_u32(
                self.ram_base + sd_loader.OFF_S_FILE_HANDLES + i * 4,
                app_fmt.FD_INVALID,
            )
        for i in range(app_fmt.MAX_OPEN_DIRS):
            self.mem.write_u32(
                self.ram_base + sd_loader.OFF_S_DIR_HANDLES + i * 4,
                app_fmt.FD_INVALID,
            )

    def _ret(self, cpu: RxCpu) -> None:
        cpu.pc = self.mem.read_u32(cpu.r[0])
        cpu.r[0] += 4

    def _handle_stubs(self, cpu: RxCpu) -> bool:
        pc = cpu.pc
        p = self.p
        text_va = hub.BASE + self.info["text_pc"]
        blit_va = hub.BASE + p.fn_11023d
        fill_lcd_va = hub.BASE + p.fn_111cb9
        bl_va = hub.BASE + p.ss_backlight
        wake_va = hub.BASE + p.fn_89b03
        lcd_lock_va = hub.BASE + p.fn_12d808
        opendir_va = hub.BASE + p.fn_fs_opendir_submit
        readdir_va = hub.BASE + p.fn_fs_readdir_submit
        closedir_va = hub.BASE + p.fn_fs_closedir_submit
        open_va = hub.BASE + p.fn_fs_open_submit
        read_va = hub.BASE + p.fn_fs_read_submit
        write_va = hub.BASE + p.fn_fs_write_submit
        lseek_va = hub.BASE + p.fn_fs_lseek_submit
        close_va = hub.BASE + p.fn_fs_close
        mkdir_va = hub.BASE + p.fn_fs_mkdir_submit
        rmdir_va = hub.BASE + p.fn_fs_rmdir_submit
        unlink_va = hub.BASE + p.fn_fs_unlink_submit
        media_info_va = hub.BASE + p.fn_fs_media_info_submit
        wait_va = hub.BASE + p.fn_fs_wait
        eeprom_va = hub.BASE + p.fn_eeprom_read
        spi_init_va = hub.BASE + p.fn_spi_init
        spi_reset_va = hub.BASE + p.fn_spi_reset
        spi_read_va = hub.BASE + p.fn_spi_read
        spi_pin_a_va = hub.BASE + p.fn_spi_pin_a
        spi_pin_b_va = hub.BASE + p.fn_spi_pin_b

        if pc == text_va:
            self.drawn.append((_read_cstr(self.mem, cpu.r[1]), cpu.r[2], cpu.r[3], cpu.r[4]))
            self._ret(cpu)
            return True
        if pc == wake_va:
            self.wake_count += 1
            self._ret(cpu)
            return True
        if pc in (blit_va, fill_lcd_va, bl_va, lcd_lock_va):
            self._ret(cpu)
            return True
        if pc == opendir_va:
            path = _read_cstr(self.mem, cpu.r[1])
            self.fs_calls.append(("opendir", (path,)))
            if self.opendir_rc == 0:
                self._next_dir_fd += 1
                fd = self._next_dir_fd
                self._open_dirs.add(fd)
                self.mem.write_u32(cpu.r[2], fd)
            self._next_rc = self.opendir_rc
            cpu.r[1] = 1
            self._ret(cpu)
            return True
        if pc == readdir_va:
            dirent_ptr = cpu.r[2]
            in_off = self.mem.read_u32(dirent_ptr + 0x2C)
            if self.readdir_error_rc is not None:
                self._next_rc = self.readdir_error_rc
            elif in_off < len(self.dirents):
                dtype, name, size = self.dirents[in_off]
                name_ptr = self.mem.read_u32(dirent_ptr + 0x08)
                cap = self.mem.read_u16(dirent_ptr + 0x0C)
                raw = name.encode("ascii")
                copy_len = min(len(raw), cap) if cap else len(raw)
                for i in range(copy_len):
                    self.mem.write_u8(name_ptr + i, raw[i])
                self.mem.write_u16(dirent_ptr + 0x0C, copy_len)
                self.mem.write_u8(dirent_ptr + 0x0E, dtype)
                self.mem.write_u32(dirent_ptr + 0x14, size)
                self.mem.write_u32(dirent_ptr + 0x30, in_off + 1)
                self._next_rc = 0
            else:
                self._next_rc = app_fmt.GRP_FS_EOF
            cpu.r[1] = 2
            self._ret(cpu)
            return True
        if pc == closedir_va:
            fd = cpu.r[1]
            self.fs_calls.append(("closedir", (fd,)))
            self._open_dirs.discard(fd)
            self._next_rc = 0
            cpu.r[1] = 3
            self._ret(cpu)
            return True
        if pc == open_va:
            path = _read_cstr(self.mem, cpu.r[1])
            mode = cpu.r[2]
            self.fs_calls.append(("open", (path, mode)))
            if mode != 0 or path in self.files:
                if mode != 0 and path not in self.files:
                    self.written_files[path] = bytearray()
                self._next_fd += 1
                fd = self._next_fd
                self._open_files[fd] = (path, 0)
                self.mem.write_u32(cpu.r[3], fd)
                self._next_rc = 0
            else:
                self._next_rc = 0xFFFFB901
            cpu.r[1] = 4
            self._ret(cpu)
            return True
        if pc == lseek_va:
            fd, off, _, out_ptr = cpu.r[1], cpu.r[2], cpu.r[3], cpu.r[4]
            if fd in self._open_files:
                path, _ = self._open_files[fd]
                self._open_files[fd] = (path, off)
                self.mem.write_u32(out_ptr, off)
                self._next_rc = 0
            else:
                self._next_rc = 0xFFFFB901
            cpu.r[1] = 5
            self._ret(cpu)
            return True
        if pc == read_va:
            fd, buf_ptr, req_len, out_ptr = cpu.r[1], cpu.r[2], cpu.r[3], cpu.r[4]
            path, pos = self._open_files.get(fd, ("", 0))
            data = self.files.get(path, b"")
            chunk = data[pos : pos + req_len]
            for i, b in enumerate(chunk):
                self.mem.write_u8(buf_ptr + i, b)
            self._open_files[fd] = (path, pos + len(chunk))
            self.mem.write_u32(out_ptr, len(chunk))
            self._next_rc = 0
            cpu.r[1] = 6
            self._ret(cpu)
            return True
        if pc == write_va:
            fd, buf_ptr, req_len, out_ptr = cpu.r[1], cpu.r[2], cpu.r[3], cpu.r[4]
            path, pos = self._open_files.get(fd, ("", 0))
            chunk = bytes(self.mem.read_u8(buf_ptr + i) for i in range(req_len))
            self.written_files.setdefault(path, bytearray()).extend(chunk)
            self._open_files[fd] = (path, pos + req_len)
            self.mem.write_u32(out_ptr, req_len)
            self._next_rc = 0
            cpu.r[1] = 7
            self._ret(cpu)
            return True
        if pc == close_va:
            fd = cpu.r[1]
            self.fs_calls.append(("close", (fd,)))
            self._open_files.pop(fd, None)
            cpu.r[1] = 0
            self._ret(cpu)
            return True
        if pc in (mkdir_va, rmdir_va, unlink_va):
            self._next_rc = 0
            cpu.r[1] = 8
            self._ret(cpu)
            return True
        if pc == media_info_va:
            self.mem.write_u32(cpu.r[3], 0)
            self._next_rc = 0
            cpu.r[1] = 9
            self._ret(cpu)
            return True
        if pc == wait_va:
            cpu.r[1] = self._next_rc
            self._ret(cpu)
            return True
        if pc == eeprom_va:
            dst, length = cpu.r[2], cpu.r[3]
            for i in range(length):
                self.mem.write_u8(dst + i, 0x5A)
            cpu.r[1] = 0
            self._ret(cpu)
            return True
        if pc == spi_init_va:
            self.spi_calls.append("spi_init")
            self._ret(cpu)
            return True
        if pc == spi_reset_va:
            self.spi_calls.append("spi_reset")
            self._ret(cpu)
            return True
        if pc == spi_read_va:
            self.spi_calls.append("spi_read")
            length, dst = cpu.r[2], cpu.r[3]
            for i in range(length):
                self.mem.write_u8(dst + i, 0xA5)
            cpu.r[1] = 0
            self._ret(cpu)
            return True
        if pc == spi_pin_a_va:
            self.spi_calls.append("spi_pin_a")
            self._ret(cpu)
            return True
        if pc == spi_pin_b_va:
            self.spi_calls.append("spi_pin_b")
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

    def run_lcd_cmp(self, *, max_steps: int = 10_000) -> int:
        """Execute lcd_cmp_hook; returns 1 if dirty, 0 if chained to stock."""
        cpu = RxCpu(self.mem)
        ret_addr = 0xFFE00004
        chain_exit = hub.BASE + self.p.ss_lcd_cmp_target
        cpu.r[0] = 0x7F000
        cpu.r[0] -= 4
        self.mem.write_u32(cpu.r[0], ret_addr)
        cpu.pc = hub.BASE + self.info["lcd_cmp_pc"]
        for _ in range(max_steps):
            if cpu.pc == ret_addr:
                return cpu.r[1]
            if cpu.pc == chain_exit:
                return 0
            cpu.step()
        raise AssertionError(f"lcd_cmp_hook did not finish (pc={cpu.pc:#x})")

    def run_frame(self, *, max_steps: int = 800_000) -> str:
        """Execute lcd_draw_hook until fn_12b91b (handled) or stock chain."""
        self.mem.write_u8(self.p.ram_sd_state, self.sd_mounted)
        cpu = RxCpu(self.mem)
        cpu.r[0] = 0x7F000
        cpu.pc = hub.BASE + self.info["lcd_draw_pc"]
        done_va = hub.BASE + self.p.fn_12b91b
        chain_va = hub.BASE + self.p.ss_lcd_draw + 6
        app_render_va = self.mem.read_u32(self.ram_base + sd_loader.OFF_S_APP_RENDER)
        hook_fired = False
        for _ in range(max_steps):
            if cpu.pc == done_va:
                return "drawn"
            if cpu.pc == chain_va:
                return "chained"
            if (
                not hook_fired
                and self.on_render_hook is not None
                and app_render_va != 0
                and cpu.pc == app_render_va
            ):
                hook_fired = True
                self.on_render_hook(self)
            if self._handle_stubs(cpu):
                continue
            cpu.step()
        raise AssertionError(f"lcd_draw_hook did not finish (pc={cpu.pc:#x})")

    def press(self, row0: int = 0, row1: int = 0, row2: int = 0, *, max_steps: int = 80_000) -> str:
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
    def test_frozen_abi_layout_snapshot(self):
        """Independent baseline preventing accidental ABI drift in abi_spec.py."""
        self.assertEqual(abi_spec.APP_MAGIC, b"ID52SD1\x00")
        self.assertEqual(abi_spec.DEV_APP_MAGIC, b"ID52APP\x00")
        self.assertEqual(abi_spec.APP_ABI_MAJOR, 1)
        self.assertEqual(abi_spec.APP_HEADER_SIZE, 80)
        self.assertEqual(abi_spec.APP_CRC_PREFIX_SIZE, 76)

        expected_hdr = {
            "magic": 0x00,
            "abi_major": 0x08,
            "header_size": 0x0A,
            "flags": 0x0C,
            "min_api_size": 0x0E,
            "required_caps": 0x10,
            "code_size": 0x14,
            "bss_size": 0x18,
            "off_on_enter": 0x1C,
            "off_on_key": 0x20,
            "off_on_render": 0x24,
            "off_on_exit": 0x28,
            "asset_offset": 0x2C,
            "asset_size": 0x30,
            "asset_crc32": 0x34,
            "title": 0x38,
            "app_ver": 0x48,
            "crc32": 0x4C,
        }
        self.assertEqual(abi_spec.HEADER_OFFSETS, expected_hdr)

        expected_api = {
            "API_ABI_MAJOR": 0x00,
            "API_SIZE": 0x04,
            "API_CAPS": 0x08,
            "API_LOADER_VERSION": 0x0C,
            "API_LOAD_BASE": 0x10,
            "API_ARENA_SIZE": 0x14,
            "API_THEME_ADDR": 0x18,
            "API_LCD_BUF_ADDR": 0x1C,
            "API_SD_STATE_ADDR": 0x20,
            "API_FN_LCD_BLIT": 0x24,
            "API_FN_LCD_FILL": 0x28,
            "API_FN_LCD_REFRESH": 0x2C,
            "API_FN_BACKLIGHT": 0x30,
            "API_FN_DRAW_TEXT": 0x34,
            "API_FN_FILL_STRIP": 0x38,
            "API_FN_BLIT_STRIP": 0x3C,
            "API_FN_REQUEST_TICK": 0x40,
            "API_FN_FS_OPEN": 0x44,
            "API_FN_FS_READ": 0x48,
            "API_FN_FS_WRITE": 0x4C,
            "API_FN_FS_LSEEK": 0x50,
            "API_FN_FS_CLOSE": 0x54,
            "API_FN_FS_MKDIR": 0x58,
            "API_FN_FS_RMDIR": 0x5C,
            "API_FN_FS_OPENDIR": 0x60,
            "API_FN_FS_READDIR": 0x64,
            "API_FN_FS_CLOSEDIR": 0x68,
            "API_FN_FS_UNLINK": 0x6C,
            "API_FN_EEPROM_READ": 0x70,
            "API_FN_SPI_INIT": 0x74,
            "API_FN_SPI_RESET": 0x78,
            "API_FN_SPI_READ": 0x7C,
            "API_FN_SPI_PIN_A": 0x80,
            "API_FN_SPI_PIN_B": 0x84,
            "API_FN_FS_MEDIA_INFO": 0x88,
            "API_FN_FS_STAT": 0x8C,
            "API_FN_FS_RENAME": 0x90,
            "API_FN_FS_SETATTR": 0x94,
            "API_FN_FS_SYNC": 0x98,
            "API_UTC_OFFSET_ADDR": 0x9C,
        }
        self.assertEqual(abi_spec.HOST_API_OFFSETS, expected_api)
        self.assertEqual(abi_spec.HOST_API_COUNT, 40)
        self.assertEqual(abi_spec.HOST_API_SIZE, 0xA0)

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
        self.assertEqual(hdr.abi_major, app_fmt.APP_ABI_MAJOR)
        self.assertEqual(hdr.header_size, app_fmt.APP_HEADER_SIZE)
        self.assertEqual(hdr.flags, app_fmt.APP_FLAG_PRESWAPPED)
        self.assertEqual(hdr.required_caps, app_fmt.CAP_CORE_UI)
        self.assertEqual(hdr.title, "Hello RAM App")
        self.assertEqual(hdr.app_ver, demo_app.APP_VER)
        self.assertEqual(app_fmt.format_app_ver(hdr.app_ver), "v1.0.0")
        self.assertEqual(hdr.off_on_enter, meta["off_on_enter"])
        self.assertEqual(hdr.off_on_key, meta["off_on_key"])
        self.assertEqual(hdr.off_on_render, meta["off_on_render"])
        self.assertEqual(hdr.off_on_exit, meta["off_on_exit"])
        self.assertEqual(hdr.bss_size, demo_app.DEMO_BSS_SIZE)
        self.assertEqual(len(payload), hdr.code_size)
        self.assertEqual(len(app_bytes), app_fmt.APP_HEADER_SIZE + hdr.code_size)

        # Trailing assets declared with offset + size + CRC32
        with_assets = app_fmt.pack_sd_app(
            title="WithAssets",
            rx_code=b"\x02\x00\x00\x00",
            off_on_enter=0,
            off_on_key=0,
            off_on_render=0,
            off_on_exit=0,
            assets=b"HELLO_ASSET_DATA",
        )
        ahdr, _, a_bytes = app_fmt.unpack_sd_app(with_assets)
        self.assertEqual(a_bytes, b"HELLO_ASSET_DATA")
        self.assertEqual(ahdr.asset_offset, app_fmt.APP_HEADER_SIZE + 4)
        self.assertEqual(ahdr.asset_size, len(a_bytes))
        self.assertEqual(ahdr.asset_crc32, zlib.crc32(a_bytes) & 0xFFFFFFFF)

        # Corrupted payload fails CRC32
        corrupted = bytearray(app_bytes)
        corrupted[-1] ^= 0xFF
        with self.assertRaisesRegex(ValueError, "CRC32 mismatch"):
            app_fmt.unpack_sd_app(bytes(corrupted))

        # Old dev magic is rejected cleanly
        old_dev = bytearray(app_bytes)
        old_dev[0:8] = app_fmt.DEV_APP_MAGIC
        with self.assertRaisesRegex(ValueError, "Unsupported legacy dev .app magic"):
            app_fmt.unpack_sd_app(bytes(old_dev))

        # Arena overflow fails at pack time
        with self.assertRaisesRegex(ValueError, "exceeds .* arena"):
            app_fmt.pack_sd_app(
                title="Too Big",
                rx_code=b"\x02\x00\x00\x00",
                off_on_enter=0,
                off_on_key=0,
                off_on_render=0,
                off_on_exit=0,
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
        self.assertLessEqual(h.info["code_bytes"], sd_loader.CODE_RESERVE)

        # 2. Disassemble all 3 bundled microSD .APP binaries in RAM at APP_LOAD_BASE
        for name, (app_bytes, meta) in (
            ("HELLO.APP", demo_app.build_hello_app()),
            ("SD_FILES.APP", sd_files.build_sd_files_app_with_info()),
            ("SD_DUMP.APP", storage_dump.build_sd_dump_app_with_info()),
        ):
            with self.subTest(app=name):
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
                    menu_id = c1[ctx.scr_tbl_off + sid * 20 + 2]
                    items = unpack_from(">I", c1, ctx.profile.menu_tbl + menu_id * 12 + 4)[0]
                    link = unpack_from(">BH", c1, items - hub.BASE + idx * 3)
                    self.assertEqual(link, (1, ctx.sd_loader_sid))

                    # Verify frozen HostApiTable v1 entries (34 slots)
                    api = unpack_from(f">{app_fmt.HOST_API_COUNT}I", c1, ctx.sd_loader_sid_patch_off + 4)
                    self.assertEqual(api[app_fmt.API_ABI_MAJOR // 4], app_fmt.APP_ABI_MAJOR)
                    self.assertEqual(api[app_fmt.API_SIZE // 4], app_fmt.HOST_API_SIZE)
                    self.assertEqual(api[app_fmt.API_CAPS // 4], app_fmt.HOST_CAPS_V1)
                    self.assertEqual(api[app_fmt.API_LOADER_VERSION // 4], sd_loader.APP_VER)
                    self.assertEqual(api[app_fmt.API_LOAD_BASE // 4], app_fmt.APP_LOAD_BASE)
                    self.assertEqual(api[app_fmt.API_ARENA_SIZE // 4], app_fmt.APP_ARENA_SIZE)
                    self.assertEqual(api[app_fmt.API_THEME_ADDR // 4], ctx.profile.theme_ram)
                    self.assertEqual(api[app_fmt.API_LCD_BUF_ADDR // 4], sd_loader.LCD_BUF)
                    self.assertEqual(api[app_fmt.API_SD_STATE_ADDR // 4], ctx.profile.ram_sd_state)
                    for slot_idx in range(app_fmt.API_FN_LCD_BLIT // 4, app_fmt.API_UTC_OFFSET_ADDR // 4):
                        self.assertGreaterEqual(api[slot_idx], hub.BASE)
                    self.assertEqual(api[app_fmt.API_UTC_OFFSET_ADDR // 4], ctx.profile.ram_utc_offset)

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

        ctx_2048 = hub.BundleContext(bytearray(stock_c1), bytearray(stock_c4))
        for fn in hub.resolve_modules(["game_2048"]):
            fn(ctx_2048)
        self.assertEqual(ctx_2048.main_menu_slots, {"game_2048": 10})
        self.assertEqual(ctx_2048.main_menu_count, 11)

        c1 = bytearray(stock_c1)
        c4 = bytearray(stock_c4)
        ctx = hub.BundleContext(c1, c4)
        for fn in hub.resolve_modules(["zh_cn", "sd_loader", "game_2048"]):
            fn(ctx)
        ctx.write_app_table()
        p = ctx.profile

        self.assertEqual(ctx.main_menu_slots, {"sd_loader": 10, "game_2048": 11})
        self.assertEqual(ctx.main_menu_count, 12)
        self.assertEqual(c1[p.menu_tbl], 12)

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

    def test_native_menu_dispatch_and_idle_hooks(self):
        root = FIXTURES / "127"
        ctx = hub.BundleContext(*(bytearray((root / f"component{i}.bin").read_bytes()) for i in (1, 4)))
        for install in hub.resolve_modules(["sd_loader", "game_2048", "app_info"]):
            install(ctx)
        p = ctx.profile
        mem = MemoryBus(bytes(ctx.comp1), b"")
        states = {d.slug: d.ram_state_addr for d in ctx.descriptors}
        loader, game = states["sd_loader"], states["game_2048"]
        menu = mem.read_u32(hub.BASE + p.menu_tbl + 4)
        scan = p.g2048_key_ram + 0xB8
        mem.write_u8(scan + 1, 1 << 1)  # ENT
        mem.write_u16(p.ram_screen, 1)
        mem.write_u16(p.ram_menu_idx, ctx.main_menu_slots["sd_loader"])

        def run(start, end, *, sid=0, delta=0, preserved=range(6, 14)):
            cpu = RxCpu(mem)
            for i in range(16):
                cpu.r[i] = 0x12340000 + i
            cpu.r[0], cpu.r[1] = 0x70000, sid
            before = list(cpu.r)
            cpu.pc = hub.BASE + start
            calls = []
            for _ in range(10000):
                if cpu.pc == hub.BASE + end:
                    self.assertEqual(cpu.r[0], before[0] + delta)
                    for i in preserved:
                        self.assertEqual(cpu.r[i], before[i], f"R{i} at {cpu.pc:#x}")
                    return calls
                if cpu.pc in (hub.BASE + p.fn_89b03, hub.BASE + p.ss_backlight):
                    calls.append(cpu.pc - hub.BASE)
                cpu.step()
            self.fail(f"Hook at {start:#x} did not reach {end:#x}, PC={cpu.pc:#x}")

        # Start at the patched BSR, so a tail jump still has the return address on stack.
        run(p.menu_ent_hook, p.menu_ent_target, sid=30, delta=-4, preserved=range(1, 16))
        run(p.g2048_key_hook, p.g2048_key_hook + 6, preserved=range(7, 14))
        run(ctx.lcd_cmp_next, p.ss_lcd_cmp_target)
        run(ctx.lcd_draw_next, p.ss_lcd_draw + 6)
        self.assertEqual(mem.read_u8(loader), sd_loader.ST_IDLE)
        self.assertEqual(mem.read_u8(game + 20), 0)

        for slug in ("sd_loader", "game_2048"):
            with self.subTest(slug=slug):
                item = menu + ctx.main_menu_slots[slug] * 3
                self.assertEqual(mem.read_u8(item), 1)
                sid = mem.read_u16(item + 1)
                mem.write_u8(loader + sd_loader.OFF_S_SEQ, 5)
                calls = run(p.menu_ent_hook, p.menu_ent_hook + 4, sid=sid)
                self.assertEqual(calls, [p.fn_89b03, p.ss_backlight])
                if slug == "sd_loader":
                    self.assertEqual(sid, ctx.sd_loader_sid)
                    self.assertEqual(mem.read_u8(loader), sd_loader.ST_LOAD_DIR)
                    self.assertEqual(mem.read_u8(loader + sd_loader.OFF_S_SEQ), 6)
                    self.assertEqual(mem.read_u32(loader + sd_loader.OFF_S_PKEYS), mem.read_u32(scan))
                    self.assertEqual(mem.read_u8(game + 20), 0)
                    mem.write_u8(loader, sd_loader.ST_IDLE)
                else:
                    self.assertEqual(mem.read_u8(loader), sd_loader.ST_IDLE)
                    self.assertEqual(mem.read_u8(game + 20), 1)
                    self.assertEqual(mem.read_u32(game + 28), mem.read_u32(scan))
                    self.assertEqual(sum(bool(mem.read_u8(game + i)) for i in range(16)), 2)

    def test_native_menu_exit_and_reentry(self):
        h = SdLoaderHarness()
        prev = h.p.g2048_key_ram + 12
        h.press(row1=2)
        h.call("menu_ent_pc", r1=h.launch_sid)
        h.call("load_dir_pc")
        h.press()
        self.assertEqual(h.press(row2=4), "swallowed")
        self.assertEqual(h.mem.read_u8(h.ram_base), sd_loader.ST_IDLE)
        self.assertEqual(h.mem.read_u32(prev), h.mem.read_u32(h.p.g2048_key_ram + 0xB8))
        self.assertEqual(h.press(row2=4), "chained")
        self.assertEqual(h.press(), "chained")
        self.assertEqual(h.press(row1=2), "chained")
        h.call("menu_ent_pc", r1=h.launch_sid)
        self.assertEqual(h.mem.read_u8(h.ram_base), sd_loader.ST_LOAD_DIR)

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

    def test_offline_and_device_validation_parity(self):
        """Offline validate_app_for_host and device load_app must agree on every error case."""
        good_app, _ = demo_app.build_hello_app()
        HO = app_fmt.HEADER_OFFSETS

        def mutate(fn) -> bytes:
            b = bytearray(good_app)
            fn(b)
            return bytes(b)

        def mutate_and_re_crc(fn) -> bytes:
            b = bytearray(good_app)
            fn(b)
            crc = zlib.crc32(bytes(b[: app_fmt.APP_CRC_PREFIX_SIZE]) + bytes(b[app_fmt.APP_HEADER_SIZE :])) & 0xFFFFFFFF
            pack_into(">I", b, HO["crc32"], crc)
            return bytes(b)

        cases: list[tuple[str, bytes, int]] = [
            ("truncated_header", good_app[:40], app_fmt.ERR_BAD_MAGIC),
            ("old_dev_magic", mutate(lambda b: b.__setitem__(slice(0, 8), app_fmt.DEV_APP_MAGIC)), app_fmt.ERR_BAD_MAGIC),
            ("bad_magic", mutate(lambda b: b.__setitem__(slice(0, 4), b"XXXX")), app_fmt.ERR_BAD_MAGIC),
            ("bad_header_size", mutate(lambda b: pack_into(">H", b, HO["header_size"], 64)), app_fmt.ERR_BAD_MAGIC),
            ("bad_abi_major", mutate(lambda b: pack_into(">H", b, HO["abi_major"], 99)), app_fmt.ERR_BAD_ABI),
            ("missing_preswapped_flag", mutate(lambda b: pack_into(">H", b, HO["flags"], 0)), app_fmt.ERR_BAD_ABI),
            ("unknown_flag_bit", mutate(lambda b: pack_into(">H", b, HO["flags"], 0x0003)), app_fmt.ERR_BAD_ABI),
            ("min_api_too_small", mutate(lambda b: pack_into(">H", b, HO["min_api_size"], 16)), app_fmt.ERR_BAD_ABI),
            ("min_api_unaligned", mutate(lambda b: pack_into(">H", b, HO["min_api_size"], 38)), app_fmt.ERR_BAD_ABI),
            ("min_api_too_large", mutate(lambda b: pack_into(">H", b, HO["min_api_size"], app_fmt.HOST_API_SIZE + 4)), app_fmt.ERR_BAD_ABI),
            ("missing_required_cap", mutate(lambda b: pack_into(">I", b, HO["required_caps"], 1 << 31)), app_fmt.ERR_MISSING_CAPS),
            ("zero_code_size", mutate(lambda b: pack_into(">I", b, HO["code_size"], 0)), app_fmt.ERR_TOO_LARGE),
            ("unaligned_code_size", mutate(lambda b: pack_into(">I", b, HO["code_size"], 101)), app_fmt.ERR_TOO_LARGE),
            ("arena_overflow", mutate(lambda b: pack_into(">I", b, HO["bss_size"], app_fmt.APP_ARENA_SIZE)), app_fmt.ERR_TOO_LARGE),
            ("off_enter_oob", mutate(lambda b: pack_into(">I", b, HO["off_on_enter"], 0x3F00)), app_fmt.ERR_BAD_MAGIC),
            ("off_key_oob", mutate(lambda b: pack_into(">I", b, HO["off_on_key"], 0x3F00)), app_fmt.ERR_BAD_MAGIC),
            ("off_render_oob", mutate(lambda b: pack_into(">I", b, HO["off_on_render"], 0x3F00)), app_fmt.ERR_BAD_MAGIC),
            ("off_exit_oob", mutate(lambda b: pack_into(">I", b, HO["off_on_exit"], 0x3F00)), app_fmt.ERR_BAD_MAGIC),
            ("asset_off_nonzero_with_zero_size", mutate(lambda b: pack_into(">I", b, HO["asset_offset"], 100)), app_fmt.ERR_BAD_MAGIC),
            ("asset_off_inside_code", mutate(lambda b: (pack_into(">I", b, HO["asset_size"], 4), pack_into(">I", b, HO["asset_offset"], 16))), app_fmt.ERR_BAD_MAGIC),
            ("bad_crc", mutate(lambda b: b.__setitem__(-1, b[-1] ^ 0x55)), app_fmt.ERR_BAD_CRC),
            ("valid_app", mutate_and_re_crc(lambda b: None), app_fmt.ERR_NONE),
        ]

        for label, blob, expected_err in cases:
            with self.subTest(case=label):
                offline_err = app_fmt.validate_app_for_host(blob)
                self.assertEqual(offline_err, expected_err)

                h = SdLoaderHarness()
                path = f"C:\\ID-52\\Apps\\{label.upper()}.APP"
                h.files[path] = blob
                _write_cstr(h.mem, sd_loader.PATH_BUF, path)
                h.call("load_app_pc")

                if expected_err == app_fmt.ERR_NONE:
                    self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_RUNNING)
                    self.assertEqual(h.mem.read_u16(h.ram_base + sd_loader.OFF_S_ENTER_COUNT), 1)
                else:
                    self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_ERR)
                    self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ERR_KIND), expected_err)
                    # Rejected packages must NEVER invoke on_enter or on_exit
                    self.assertEqual(h.mem.read_u16(h.ram_base + sd_loader.OFF_S_ENTER_COUNT), 0)
                    self.assertEqual(h.mem.read_u16(h.ram_base + sd_loader.OFF_S_EXIT_COUNT), 0)

    def test_directory_filename_lengths_overflow_and_readdir_error(self):
        # 1. Exact filename lengths: 59, 60, 64, 75 (all preserved intact), 76 & 80 (skipped + !LONG)
        n59 = "A" * 55 + ".APP"
        n60 = "B" * 56 + ".APP"
        n64 = "C" * 60 + ".APP"
        n75 = "D" * 71 + ".APP"
        n76 = "E" * 72 + ".APP"
        n80 = "F" * 76 + ".APP"
        h = SdLoaderHarness()
        h.dirents = [
            (2, ".", 0),
            (2, "..", 0),
            (2, "SUBDIR.APP", 0),
            (1, "README.TXT", 128),
            (3, n59, 600),
            (1, "A~1.APP", 600),
            (3, n60, 600),
            (1, "B~1.APP", 600),
            (3, n64, 600),
            (1, "C~1.APP", 600),
            (3, n75, 600),
            (1, "D~1.APP", 600),
            (3, n76, 600),
            (1, "E~1.APP", 600),
            (3, n80, 600),
            (1, "F~1.APP", 600),
        ]
        h.call("load_dir_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_BROWSE)
        self.assertEqual(h.mem.read_u16(h.ram_base + sd_loader.OFF_S_COUNT), 4)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_DIR_FLAGS), sd_loader.DIR_FLAG_SKIPPED_LONG)

        stored = [
            _read_cstr(h.mem, sd_loader.ENTRY_TABLE + i * sd_loader.ENTRY_STRIDE + 8)
            for i in range(4)
        ]
        self.assertEqual(stored, [n59, n60, n64, n75])

        # Verify build_selected_path produces exact untruncated path for 75-byte name
        h.mem.write_u16(h.ram_base + sd_loader.OFF_S_SEL, 3)
        h.call("build_path_pc")
        self.assertEqual(_read_cstr(h.mem, sd_loader.PATH_BUF), f"C:\\ID-52\\Apps\\{n75}")

        h.drawn.clear()
        h.call("render_pc")
        self.assertIn("!LONG", h.drawn[1][0])

        # 2. Directory counts: 0, 32 (exact max), 33 (+MORE overflow flag)
        for n_apps, expect_stored, expect_overflow in ((0, 0, False), (32, 32, False), (33, 32, True)):
            with self.subTest(n_apps=n_apps):
                h2 = SdLoaderHarness()
                h2.dirents = [(1, f"APP_{i:02d}.APP", 512) for i in range(n_apps)]
                h2.call("load_dir_pc")
                self.assertEqual(h2.mem.read_u8(h2.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_BROWSE)
                self.assertEqual(h2.mem.read_u16(h2.ram_base + sd_loader.OFF_S_COUNT), expect_stored)
                flags = h2.mem.read_u8(h2.ram_base + sd_loader.OFF_S_DIR_FLAGS)
                self.assertEqual(bool(flags & sd_loader.DIR_FLAG_OVERFLOW), expect_overflow)
                h2.drawn.clear()
                h2.call("render_pc")
                self.assertEqual("+MORE" in h2.drawn[1][0], expect_overflow)

        # 3. readdir real error (not GRP_FS_EOF) -> ERR_READDIR with preserved RC and dir closed
        h3 = SdLoaderHarness()
        h3.readdir_error_rc = 0xFFFFB905
        h3.call("load_dir_pc")
        self.assertEqual(h3.mem.read_u8(h3.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_ERR)
        self.assertEqual(h3.mem.read_u8(h3.ram_base + sd_loader.OFF_S_ERR_KIND), sd_loader.ERR_READDIR)
        self.assertEqual(h3.mem.read_u32(h3.ram_base + sd_loader.OFF_S_RC), 0xFFFFB905)
        self.assertEqual(len(h3._open_dirs), 0)

        # No SD error
        h4 = SdLoaderHarness()
        h4.sd_mounted = 0
        h4.opendir_rc = 0xFFFFB902
        h4.call("load_dir_pc")
        self.assertEqual(h4.mem.read_u8(h4.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_ERR)
        self.assertEqual(h4.mem.read_u8(h4.ram_base + sd_loader.OFF_S_ERR_KIND), sd_loader.ERR_NO_SD)

    def test_lifecycle_cleanup_handles_and_inflight_block(self):
        # 1. App that leaks 2 file handles + 1 dir handle, plus tests handle-full and double-close
        # BSS layout: +0 exit_reason, +4 exit_calls, +8 fd0..fd4 (20B), +28 rc_full, +32 rc_dbl
        def emit_leaker_enter(c: RxAsm) -> None:
            c.pushm(R6, R7)
            c.mov_l(R1, R6)  # R6 = host_api
            # Allocate a dummy path "C:\F" in stack
            c.sub(16, R0)
            c.mov_b(ord("C"), ind(R0))
            c.mov_b(ord(":"), disp(R0, 1))
            c.mov_b(ord("\\"), disp(R0, 2))
            c.mov_b(ord("F"), disp(R0, 3))
            c.mov_b(0, disp(R0, 4))
            # Open 4 files (fills MAX_OPEN_FILES = 4)
            c.mov_l(0, R7)
            c.label("le_open4")
            c.mov_l(R0, R1)
            c.mov_l(0, R2)
            c.mov_l(R0, R3)
            c.add(8, R3)
            c.mov_l(0, R4)
            c.mov_l(disp(R6, app_fmt.API_FN_FS_OPEN), R5)
            c.jsr(R5)
            c.add(1, R7)
            c.cmp(4, R7)
            c.bltu("le_open4")
            # 5th open must return FS_ERR_HANDLE_FULL; save to BSS+28 (via R14)
            c.mov_l(R0, R1)
            c.mov_l(0, R2)
            c.mov_l(R0, R3)
            c.add(12, R3)
            c.mov_l(0, R4)
            c.mov_l(disp(R6, app_fmt.API_FN_FS_OPEN), R5)
            c.jsr(R5)
            c.mov_l(app_fmt.APP_LOAD_BASE + 0x200, R14)  # scratch in arena/bss? use BSS at known offset
            # Store diagnostics in app BSS region inside the dedicated Arena (APP_LOAD_BASE + 0x300)
            c.mov_l(app_fmt.APP_LOAD_BASE + 0x300, R14)
            c.mov_l(R1, disp(R14, 0))  # rc_full
            # Close the 4th fd (stored at [R0+8]), then double-close it -> FS_ERR_BAD_HANDLE
            c.mov_l(disp(R0, 8), R7)
            c.mov_l(R7, R1)
            c.mov_l(disp(R6, app_fmt.API_FN_FS_CLOSE), R5)
            c.jsr(R5)
            c.mov_l(R7, R1)
            c.mov_l(disp(R6, app_fmt.API_FN_FS_CLOSE), R5)
            c.jsr(R5)
            c.mov_l(app_fmt.APP_LOAD_BASE + 0x300, R14)
            c.mov_l(R1, disp(R14, 4))  # rc_double_close
            # Open 1 dir handle and leak it (now 3 leaked files + 1 leaked dir = 4 leaked handles)
            c.mov_l(R0, R1)
            c.mov_l(R0, R2)
            c.add(8, R2)
            c.mov_l(0, R3)
            c.mov_l(disp(R6, app_fmt.API_FN_FS_OPENDIR), R5)
            c.jsr(R5)
            c.add(16, R0)
            c.mov_l(0, R1)
            c.popm(R6, R7)
            c.rts()

        def emit_leaker_exit(c: RxAsm) -> None:
            c.mov_l(app_fmt.APP_LOAD_BASE + 0x300, R14)
            c.mov_l(R2, disp(R14, 8))  # exit_reason
            c.mov_l(disp(R14, 12), R3)
            c.add(1, R3)
            c.mov_l(R3, disp(R14, 12))  # exit_calls
            c.rts()

        leaker_bytes, _ = _build_mini_app(
            title="LEAKER",
            bss_size=0x400,
            required_caps=app_fmt.CAP_CORE_UI | app_fmt.CAP_FS_READ,
            emit_enter=emit_leaker_enter,
            emit_exit=emit_leaker_exit,
        )

        h = SdLoaderHarness()
        h.files["C:\\F"] = b"DATA"
        h.files["C:\\ID-52\\Apps\\LEAKER.APP"] = leaker_bytes
        h.dirents = [(1, "LEAKER.APP", len(leaker_bytes))]
        _write_cstr(h.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\LEAKER.APP")
        h.call("load_app_pc")

        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_RUNNING)
        diag_base = app_fmt.APP_LOAD_BASE + 0x300
        self.assertEqual(h.mem.read_u32(diag_base), app_fmt.FS_ERR_HANDLE_FULL)
        self.assertEqual(h.mem.read_u32(diag_base + 4), app_fmt.FS_ERR_BAD_HANDLE)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ACTIVE_FILES), 3)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ACTIVE_DIRS), 1)

        # Trigger chord exit -> ST_EXIT_REQUESTED, then run_frame executes cleanup_app -> ST_BROWSE
        h.press(row0=1 << 2, row2=1 << 2)
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_EXIT_REQUESTED)
        h.run_frame()
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_BROWSE)
        self.assertEqual(h.mem.read_u32(diag_base + 8), app_fmt.EXIT_REASON_CHORD)
        self.assertEqual(h.mem.read_u32(diag_base + 12), 1)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_CLEANUP_CLOSED), 4)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ACTIVE_FILES), 0)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ACTIVE_DIRS), 0)
        self.assertEqual(len(h._open_files), 0)
        self.assertEqual(len(h._open_dirs), 0)

        # 2. App whose on_enter opens 1 file, calls request_tick, then returns 0xDEAD0001
        def emit_fail_enter(c: RxAsm) -> None:
            c.pushm(R6, R6)
            c.mov_l(R1, R6)
            c.sub(16, R0)
            c.mov_b(ord("C"), ind(R0))
            c.mov_b(ord(":"), disp(R0, 1))
            c.mov_b(ord("\\"), disp(R0, 2))
            c.mov_b(ord("F"), disp(R0, 3))
            c.mov_b(0, disp(R0, 4))
            c.mov_l(R0, R1)
            c.mov_l(0, R2)
            c.mov_l(R0, R3)
            c.add(8, R3)
            c.mov_l(0, R4)
            c.mov_l(disp(R6, app_fmt.API_FN_FS_OPEN), R5)
            c.jsr(R5)
            c.mov_l(disp(R6, app_fmt.API_FN_REQUEST_TICK), R5)
            c.jsr(R5)
            c.add(16, R0)
            c.mov_l(0xDEAD0001, R1)
            c.popm(R6, R6)
            c.rts()

        fail_bytes, _ = _build_mini_app(
            title="ENTERFAIL",
            bss_size=0x400,
            required_caps=app_fmt.CAP_CORE_UI | app_fmt.CAP_FS_READ | app_fmt.CAP_TICK,
            emit_enter=emit_fail_enter,
            emit_exit=emit_leaker_exit,
        )
        h2 = SdLoaderHarness()
        h2.files["C:\\F"] = b"DATA"
        h2.files["C:\\ID-52\\Apps\\FAIL.APP"] = fail_bytes
        _write_cstr(h2.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\FAIL.APP")
        h2.call("load_app_pc")
        self.assertEqual(h2.mem.read_u8(h2.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_ERR)
        self.assertEqual(h2.mem.read_u8(h2.ram_base + sd_loader.OFF_S_ERR_KIND), app_fmt.ERR_ENTER_FAIL)
        self.assertEqual(h2.mem.read_u32(h2.ram_base + sd_loader.OFF_S_RC), 0xDEAD0001)
        self.assertEqual(h2.mem.read_u32(diag_base + 8), app_fmt.EXIT_REASON_ENTER_FAIL)
        self.assertEqual(h2.mem.read_u32(diag_base + 12), 1)
        self.assertEqual(h2.mem.read_u8(h2.ram_base + sd_loader.OFF_S_CLEANUP_CLOSED), 1)
        self.assertEqual(h2.mem.read_u8(h2.ram_base + sd_loader.OFF_S_TICK_REQ), 0)
        self.assertEqual(len(h2._open_files), 0)

        # 3. In-flight I/O blocks arena reuse -> ST_CLEANUP_FAILED
        h3 = SdLoaderHarness()
        hello_bytes, _ = demo_app.build_hello_app()
        h3.files["C:\\ID-52\\Apps\\HELLO.APP"] = hello_bytes
        _write_cstr(h3.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\HELLO.APP")
        h3.call("load_app_pc")
        self.assertEqual(h3.mem.read_u8(h3.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_RUNNING)
        # Simulate an uncompleted in-flight I/O
        h3.mem.write_u8(h3.ram_base + sd_loader.OFF_S_INFLIGHT, 1)
        h3.press(row2=1 << 2)  # [VFO] -> ST_EXIT_REQUESTED
        h3.press()
        h3.drawn.clear()
        h3.run_frame()
        self.assertEqual(h3.mem.read_u8(h3.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_CLEANUP_FAILED)
        self.assertEqual(h3.mem.read_u8(h3.ram_base + sd_loader.OFF_S_ERR_KIND), app_fmt.ERR_CLEANUP_FAIL)
        lines = [txt for txt, _, _, _ in h3.drawn]
        self.assertIn("ERR: CLEANUP FAILED - REBOOT", lines)
        self.assertIn("CLEANUP BLOCKED - REBOOT RADIO", lines)
        # Keys are ignored in ST_CLEANUP_FAILED (arena stays locked)
        h3.press(row1=1 << 1)
        h3.press()
        self.assertEqual(h3.mem.read_u8(h3.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_CLEANUP_FAILED)

    def test_frame_seq_snapshot_and_tick_gating(self):
        h = SdLoaderHarness()
        static_bytes, _ = _build_mini_app(title="STATIC")
        h.files["C:\\ID-52\\Apps\\STATIC.APP"] = static_bytes
        _write_cstr(h.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\STATIC.APP")

        req_tick_va = h.mem.read_u32(h.sym["host_api"] + app_fmt.API_FN_REQUEST_TICK)
        # 1. request_tick ignored when not ST_RUNNING
        for st in (sd_loader.ST_IDLE, sd_loader.ST_BROWSE, sd_loader.ST_ERR, sd_loader.ST_EXIT_REQUESTED):
            h.mem.write_u8(h.ram_base + sd_loader.OFF_S_STATE, st)
            h.mem.write_u8(h.ram_base + sd_loader.OFF_S_TICK_REQ, 0)
            h.call_addr(req_tick_va)
            self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_TICK_REQ), 0)

        # 2. Load app -> ST_RUNNING; simulate key event arriving DURING on_render
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_RUNNING)
        h.mem.write_u8(h.ram_base + sd_loader.OFF_S_SEQ, 5)
        h.mem.write_u8(h.ram_base + sd_loader.OFF_S_DSEQ, 4)

        def bump_seq_mid_render(harness: SdLoaderHarness) -> None:
            harness.mem.write_u8(harness.ram_base + sd_loader.OFF_S_SEQ, 6)

        h.on_render_hook = bump_seq_mid_render
        h.run_frame()
        # DSEQ must equal frame-start snapshot (5), NOT 6 -> lcd_cmp_hook stays dirty (1)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_DSEQ), 5)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_SEQ), 6)
        self.assertEqual(h.run_lcd_cmp(), 1)

        # Next frame catches up to 6 -> lcd_cmp_hook returns 0 (clean)
        h.on_render_hook = None
        h.run_frame()
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_DSEQ), 6)
        self.assertEqual(h.run_lcd_cmp(), 0)

        # 3. request_tick accepted in ST_RUNNING -> lcd_cmp_hook returns 1
        h.call_addr(req_tick_va)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_TICK_REQ), 1)
        self.assertEqual(h.run_lcd_cmp(), 1)

        # Even if S_TICK_REQ were set outside ST_RUNNING, lcd_cmp_hook ignores it
        h.mem.write_u8(h.ram_base + sd_loader.OFF_S_STATE, sd_loader.ST_BROWSE)
        self.assertEqual(h.run_lcd_cmp(), 0)

    def test_sd_dump_mid_dump_chord_cleanup(self):
        """[MENU]+[VFO] mid-dump runs SD_DUMP.APP on_exit: closes FD, tears down SPI, clears LED."""
        dump_bytes, meta = storage_dump.build_sd_dump_app_with_info()
        h = SdLoaderHarness()
        h.files["C:\\ID-52\\Apps\\SD_DUMP.APP"] = dump_bytes
        h.dirents = [(1, "SD_DUMP.APP", len(dump_bytes))]
        _write_cstr(h.mem, sd_loader.PATH_BUF, "C:\\ID-52\\Apps\\SD_DUMP.APP")
        h.call("load_app_pc", max_steps=1_000_000)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_RUNNING)

        # Press [ENT] -> ST_MKDIR; Frame 1 -> ST_OPEN; jump to SPI_NOR target; Frame 2 -> ST_COPY; Frame 3 -> LED+chunk
        bss = meta["bss_base"]
        spi_idx = next(i for i, t in enumerate(storage_dump.DUMP_TARGETS) if t.mode == storage_dump.MODE_SPI)
        h.press(row1=1 << 1)  # [ENT] -> ST_MKDIR
        h.press()
        h.run_frame()  # ST_MKDIR -> ST_OPEN
        h.mem.write_u8(bss + storage_dump.OFF_S_FIDX, spi_idx)
        h.run_frame()  # ST_OPEN -> opens SPI_NOR.BIN, init SPI, ST_COPY
        h.run_frame()  # ST_COPY -> toggles green LED bit 5 & writes chunk
        self.assertEqual(h.mem.read_u8(bss + storage_dump.OFF_S_FD_OPEN), 1)
        self.assertEqual(h.mem.read_u8(bss + storage_dump.OFF_S_SPI), 1)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ACTIVE_FILES), 1)

        # Mid-dump emergency chord [MENU]+[VFO]
        h.spi_calls.clear()
        h.press(row0=1 << 2, row2=1 << 2)
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_EXIT_REQUESTED)
        h.run_frame()

        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_BROWSE)
        # on_exit itself closed FD (so cleanup_closed == 0), cleared S_FD_OPEN/S_SPI, and ran SPI teardown
        self.assertEqual(h.mem.read_u8(bss + storage_dump.OFF_S_FD_OPEN), 0)
        self.assertEqual(h.mem.read_u8(bss + storage_dump.OFF_S_SPI), 0)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_CLEANUP_CLOSED), 0)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ACTIVE_FILES), 0)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ACTIVE_DIRS), 0)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_INFLIGHT), 0)
        self.assertEqual(len(h._open_files), 0)
        self.assertIn("spi_pin_a", h.spi_calls)
        self.assertIn("spi_pin_b", h.spi_calls)

    def test_100_round_alternating_app_launch_stress(self):
        """Launch & exit HELLO.APP, SD_FILES.APP, SD_DUMP.APP alternately for 100 rounds."""
        hello_bytes, _ = demo_app.build_hello_app()
        files_bytes, _ = sd_files.build_sd_files_app_with_info()
        dump_bytes, _ = storage_dump.build_sd_dump_app_with_info()

        h = SdLoaderHarness()
        apps = [
            ("HELLO.APP", hello_bytes),
            ("SD_FILES.APP", files_bytes),
            ("SD_DUMP.APP", dump_bytes),
        ]
        h.dirents = [(1, name, len(blob)) for name, blob in apps]
        for name, blob in apps:
            h.files[f"C:\\ID-52\\Apps\\{name}"] = blob

        h.call("load_dir_pc")
        for r in range(100):
            idx = r % 3
            name, _ = apps[idx]
            h.mem.write_u16(h.ram_base + sd_loader.OFF_S_SEL, idx)
            _write_cstr(h.mem, sd_loader.PATH_BUF, f"C:\\ID-52\\Apps\\{name}")
            h.mem.write_u8(h.ram_base + sd_loader.OFF_S_STATE, sd_loader.ST_LOAD_APP)
            h.run_frame()
            self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_RUNNING)

            # Alternate normal [VFO] exit and chord [MENU]+[VFO] exit
            if r % 2 == 0:
                h.press(row2=1 << 2)
                h.press()
            else:
                h.press(row0=1 << 2, row2=1 << 2)
                h.press()
            self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_EXIT_REQUESTED)
            h.run_frame()
            self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_STATE), sd_loader.ST_BROWSE)

        self.assertEqual(h.mem.read_u16(h.ram_base + sd_loader.OFF_S_ENTER_COUNT), 100)
        self.assertEqual(h.mem.read_u16(h.ram_base + sd_loader.OFF_S_EXIT_COUNT), 100)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ACTIVE_FILES), 0)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_ACTIVE_DIRS), 0)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_INFLIGHT), 0)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_TICK_REQ), 0)
        self.assertEqual(len(h._open_files), 0)
        self.assertEqual(len(h._open_dirs), 0)
        for i in range(app_fmt.MAX_OPEN_FILES):
            self.assertEqual(
                h.mem.read_u32(h.ram_base + sd_loader.OFF_S_FILE_HANDLES + i * 4),
                app_fmt.FD_INVALID,
            )
        for i in range(app_fmt.MAX_OPEN_DIRS):
            self.assertEqual(
                h.mem.read_u32(h.ram_base + sd_loader.OFF_S_DIR_HANDLES + i * 4),
                app_fmt.FD_INVALID,
            )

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
        h.mem.write_u16(h.p.ram_menu_idx, 0)
        h.mem.write_u32(key_prev_base, 0)

        self.assertEqual(h.press(row1=2), "chained")
        self.assertEqual(h.mem.read_u8(h.ram_base), sd_loader.ST_IDLE)
        h.call("menu_ent_pc", r1=h.launch_sid)
        self.assertEqual(h.mem.read_u8(h.ram_base), sd_loader.ST_LOAD_DIR)

        h.mem.write_u8(key_prev_base + 1, 2)
        # Keep ENT held until the directory is ready. It must not open the first file.
        h.call("load_dir_pc")
        self.assertEqual(h.press(row1=2), "swallowed")
        self.assertEqual(h.mem.read_u8(h.ram_base), sd_loader.ST_BROWSE)
        self.assertEqual(h.mem.read_u32(key_prev_base), 0)
        h.press()
        h.drawn.clear()
        h.call("render_pc")
        self.assertEqual(h.drawn[0][0], "SD APP LOADER  C:\\ID-52\\Apps")
        self.assertEqual(h.drawn[1][0], "2 APPS SEL 1/2")
        self.assertTrue(h.drawn[2][0].startswith("> BADCRC.APP"))
        self.assertIn("v1.0.0", h.drawn[2][0])
        self.assertTrue(h.drawn[3][0].startswith("  HELLO.APP"))
        self.assertIn("v1.0.0", h.drawn[3][0])

        # Verify browser displays bundled app versions (v1.0.0 / v2.0.0 / v1.2.0) and '---' for invalid header
        h_ver = SdLoaderHarness()
        files_app, _ = sd_files.build_sd_files_app_with_info()
        dump_app, _ = storage_dump.build_sd_dump_app_with_info()
        h_ver.dirents = [
            (1, "HELLO.APP", len(good_app)),
            (1, "SD_FILES.APP", len(files_app)),
            (1, "SD_DUMP.APP", len(dump_app)),
            (1, "RAW.APP", 16),
        ]
        h_ver.files["C:\\ID-52\\Apps\\HELLO.APP"] = good_app
        h_ver.files["C:\\ID-52\\Apps\\SD_FILES.APP"] = files_app
        h_ver.files["C:\\ID-52\\Apps\\SD_DUMP.APP"] = dump_app
        h_ver.files["C:\\ID-52\\Apps\\RAW.APP"] = b"NOT_A_VALID_APP!"
        h_ver.call("load_dir_pc")
        h_ver.drawn.clear()
        h_ver.call("render_pc")
        self.assertIn("v1.0.0", h_ver.drawn[2][0])
        self.assertIn(app_fmt.format_app_ver(sd_files.APP_VER), h_ver.drawn[3][0])
        self.assertIn(app_fmt.format_app_ver(storage_dump.APP_VER), h_ver.drawn[4][0])
        self.assertIn("---", h_ver.drawn[5][0])

        # 3. Try launching BADCRC.APP -> ST_ERR (ERR_BAD_CRC), then [VFO] returns to ST_LOAD_DIR
        h.press(row1=1 << 1)
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_LOAD_APP)
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_ERR)
        self.assertEqual(h.mem.read_u8(h.ram_base + 4), sd_loader.ERR_BAD_CRC)
        h.drawn.clear()
        h.call("render_pc")
        self.assertEqual(h.drawn[1][0], "ERR: CRC32 CHECKSUM MISMATCH")

        h.press(row2=1 << 2)
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_LOAD_DIR)
        h.call("load_dir_pc")

        # 4. Select HELLO.APP ([DOWN]), launch ([ENT]) -> loads into SRAM & executes on_enter
        h.press(row1=1 << 0)
        h.press()
        self.assertEqual(h.mem.read_u16(h.ram_base + 8), 1)
        h.press(row1=1 << 1)
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_LOAD_APP)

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
        app_render_va = h.mem.read_u32(h.ram_base + sd_loader.OFF_S_APP_RENDER)
        h.drawn.clear()
        h.call_addr(app_render_va, r1=h.sym["host_api"])
        lines = [txt for txt, _, _, _ in h.drawn]
        self.assertEqual(lines[0], "HELLO FROM MICROSD RAM!")
        self.assertEqual(lines[1], "EXEC @ 0x0006C000 (ABI V1)")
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

        h.press(row1=1 << 1)  # [ENT] resets counter
        h.press()
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_COUNTER), 0)

        # 6b. Animated HELLO.APP requests next tick in on_render; request_tick stays idempotent
        req_tick_va = h.mem.read_u32(h.sym["host_api"] + app_fmt.API_FN_REQUEST_TICK)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_TICK_REQ), 1)
        h.mem.write_u8(h.ram_base + sd_loader.OFF_S_TICK_REQ, 0)
        h.call_addr(req_tick_va)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_TICK_REQ), 1)

        # 7. Emergency exit chord [MENU]+[VFO] -> ST_EXIT_REQUESTED -> cleanup_app -> ST_BROWSE
        h.press(row0=1 << 2, row2=1 << 2)
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_EXIT_REQUESTED)
        self.assertEqual(h.mem.read_u8(h.ram_base + sd_loader.OFF_S_TICK_REQ), 0)
        h.run_frame()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_BROWSE)
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_EXIT_REASON), app_fmt.EXIT_REASON_CHORD)

        # 8. Re-launch HELLO.APP and test normal [VFO] exit -> cleanup -> ST_BROWSE -> ST_IDLE
        h.call("load_app_pc")
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_RUNNING)
        h.press(row2=1 << 2)
        h.press()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_EXIT_REQUESTED)
        h.run_frame()
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_BROWSE)
        self.assertEqual(h.mem.read_u32(bss_va + demo_app.BSS_EXIT_REASON), app_fmt.EXIT_REASON_NORMAL)
        h.press(row2=1 << 2)  # [VFO] -> ST_IDLE
        self.assertEqual(h.mem.read_u8(h.ram_base + 0), sd_loader.ST_IDLE)

    def test_draw_text_6x12_pixels_and_50_char_width(self):
        """Execute real RX71M draw_text(6x12) into LCD_BUF and verify pixels, 50-char clip, and 29-char browser names."""
        from tools.apps.sd_loader import font6x12

        h = SdLoaderHarness()
        fg = 0xFFFF
        bg = 0x1082
        # 55-char string: first 50 chars ('A' at index 0, '!' at index 49) render; index 50..54 must clip
        sample = "A" + " " * 48 + "!" + "XXXXX"
        _write_cstr(h.mem, sd_loader.LINE_BUF, sample)

        cpu = RxCpu(h.mem)
        ret_addr = 0xFFE00004
        blit_va = hub.BASE + h.p.fn_11023d
        cpu.r[0] = 0x7F000 - 4
        h.mem.write_u32(cpu.r[0], ret_addr)
        cpu.r[1] = sd_loader.LINE_BUF
        cpu.r[2] = 36
        cpu.r[3] = fg
        cpu.r[4] = bg
        cpu.pc = hub.BASE + h.info["text_pc"]

        blitted = False
        for _ in range(100_000):
            if cpu.pc == ret_addr:
                break
            if cpu.pc == blit_va:
                blitted = True
                cpu.pc = h.mem.read_u32(cpu.r[0])
                cpu.r[0] += 4
                continue
            cpu.step()
        else:
            self.fail(f"draw_text did not return (pc={cpu.pc:#x})")

        self.assertTrue(blitted)

        def px(x: int, y: int) -> int:
            return h.mem.read_u16(sd_loader.LCD_BUF + (y * 320 + x) * 2)

        # Verify 'A' (index 0, x=8) matches font6x12._FONT_ROWS[ord('A')] at y_off=+2
        glyph_a = font6x12._FONT_ROWS[ord("A")]
        for row in range(font6x12.FONT_GLYPH_H):
            for col in range(font6x12.FONT_GLYPH_W):
                expected = fg if ((glyph_a[row] >> col) & 1) else bg
                self.assertEqual(px(8 + col, font6x12.FONT_STRIP_Y_OFF + row), expected)
        # Top/bottom strip padding rows (y=0,1 and y=14,15) remain bg
        for y_pad in (0, 1, 14, 15):
            self.assertEqual(px(8 + 2, y_pad), bg)

        # Verify 50th char '!' (index 49, x=8+49*6=302) rendered
        glyph_bang = font6x12._FONT_ROWS[ord("!")]
        bang_lit = sum(
            1
            for row in range(font6x12.FONT_GLYPH_H)
            for col in range(font6x12.FONT_GLYPH_W)
            if px(8 + 49 * 6 + col, font6x12.FONT_STRIP_Y_OFF + row) == fg
        )
        expected_bang_lit = sum(bin(r).count("1") for r in glyph_bang)
        self.assertEqual(bang_lit, expected_bang_lit)

        # Verify 51st char (x=308..319) was clipped (all bg)
        for y in range(16):
            for x in range(308, 320):
                self.assertEqual(px(x, y), bg)

        # Verify browser list displays 29-char filename intact alongside version and size
        long_name = "VERY_LONG_RADIO_APP_NAME1.APP"  # 29 chars
        self.assertEqual(len(long_name), 29)
        h2 = SdLoaderHarness()
        h2.dirents = [(1, long_name, 4096)]
        h2.call("load_dir_pc")
        h2.drawn.clear()
        h2.call("render_pc")
        self.assertEqual(h2.drawn[2][0], f"> {long_name} ---      4096 B")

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
