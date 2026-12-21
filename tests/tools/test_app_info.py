"""Read back the native menus from the patched component, including their displayed sizes."""

import unittest
from struct import unpack_from

from tools._id52 import text
from tools.analysis.paths import FIXTURES
from tools.apps import app_hub as hub, app_info, game_2048, screensaver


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

    def test_only_app_info_includes_its_own_menu_and_relocated_tables(self):
        root = self.build(123, None, direct_installers=[app_info.install_bundle])
        self.assertEqual([kind for kind, _ in root], [1, 2, 2, 2, 2, 2, 1, 2, 2, 1])
        usage = self.labels(root[0])
        self.assertEqual(usage[1], "Code: 0")
        self.assertEqual(usage[2], f"Data: {self.ctx.data_cursor - hub.DATA_POOL_START:,}")
        self.assertEqual(usage[8], f"Data: {hub.DATA_POOL_END - self.ctx.data_cursor:,}")
        self.assertEqual(usage[9], "NOR: 1,310,704")
        allocated = self.ctx.data_cursor - (self.ctx.descriptors[-1].code_start - hub.BASE)
        self.assertEqual(self.labels(root[6])[1:], [f"Flash: {allocated:,} B", "NOR: 0 B", "RAM: 0 B"])
        self.assertEqual(
            self.labels(root[9]),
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
        self.assertEqual(self.labels(root[4])[1:], ["Flash: 4,096 B", "NOR: 0 B", "RAM: 496 B"])
        self.assertEqual(self.labels(root[5])[1:], ["Flash: 2,048 B", "NOR: 188,416 B", "RAM: 36 B"])
        usage = self.labels(root[0])
        self.assertEqual(usage[3:6], ["NOR: 245,760", "State RAM: 36", "Fixed RAM: 512"])
        self.assertEqual(usage[9:], ["NOR: 1,064,944", "State RAM: 2,012", "Fixed RAM: 0"])

    def test_sd_dump_menu_and_allocations(self):
        root = self.build(127, ["sd_dump", "app_info"])
        self.assertEqual([kind for kind, _ in root], [1, 2, 2, 2, 2, 2, 1, 1, 2, 1])
        self.assertEqual(self.labels(root[7])[0], "Start Dump")
        self.assertEqual(self.labels(root[7])[2:], ["Flash: 5,616 B", "NOR: 0 B", "RAM: 28 B"])
        usage = self.labels(root[0])
        self.assertEqual(usage[3], "NOR: 0")
        self.assertEqual(usage[4], "State RAM: 28")

    def test_resolve_modules_requires_app_info_and_at_least_one_optional(self):
        installers = hub.resolve_modules(["screensaver"])
        self.assertEqual(installers, [screensaver.install_bundle, app_info.install_bundle])
        with self.assertRaisesRegex(ValueError, "Cannot skip required"):
            hub.resolve_modules(["all"], skip=["app_info"])
        with self.assertRaisesRegex(ValueError, "At least one optional module"):
            hub.resolve_modules(["app_info"])
        with self.assertRaisesRegex(ValueError, "At least one optional module"):
            hub.resolve_modules(["all"], skip=["zh_cn", "screensaver", "mem_scope", "game_2048", "sd_dump"])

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
                count = screensaver.TABLE + root[1][1] * 68
                self.assertEqual(read(count + 56), "已装模块: 5/6" if chinese else "Modules: 4/6")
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
                original = game_2048.build_sprites()
                self.assertEqual(self.ctx.comp4[start:start + len(original)], original)
                extra = game.nor_res_size - hub.NOR_RES_HDR_SIZE - len(original)
                sidebar = game_2048.TH_MENU_ICO_NORM - game_2048.TH_SCORE_CARD
                self.assertEqual(extra, sidebar if chinese else 0)
                if chinese:
                    self.assertNotEqual(self.ctx.comp4[start + len(original):start + len(original) + extra],
                                        original[game_2048.TH_SCORE_CARD:game_2048.TH_MENU_ICO_NORM])
