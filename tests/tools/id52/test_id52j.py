"""ID-52 1.27 日版的副控空槽与菜单地址。"""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from tools._id52 import catalog, dat, pack, preview, text, unpack, update
from tools._id52.runtime import create_directory
from tools.analysis.paths import FIXTURES
from tools.analysis.research import screenshots
from tools.apps import app_hub, zh_cn
from tools.apps.zh_cn.patcher import resolve_targets

STOCK = Path(__file__).resolve().parents[3] / "52J127.dat"


class EmptySubCpuTests(unittest.TestCase):
    def test_only_sub_cpu_with_zero_version_and_padding_can_be_empty(self):
        images = [b"main", b"", b"dsp", b"resources"]
        versions = ["1.00"] * 7
        with self.assertRaisesRegex(ValueError, "component2"):
            dat.pack(images, versions)
        versions[1] = "\0" * 8
        raw = dat.pack(images, versions)
        pairs, report = dat.unpack(raw)
        self.assertEqual([image for _, image in pairs], images)
        slot = report["components"][1]["offset"]
        self.assertEqual(raw[slot:slot + 16], bytes(16))
        for pos in (4 + dat.FIELD_SIZE, slot, slot + 15):
            bad = bytearray(raw)
            bad[pos] = 1
            with self.subTest(pos=pos), self.assertRaisesRegex(ValueError, "component2"):
                dat.unpack(bytes(bad))
        for index in (0, 2, 3):
            bad_images = images.copy()
            bad_images[index] = b""
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, f"component{index + 1}"):
                dat.pack(bad_images, versions)


@unittest.skipUnless(STOCK.is_file(), "缺少 52J127.dat")
class ID52JapaneseTests(unittest.TestCase):
    def test_extract_and_pack_preserve_stock(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp, redirect_stdout(io.StringIO()) as output:
            root = Path(tmp)
            self.assertEqual(unpack.main([str(STOCK), tmp]), 0)
            self.assertNotIn("\0", output.getvalue())
            manifest = json.loads((root / "manifest.json").read_text())
            self.assertEqual(manifest["header_versions"][1], "\0" * 8)
            self.assertEqual(manifest["artifacts"]["component2.bin"], {"bin": {"file": "component2.bin", "size": 0}})
            self.assertEqual((root / "component2.bin").read_bytes(), b"")
            self.assertFalse((root / "component2.elf").exists())
            out = root / "roundtrip.dat"
            self.assertEqual(pack.main(["--base", str(STOCK), "--src", tmp, "--out", str(out)]), 0)
            self.assertEqual(out.read_bytes(), STOCK.read_bytes())

    def test_runtime_and_update_preserve_sub_cpu(self):
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            root = Path(tmp) / "radio"
            create_directory(STOCK, root)
            manifest = json.loads((root / "runtime.json").read_text())
            self.assertEqual(manifest["components"][1]["size"], 0)
            self.assertEqual((root / "sub-code.bin").read_bytes(), b"\xff" * 0x10000)
        pairs, report = dat.unpack(STOCK.read_bytes())
        incoming = [data for _, data in pairs]
        installed = incoming.copy()
        installed[1] = b"existing sub-cpu"
        versions = report["header_versions"].copy()
        versions[1] = "3.02"
        result, fields = update.apply_update(installed, versions, incoming, report["header_versions"])
        self.assertEqual(result, installed)
        self.assertEqual(fields, versions)

    def test_translation_keeps_distinct_title_and_label_slots(self):
        pairs, report = dat.unpack(STOCK.read_bytes())
        rom, nor = pairs[0][1], pairs[3][1]
        sha = report["input_sha256"]
        self.assertIn(sha, app_hub.SUPPORTED_ZH_CN_SHA256)
        cat = catalog.build_catalog(rom, STOCK, sha, component4=nor)
        words = zh_cn.load_translations(zh_cn.DEFAULT_WORDS)
        targets, shared, empty, skipped = resolve_targets(cat, words, rom)
        self.assertEqual(empty, 0x5B99F)
        self.assertEqual(skipped, [])
        self.assertEqual(targets[0x54A96]["refs"][0]["where"], "page[0].jp_title")
        self.assertEqual(targets[0x54AA6]["refs"][0]["where"], "page[0].jp_label")
        for address in (0x54A96, 0x54AA6):
            self.assertEqual(targets[address]["zh"], "频差/亚音设置")
        self.assertEqual(len(targets), 1413)
        self.assertEqual(len(shared), 151)
        for slot in (0x29FEC, 0x2A100, 0x2FC54):
            self.assertEqual(shared[slot]["zh"], "频差")
        with self.assertRaises(zh_cn.BuildError):
            resolve_targets(cat, {"0x12345": ("受信", "错误位置")}, rom)
        with self.assertRaises(zh_cn.BuildError):
            resolve_targets(cat, {"0x533ff": ("不存在", "错误原文")}, rom)

    def test_rx_ui_literals_only_change_the_three_text_slots(self):
        pairs, report = dat.unpack(STOCK.read_bytes())
        rom = pairs[0][1]
        cat = catalog.build_catalog(rom, STOCK, report["input_sha256"], component4=pairs[3][1])
        expected = {
            0x533FF: (0x7AC4F, "グループ", "组"),
            0x53457: (0x7BFBF, "最新(MAIN)", "最新(主)"),
            0x534B0: (0x7ECEB, "受信", "接收"),
        }
        words = zh_cn.load_translations(zh_cn.DEFAULT_WORDS)
        selected = {hex(off): words[hex(off)] for off in expected}
        targets, shared, _, skipped = resolve_targets(cat, selected, rom)
        self.assertEqual(skipped, [])
        self.assertEqual(shared, {})
        self.assertEqual(targets.keys(), expected.keys())
        mapping = {ch: text.USER_AREA + i for i, ch in enumerate("组最新主接收")}
        patched = bytearray(rom)
        written, skipped = zh_cn.apply_patches(patched, targets, mapping, zh_cn.pointer_table_words(cat))
        self.assertEqual(skipped, [])
        self.assertEqual(len(written), 3)
        for row in written:
            off = int(row["offset"], 16)
            pc, jp, zh = expected[off]
            self.assertEqual(row["rx_pc"], hex(pc))
            self.assertEqual(row["pointer_owners"], 0)
            self.assertEqual(row["jp"], jp)
            self.assertEqual(text.decode_text(catalog.read_cstr(patched, off) or b"", mapping), zh)
            end = off + len(jp.encode("cp932")) + 1
            patched[off:end] = rom[off:end]
        self.assertEqual(patched, rom)

        # 保留原始地址字节，单独破坏 MOV.L 操作码，不能仅靠命中立即数写入。
        patched[0x7AC4F ^ 3] = 0
        group = {"0x533ff": selected["0x533ff"]}
        missing, _, _, skipped = resolve_targets(cat, group, bytes(patched))
        self.assertEqual(missing, {})
        self.assertEqual([row["offset"] for row in skipped], ["0x533ff"])
        with self.assertRaisesRegex(zh_cn.BuildError, "RX 引用"):
            zh_cn.apply_patches(patched, targets, mapping)

        # 新增一处引用，分别覆盖同址和共用后缀两种情况。
        for target in (0x533FF, 0x53401):
            patched = bytearray(rom)
            insn = b"\xfb\x22" + (dat.COMPONENT1_BASE + target).to_bytes(4, "little")
            for i, b in enumerate(insn):
                patched[(0x190001 + i) ^ 3] = b
            with self.subTest(target=target), self.assertRaisesRegex(zh_cn.BuildError, "RX 文本引用"):
                resolve_targets(cat, group, bytes(patched))

    def test_nonuniform_relocation_and_lost_structured_reference(self):
        pairs, report = dat.unpack(STOCK.read_bytes())
        rom = bytearray(pairs[0][1])
        words: dict[str, str | tuple[str, str]] = {"0x54aa2": ("DUP/トーン設定", "标题"), "0x54ab2": ("DUP/トーン設定", "入口")}

        def redirect(word, offset):
            rom[word:word + 4] = (dat.COMPONENT1_BASE + offset).to_bytes(4, "big")

        def resolve():
            cat = catalog.build_catalog(bytes(rom), STOCK, report["input_sha256"], component4=pairs[3][1])
            return resolve_targets(cat, words, bytes(rom))

        for word, offset in ((0x26D60, 0x190060), (0x26D64, 0x190010)):
            raw = catalog.string_slot(pairs[0][1], word)["raw"] + b"\0"
            rom[offset:offset + len(raw)] = raw
            redirect(word, offset)
        targets, _, _, skipped = resolve()
        self.assertEqual(skipped, [])
        self.assertEqual({k: v["zh"] for k, v in targets.items()}, {0x190060: "标题", 0x190011: "入口"})
        redirect(0x26D60, 0x190011)
        with self.assertRaisesRegex(zh_cn.BuildError, "指针组不符"):
            resolve()

    def test_display_and_time_reference_use_firmware_pointers(self):
        pairs, _ = dat.unpack(STOCK.read_bytes())
        rom = pairs[0][1]
        display = preview.resolve_spec(preview.load_spec(screenshots.DISPLAY_SPEC), rom)
        self.assertEqual(pairs[3][1], (FIXTURES / "127/component4.bin").read_bytes())
        self.assertEqual(display["title"]["slot_offset"], 0x55080)
        self.assertEqual(display["rows"][0]["jp_offset"], 0x57A77)
        self.assertEqual(display["retained_noncontiguous"][-1]["jp_text"], "システム言語")
        reference = json.loads(screenshots.REFERENCE.read_text(encoding="utf-8"))
        source = screenshots.verify_time_set_source(rom, reference)
        self.assertEqual(source["parent_menu_item"]["jp_offset"], "0x5510c")
        self.assertEqual([(r["en_offset"], r["jp_offset"]) for r in source["verified"]], [
            ("0x550f0", "0x55103"), ("0x55120", "0x5512a"), ("0x57f39", "0x57f4a"),
            ("0x57f56", "0x57f61"), ("0x57f6f", "0x57f7e"),
        ])
        with tempfile.TemporaryDirectory(prefix="id52-test-") as tmp:
            root = Path(tmp)
            for name, data in pairs:
                (root / name).write_bytes(data)
            screens = screenshots.check_menu_screen(
                FIXTURES / "inventory/basic-ui-001.png", components=root,
                patched=FIXTURES / "zh/component4.patched.bin", mapping_path=FIXTURES / "zh/glyphs.json",
                multipage=FIXTURES / "inventory/ui-002.png",
            )
            self.assertEqual(screens["validation"]["status"], "pass", screens["validation"]["errors"])
            self.assertTrue(screens["time_set_full_screen"]["pdf_rgb565_export_model"]["full_screen_exact_match"])
