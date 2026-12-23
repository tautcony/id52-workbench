"""Read back the native menus from the patched component, including their displayed sizes."""

import unittest
from pathlib import Path
from struct import unpack_from
from unittest.mock import patch

from emu.core.cpu import RxCpu
from emu.core.memory import MemoryBus
from tools._id52 import dat, text
from tools._id52.rxdis import RxDisassembler
from tools.analysis.paths import FIXTURES
from tools.apps import app_hub as hub
from tools.apps import app_info, bundle_tui, game_2048, screensaver, sd_loader, storage_dump
from tools.apps.sd_loader import format as app_fmt


class AppInfoTests(unittest.TestCase):
    def build(self, version, modules, *, direct_installers=None):
        root = FIXTURES / str(version)
        self.rom = bytearray((root / "component1.bin").read_bytes())
        self.ctx = hub.BundleContext(self.rom, bytearray((root / "component4.bin").read_bytes()))
        installers = direct_installers if direct_installers is not None else hub.resolve_modules(modules)
        for install in installers:
            install(self.ctx)
        return self.items(self.ctx.profile.scr_count)

    def items(self, sid):
        menu = self.rom[self.ctx.scr_tbl_off + sid * 20 + 2]
        count, addr = unpack_from(">B3xI", self.rom, self.ctx.profile.menu_tbl + menu * 12)
        return [unpack_from(">BH", self.rom, addr - hub.BASE + i * 3) for i in range(count)]

    def labels(self, link):
        kind, sid = link
        self.assertEqual(kind, 1)
        result = []
        for item_kind, idx in self.items(sid):
            self.assertEqual(item_kind, 2)
            addr = unpack_from(">I", self.rom, screensaver.TABLE + idx * 68 + 44)[0] - hub.BASE
            result.append(self.rom[addr:self.rom.index(0, addr)].decode("ascii"))
        return result

    def label(self, item):
        kind, idx = item
        if kind == 1:
            addr = unpack_from(">I", self.rom, self.ctx.node_tbl_off + (idx - 1) * 32 + 12)[0] - hub.BASE
        else:
            addr = unpack_from(">I", self.rom, screensaver.TABLE + idx * 68 + 44)[0] - hub.BASE
        return self.rom[addr:self.rom.index(0, addr)].decode("ascii")

    def test_app_info_respects_reserved_launch_sids(self):
        self.build(127, None, direct_installers=[])
        for _ in range(hub.EXTRA_SCREEN_SLOTS):
            self.ctx.alloc_app_screen_id()
        with self.assertRaisesRegex(ValueError, "No free App Hub screen"):
            app_info.install_bundle(self.ctx)

    def test_only_app_info_includes_its_own_menu_and_relocated_tables(self):
        root = self.build(123, None, direct_installers=[app_info.install_bundle])
        # Root: Modules: 1/6 (1), Pool Usage (1), Bank1 (2), About (1)
        self.assertEqual([kind for kind, _ in root], [1, 1, 2, 1])
        mods = self.items(root[0][1])
        self.assertEqual([kind for kind, _ in mods], [2, 1, 2, 2, 2, 2])
        self.assertEqual(
            [self.label(item) for item in mods],
            ["ZH-CN: OFF", "AppInfo: ON", "SDApps: OFF", "2048: OFF", "Saver: OFF", "Scope: OFF"],
        )
        usage = self.labels(root[1])
        self.assertEqual(usage[1], "Code: 0")
        self.assertEqual(usage[2], f"Data: {self.ctx.data_cursor - hub.DATA_POOL_START:,}")
        self.assertEqual(usage[7], f"Data: {hub.DATA_POOL_END - self.ctx.data_cursor:,}")
        self.assertEqual(usage[8], "NOR: 1,834,992")
        allocated = self.ctx.data_cursor - (self.ctx.descriptors[-1].code_start - hub.BASE)
        self.assertEqual(self.labels(mods[1])[1:], [f"Flash: {allocated:,} B", "NOR: 0 B", "RAM: 0 B"])
        self.assertEqual(
            self.labels(root[3]),
            [
                "Author: TautCony",
                "Host: github.com",
                "Owner: tautcony",
                "Repo: id52-workbench",
                "Hub: v1.2.0",
            ],
        )

    def test_fixed_and_aligned_allocations(self):
        root = self.build(127, ["screensaver", "mem_scope", "game_2048", "app_info"])
        mods = self.items(root[0][1])
        self.assertEqual(self.labels(mods[5])[1:], ["Flash: 4,096 B", "NOR: 0 B", "RAM: 496 B"])
        self.assertEqual(self.labels(mods[3])[1:], ["Flash: 2,048 B", "NOR: 40,960 B", "RAM: 36 B"])
        usage = self.labels(root[1])
        self.assertEqual(usage[3:5], ["NOR: 98,304", "State RAM: 548"])
        self.assertEqual(usage[8:], ["NOR: 1,736,688", "State RAM: 7,388"])

    def test_sd_dump_app_pack_and_disassembly(self):
        app_bytes, meta = storage_dump.build_sd_dump_app_with_info()
        hdr, payload, assets = app_fmt.unpack_sd_app(app_bytes)
        self.assertEqual(assets, b"")
        self.assertEqual(hdr.title, "SD_DUMP")
        self.assertLessEqual(hdr.code_size + hdr.bss_size, app_fmt.APP_ARENA_SIZE)

        root = FIXTURES / "127"
        mem = MemoryBus((root / "component1.bin").read_bytes(), b"")
        for i, b in enumerate(payload):
            mem.write_u8(app_fmt.APP_LOAD_BASE + i, b)
        dis = RxDisassembler(mem)
        pc = app_fmt.APP_LOAD_BASE
        end = app_fmt.APP_LOAD_BASE + meta["code_len"]
        unknown = []
        while pc < end:
            txt, length = dis.disasm(pc)
            if "???" in txt or txt.startswith(".byte"):
                unknown.append((hex(pc), txt))
            pc += length
        self.assertEqual(unknown, [])

    def test_resolve_modules_requires_app_info_and_at_least_one_optional(self):
        installers = hub.resolve_modules(["screensaver"])
        self.assertEqual(installers, [screensaver.install_bundle, app_info.install_bundle])
        with self.assertRaisesRegex(ValueError, "Cannot skip required"):
            hub.resolve_modules(["all"], skip=["app_info"])
        with self.assertRaisesRegex(ValueError, "At least one optional module"):
            hub.resolve_modules(["app_info"])
        with self.assertRaisesRegex(ValueError, "At least one optional module"):
            hub.resolve_modules(
                ["all"], skip=["zh_cn", "screensaver", "mem_scope", "game_2048", "sd_loader"]
            )

    def test_bundle_tui_order_and_default_selection(self):
        registry = hub.get_module_registry()
        self.assertEqual(
            list(registry),
            ["zh_cn", "app_info", "sd_loader", "game_2048", "screensaver", "mem_scope"],
        )
        with (
            patch.object(bundle_tui.curses, "wrapper", side_effect=bundle_tui.curses.error),
            patch("builtins.input", side_effect=["", ""]),
        ):
            choice = bundle_tui.run_bundle_tui(
                registry,
                default_out=Path("out.dat"),
                default_base=Path("52E127.dat"),
                plain=True,
            )
        self.assertIsNotNone(choice)
        assert choice is not None
        self.assertEqual(choice.modules, ["zh_cn", "app_info", "sd_loader", "game_2048"])

    def _setup_sd_dump_host(self):
        root = FIXTURES / "127"
        stock_c1 = (root / "component1.bin").read_bytes()
        ctx = hub.BundleContext(bytearray(stock_c1), bytearray((root / "component4.bin").read_bytes()))
        rx = bytearray(dat.word_swap(stock_c1))
        data_va = hub.BASE + hub.DATA_POOL_START
        data_blob, sym = sd_loader._build_data_blob(data_va)
        loader_info = sd_loader.install(
            rx,
            code_off=hub.CODE_POOL_START,
            data_va=data_va,
            sym=sym,
            ram_base=hub.RAM_STATE_START,
            profile=ctx.profile,
        )
        patched_c1 = bytearray(dat.word_swap(rx))
        patched_c1[hub.DATA_POOL_START : hub.DATA_POOL_START + len(data_blob)] = data_blob
        api_off = hub.DATA_POOL_START + sym["host_api_rel"]
        sd_loader.populate_host_api_table(patched_c1, api_off, ctx.profile, loader_info)
        app_bytes, meta = storage_dump.build_sd_dump_app_with_info()
        _, payload, _ = app_fmt.unpack_sd_app(app_bytes)
        return bytes(patched_c1), ctx.profile, loader_info, sym["host_api"], payload, meta

    def test_sd_dump_draw_osis_formats_16_bytes(self):
        patched_c1, _profile, loader_info, host_api_va, payload, meta = self._setup_sd_dump_host()
        osis_bytes = bytes.fromhex("0123456789abcdeffedcba98ffffffff")

        for spcc_byte, show_osis, expected in (
            (
                0x1E,
                0,
                [
                    ("SPCC: 1E  RD WR SE ID", storage_dump.SPCC_Y, storage_dump.COL_YELLOW, storage_dump.COL_BG),
                    ("OSIS: ** ** ** ** ** ** ** **", storage_dump.OSIS_Y1, storage_dump.COL_MUTED, storage_dump.COL_BG),
                    ("      ** ** ** ** ** ** ** **", storage_dump.OSIS_Y2, storage_dump.COL_MUTED, storage_dump.COL_BG),
                ],
            ),
            (
                0xFF,
                1,
                [
                    ("SPCC: FF  UNLOCKED", storage_dump.SPCC_Y, storage_dump.COL_GREEN, storage_dump.COL_BG),
                    ("OSIS: 01 23 45 67 89 AB CD EF", storage_dump.OSIS_Y1, storage_dump.COL_CYAN, storage_dump.COL_BG),
                    ("      FE DC BA 98 FF FF FF FF", storage_dump.OSIS_Y2, storage_dump.COL_CYAN, storage_dump.COL_BG),
                ],
            ),
        ):
            with self.subTest(spcc=hex(spcc_byte), show_osis=show_osis):
                class OsisMemoryBus(MemoryBus):
                    def read_u8(self, addr: int) -> int:
                        if addr == storage_dump.SPCC_ADDR:
                            return spcc_byte
                        if storage_dump.OSIS_ADDR <= addr < storage_dump.OSIS_ADDR + 16:
                            return osis_bytes[addr - storage_dump.OSIS_ADDR]
                        return super().read_u8(addr)

                mem = OsisMemoryBus(patched_c1, b"")
                for i, b in enumerate(payload):
                    mem.write_u8(app_fmt.APP_LOAD_BASE + i, b)
                bss_base = meta["bss_base"]
                mem.write_u32(bss_base + storage_dump.OFF_S_API, host_api_va)
                mem.write_u8(bss_base + storage_dump.OFF_S_OSIS_SHOW, show_osis)
                cpu = RxCpu(mem)
                ret_addr = 0xFFE00004
                cpu.r[0] = 0x7F000
                cpu.r[6], cpu.r[7], cpu.r[8], cpu.r[9] = 0x1111, 0x2222, 0x3333, 0x4444
                cpu.r[0] -= 4
                mem.write_u32(cpu.r[0], ret_addr)
                cpu.pc = app_fmt.APP_LOAD_BASE + meta["osis_pc"]

                text_va = hub.BASE + loader_info["text_pc"]
                drawn: list[tuple[str, int, int, int]] = []
                for _ in range(3000):
                    if cpu.pc == text_va:
                        ptr = cpu.r[1]
                        chars = bytearray()
                        while (b := mem.read_u8(ptr)) != 0:
                            chars.append(b)
                            ptr += 1
                        drawn.append((chars.decode("ascii"), cpu.r[2], cpu.r[3], cpu.r[4]))
                        cpu.pc = mem.read_u32(cpu.r[0])
                        cpu.r[0] += 4
                        continue
                    if cpu.pc == ret_addr:
                        break
                    cpu.step()

                self.assertEqual(cpu.pc, ret_addr)
                self.assertEqual(cpu.r[0], 0x7F000)
                self.assertEqual((cpu.r[6], cpu.r[7], cpu.r[8], cpu.r[9]), (0x1111, 0x2222, 0x3333, 0x4444))
                self.assertEqual(drawn, expected)

    def test_sd_dump_build_diag_probes_nor_spi_and_df_blank(self):
        for timeout in (False, True):
            with self.subTest(timeout=timeout):
                self._check_sd_dump_diag(timeout)

    def _check_sd_dump_diag(self, timeout):
        patched_c1, profile, _loader_info, host_api_va, payload, meta = self._setup_sd_dump_host()
        nonblank_blocks = {0, 7, 1023}

        class DiagMemoryBus(MemoryBus):
            def __init__(self, rom_bytes: bytes):
                super().__init__(rom_bytes, b"")
                self.pg4 = 0
                self.nor_autoselect = False
                self.nor_seq: list[tuple[int, int]] = []
                self.spi_rx = [0x1C, 0x30, 0x13]
                self.spi_idx = 0
                self.fentryr = 0
                self.fsaddr = 0
                self.fbcstat = 0
                self.dflctl = 0
                self.fwepror = 2
                self.fpckar = 0
                self.fastat = 0

            def write_u8(self, addr: int, val: int) -> None:
                bval = val & 0xFF
                if addr == storage_dump.REG_PORTG_PODR:
                    self.pg4 = (bval >> 4) & 1
                elif addr == storage_dump.REG_DFLCTL:
                    self.dflctl = bval
                elif addr == storage_dump.REG_FWEPROR:
                    self.fwepror = bval
                elif addr == storage_dump.FACI_CMD_AREA:
                    if bval == 0xD0:
                        if self.dflctl != 1 or self.fwepror != 1 or self.fpckar != 0x1E3C:
                            self.fastat = 0x10  # CMDLK
                        else:
                            blk = (self.fsaddr - 0x00100000) >> 6
                            self.fbcstat = 1 if blk in nonblank_blocks else 0
                elif addr == storage_dump.REG_SCIFA10_SCR + 2:
                    if bval == 0x9F:
                        self.spi_idx = 0
                super().write_u8(addr, bval)

            def write_u16(self, addr: int, val: int) -> None:
                wval = val & 0xFFFF
                if storage_dump.NOR_BASE <= addr < storage_dump.NOR_BASE + 0x1000:
                    off = addr - storage_dump.NOR_BASE
                    if wval == 0x00F0:
                        self.nor_autoselect = False
                        self.nor_seq.clear()
                    else:
                        self.nor_seq.append((off, wval))
                        if self.nor_seq[-3:] == [(0xAAA, 0xAA), (0x554, 0x55), (0xAAA, 0x90)]:
                            self.nor_autoselect = True
                    return
                if addr == storage_dump.FACI_BASE + 0x74:
                    self.fentryr = wval & 0xFF
                    return
                if addr == storage_dump.FACI_BASE + 0xD4:
                    self.fpckar = wval
                    return
                super().write_u16(addr, wval)

            def write_u32(self, addr: int, val: int) -> None:
                if addr == storage_dump.FACI_BASE + 0x20:
                    self.fsaddr = val
                    return
                super().write_u32(addr, val)

            def read_u8(self, addr: int) -> int:
                if storage_dump.SPCC_ADDR <= addr < storage_dump.SPCC_ADDR + 4:
                    return (0x1E, 0xFF, 0xFF, 0xFF)[addr - storage_dump.SPCC_ADDR]
                if addr == storage_dump.REG_SCIFA10_SCR + 6:
                    b = self.spi_rx[self.spi_idx] if self.spi_idx < len(self.spi_rx) else 0xFF
                    self.spi_idx += 1
                    return b
                if addr == storage_dump.FACI_BASE:
                    return self.fastat
                if addr == storage_dump.FACI_BASE + 0xC4:
                    return self.fbcstat
                if storage_dump.FCU_FW_SRC <= addr < storage_dump.FCU_FW_SRC + 0x1000:
                    return 0xA5
                return super().read_u8(addr)

            def read_u16(self, addr: int) -> int:
                if self.nor_autoselect and storage_dump.NOR_BASE <= addr < storage_dump.NOR_BASE + 0x40:
                    table = (
                        {0x00: 0x0001, 0x02: 0x227E, 0x1C: 0x2223, 0x1E: 0x2201}
                        if self.pg4
                        else {0x00: 0x0001, 0x02: 0x227E, 0x1C: 0x2222, 0x1E: 0x2201}
                    )
                    return table.get(addr - storage_dump.NOR_BASE, 0xFFFF)
                if addr == storage_dump.REG_SCIFA10_SCR + 4:
                    if timeout and self.spi_idx >= 1:
                        return 0x0040  # TX ready, RX never becomes ready
                    return 0x0042  # TEND | RDF ready
                if addr == storage_dump.FACI_BASE + 0x74:
                    return self.fentryr
                return super().read_u16(addr)

            def read_u32(self, addr: int) -> int:
                if addr == storage_dump.SPCC_ADDR:
                    return 0x1EFFFFFF
                if addr == storage_dump.FACI_BASE + 0x70:
                    return 0x00008000  # FSTATR.FRDY = 1
                return super().read_u32(addr)

        mem = DiagMemoryBus(patched_c1)
        for i, b in enumerate(payload):
            mem.write_u8(app_fmt.APP_LOAD_BASE + i, b)
        bss_base = meta["bss_base"]
        mem.write_u32(bss_base + storage_dump.OFF_S_API, host_api_va)
        cpu = RxCpu(mem)
        ret_addr = 0xFFE00004
        cpu.r[0] = 0x7F000
        cpu.r[0] -= 4
        mem.write_u32(cpu.r[0], ret_addr)
        cpu.pc = app_fmt.APP_LOAD_BASE + meta["diag_pc"]

        stub_fns = {
            hub.BASE + profile.fn_spi_init,
            hub.BASE + profile.fn_spi_reset,
            hub.BASE + profile.fn_spi_pin_a,
            hub.BASE + profile.fn_spi_pin_b,
        }
        for _ in range(400000):
            if cpu.pc in stub_fns:
                cpu.pc = mem.read_u32(cpu.r[0])
                cpu.r[0] += 4
                continue
            if cpu.pc == ret_addr:
                break
            cpu.step()

        self.assertEqual(cpu.pc, ret_addr)
        self.assertEqual(cpu.r[0], 0x7F000)
        self.assertEqual(mem.pg4, 0)
        self.assertFalse(mem.nor_autoselect)
        self.assertEqual(mem.fentryr, 0)
        self.assertEqual(mem.dflctl, 1)
        self.assertEqual(mem.fpckar, 0x1E3C)
        self.assertEqual(mem.fwepror, 2)

        copy_buf = bss_base + storage_dump.OFF_COPY_BUF
        diag = bytes(mem.read_u8(copy_buf + i) for i in range(storage_dump.DIAG_SIZE))
        self.assertEqual(diag[0:8], b"ID52DIAG")
        self.assertEqual(unpack_from(">II", diag, 8), (storage_dump.APP_VER, 0x1EFFFFFF))
        self.assertEqual(unpack_from(">4H", diag, 0x10), (0x0001, 0x227E, 0x2222, 0x2201))
        self.assertEqual(unpack_from(">4H", diag, 0x18), (0x0001, 0x227E, 0x2223, 0x2201))
        self.assertEqual(diag[0x20:0x24], bytes([0x1C, 0, 0, 1] if timeout else [0x1C, 0x30, 0x13, 0]))
        self.assertEqual(mem.read_u8(bss_base + storage_dump.OFF_S_DIAG_SPI), int(timeout))
        self.assertEqual(unpack_from(">II", diag, 0x24), (0, 3))
        bitmap = diag[0x40:0xC0]
        set_bits = {i for i in range(1024) if (bitmap[i >> 3] >> (i & 7)) & 1}
        self.assertEqual(set_bits, nonblank_blocks)

    def test_sd_dump_render_diag_warnings(self):
        patched_c1, _profile, _loader_info, _api, payload, meta = self._setup_sd_dump_host()
        cases = (
            (0, 0, "ALL FILES SAVED TO SD!", storage_dump.COL_GREEN, None),
            (1, 0, "DONE (WITH SKIPS)", storage_dump.COL_YELLOW, "SKIPPED: SPI_NOR"),
            (0, 2, "DONE (WITH SKIPS)", storage_dump.COL_YELLOW, "SKIPPED: DF_DIAG"),
            (1, 2, "DONE (WITH SKIPS)", storage_dump.COL_YELLOW, "SKIPPED: SPI_NOR, DF_DIAG"),
        )
        for spi_err, df, expected_title, expected_col, expected_skip in cases:
            with self.subTest(spi_err=spi_err, df=df):
                mem = MemoryBus(patched_c1, b"")
                for i, b in enumerate(payload):
                    mem.write_u8(app_fmt.APP_LOAD_BASE + i, b)
                bss, api = meta["bss_base"], 0x70000
                mem.write_u32(bss + storage_dump.OFF_S_API, api)
                mem.write_u8(bss + storage_dump.OFF_S_STATE, storage_dump.ST_DONE)
                mem.write_u8(bss + storage_dump.OFF_S_SPI_ERR, spi_err)
                mem.write_u8(bss + storage_dump.OFF_S_DIAG_DF, df)
                functions = {}
                for i, off in enumerate((storage_dump.API_FN_FILL_STRIP, storage_dump.API_FN_BLIT_STRIP,
                                         storage_dump.API_FN_DRAW_TEXT)):
                    functions[0x71000 + i * 4] = off
                    mem.write_u32(api + off, 0x71000 + i * 4)
                mem.write_u32(api + storage_dump.API_LCD_BUF_ADDR, 0x50000)
                cpu = RxCpu(mem)
                cpu.r[0] = 0x7EFFC
                mem.write_u32(cpu.r[0], 0xFFE00004)
                cpu.r[1] = api
                cpu.pc = app_fmt.APP_LOAD_BASE + meta["render_pc"]
                drawn = []
                for _ in range(100000):
                    if cpu.pc == 0xFFE00004:
                        break
                    if cpu.pc in functions:
                        if functions[cpu.pc] == storage_dump.API_FN_DRAW_TEXT:
                            ptr = cpu.r[1]
                            chars = bytearray()
                            for _ in range(128):
                                b = mem.read_u8(ptr)
                                if not b:
                                    break
                                chars.append(b)
                                ptr += 1
                            else:
                                self.fail("Unterminated draw text")
                            drawn.append((chars.decode("ascii"), cpu.r[2], cpu.r[3]))
                        cpu.pc = mem.read_u32(cpu.r[0])
                        cpu.r[0] += 4
                    else:
                        cpu.step()
                self.assertEqual(cpu.pc, 0xFFE00004)
                self.assertIn((expected_title, storage_dump.STATUS_TITLE_Y, expected_col), drawn)
                self.assertFalse(any(row[0].startswith("WARN:") for row in drawn))
                skipped = [row for row in drawn if row[0].startswith("SKIPPED:")]
                self.assertEqual(
                    skipped,
                    [(expected_skip, storage_dump.STATUS_SUB_Y, storage_dump.COL_YELLOW)] if expected_skip else [],
                )

    def test_sd_dump_mode_manifests(self):
        targets = storage_dump.DUMP_TARGETS
        self.assertEqual(storage_dump.NVM_TARGET_COUNT, 10)
        self.assertEqual(storage_dump.MASK_NVM, 0x03FF)
        self.assertEqual(storage_dump.MASK_ALL, 0x1FFF)
        self.assertEqual([t.filename for t in targets], [
            "DIAG.BIN", "OPT_MEM.BIN", "FCU_FW.BIN", "DATAFLSH.BIN", "EEPROM.BIN",
            "CODE_LO.BIN", "CODE_HI.BIN", "NOR_P0.BIN", "NOR_P1.BIN", "SPI_NOR.BIN",
            "RX_RAM.BIN", "ECCRAM.BIN", "EXT_SRAM.BIN",
        ])
        self.assertEqual([t.size for t in targets], [
            0xC0, 0x40, 0x1000, 0x10000, 0x40000, 0x200000,
            0x200000, 0x1000000, 0x1000000, 0x80000, 0x80000, 0x8000, 0x200000,
        ])
        self.assertEqual(sum(t.size for t in targets[:10]), storage_dump.TOTAL_NVM_BYTES)
        self.assertEqual(sum(t.size for t in targets), storage_dump.TOTAL_DUMP_BYTES)
        self.assertEqual(storage_dump.TOTAL_DUMP_BYTES - storage_dump.TOTAL_NVM_BYTES, 0x288000)
        blob, symbols = storage_dump._build_rodata(0x100000)
        for idx, t in enumerate(targets):
            offset = symbols[f"row_{idx}"] - 0x100000
            row_txt = blob[offset:blob.index(0, offset)].decode("ascii")
            self.assertIn(t.filename, row_txt)
            self.assertLessEqual(len(row_txt), 44)

    def test_plugin_languages_with_and_without_chinese(self):
        def read(slot):
            address = unpack_from(">I", self.rom, slot)[0] - hub.BASE
            raw = bytes(self.rom[address:self.rom.index(0, address)])
            return text.decode_text(raw, self.ctx.zh_mapping)

        for chinese in (False, True):
            with self.subTest(chinese=chinese):
                modules = ["screensaver", "mem_scope", "game_2048", "app_info"]
                root = self.build(127, (["zh_cn"] if chinese else []) + modules)
                title = self.ctx.node_tbl_off + (self.ctx.profile.scr_count - 1) * 32
                self.assertEqual(read(title + 12), "App Hub")
                self.assertEqual(read(title + 24), "扩展模块" if chinese else "App Hub")
                count = self.ctx.node_tbl_off + (root[0][1] - 1) * 32
                self.assertEqual(read(count + 24), "已装模块: 5/6" if chinese else "Modules: 4/6")
                item = screensaver.TABLE + self.ctx.profile.settings_count * 68
                self.assertEqual(read(item + 44), "Screen Saver")
                self.assertEqual(read(item + 56), "屏幕保护" if chinese else "Screen Saver")
                for i, minute in enumerate((0, 1, 2, 5, 15, 30, 60)):
                    en = f"{minute}min" if minute else "OFF"
                    zh = f"{minute}分钟" if minute else "关"
                    self.assertEqual(read(screensaver.OPTIONS + 4 * i), en)
                    self.assertEqual(read(screensaver.OPTIONS + 4 * (7 + i)), zh if chinese else en)

                game = next(d for d in self.ctx.descriptors if d.slug == "game_2048")
                start = game.nor_res_addr - hub.NOR_BASE + hub.NOR_RES_HDR_SIZE
                payload = bytes(self.ctx.comp4[start:start + game.nor_res_size - hub.NOR_RES_HDR_SIZE])
                base_raw = game_2048.build_raw_sprites()
                base_packed = game_2048.build_sprites()
                if not chinese:
                    self.assertEqual(payload, base_packed)
                else:
                    self.assertGreater(len(payload), len(base_packed))
                    # First 35 sprite entries decode identically to the English base sprites.
                    sizes = (
                        [game_2048.TILE_SIZE * game_2048.TILE_SIZE] * game_2048.NUM_TILES
                        + [game_2048.DIGIT_W * game_2048.DIGIT_H] * 10
                        + [game_2048.BRD_H_W * game_2048.BRD_H_H] * 2
                        + [game_2048.BRD_V_W * game_2048.BRD_V_H] * 2
                        + [game_2048.TITLE_W * game_2048.TITLE_H]
                        + [game_2048.CARD_W * game_2048.CARD_H] * 2
                        + [game_2048.BTN_W * game_2048.BTN_H]
                        + [game_2048.HINT_W * game_2048.HINT_H]
                        + [game_2048.MENU_ICO_W * game_2048.MENU_ICO_H, game_2048.MENU_LBL_W * game_2048.MENU_LBL_H] * 2
                    )
                    for idx, px_count in enumerate(sizes):
                        self.assertEqual(game_2048.unpack_sprite_entry(payload, idx, px_count), base_raw[idx])
                    # Localized sidebar entries (35..38) differ from English (27..30).
                    sb_sizes = [
                        game_2048.CARD_W * game_2048.CARD_H,
                        game_2048.CARD_W * game_2048.CARD_H,
                        game_2048.BTN_W * game_2048.BTN_H,
                        game_2048.HINT_W * game_2048.HINT_H,
                    ]
                    for i, px_count in enumerate(sb_sizes):
                        zh = game_2048.unpack_sprite_entry(payload, game_2048.IDX_ZH_SIDEBAR + i, px_count)
                        self.assertNotEqual(zh, base_raw[game_2048.IDX_SCORE_CARD + i])
