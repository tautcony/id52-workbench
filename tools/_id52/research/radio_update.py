"""ID-52A/E 更新流、NOR 扇区及启动版本审计模拟。"""

# Derived from ID52Mod src/id52mod/beta_firmware.py at 270e023.
# Copyright (c) 2026 Sergey Cheptsov and ID52Mod contributors.
# Distributed under the MIT license. See THIRD_PARTY_NOTICES.md.

from dataclasses import dataclass
import hashlib

from .. import dat
from ..update import BANKS

COMP1_SIZE = 0x200000
COMP4_SIZE = 0x1000000

COMP1_MIN_FLOOR_OFFSET = 0x000009       # 8 B, b"3.31    " (checked by 0xffeacf8b)
COMP1_EDITION_TAG_OFFSET = 0x000012     # 10 B, b"CTCSS AGC\0" (checked by 0xffeac805)
COMP1_MAIN_VER_OFFSET = 0x000024        # 8 B, b"4.01    " (compared against 0xffe00009)

COMP1_AUDIT_BANK2_MARKER_OFFSET = 0x05443E  # b"DX3867 V1.00    "
COMP1_AUDIT_BANK1_MARKER_OFFSET = 0x05444F  # b"DX3867 V3.31    "
COMP1_AUDIT_BANK0_MARKER_OFFSET = 0x054460  # b"DX3867 V1.80    "
COMP1_DISPLAY_BANK0_MARKER_OFFSET = 0x05B5E8  # b"DX3867 V1.80    "

COMP1_BOOT_BLOCK_OFFSET = 0x1FE000

EXTROM_SECTOR_SIZE = 0x20000
EXTROM_BANKS = tuple((bank, field, 1 << (3 - bank), start // EXTROM_SECTOR_SIZE,
                      end // EXTROM_SECTOR_SIZE - 1, marker)
                     for bank, (field, marker, start, end) in enumerate(BANKS))
MAIN_FLASH_BLOCK_32K = 0x8000
MAIN_FLASH_BLOCK_8K = 0x2000


class RadioAutokey:
    """按 0xffe9f339、0xffe9f379 分块解密并保留反馈状态。"""

    def __init__(self, feedback: int, counter: int = 0x43):
        self.feedback = feedback & 0xFF
        self.counter = counter & 0xFF

    def decrypt_into(self, data: bytes | bytearray) -> bytes:
        out = bytearray(len(data))
        fb = self.feedback
        cnt = self.counter
        for idx, cipher in enumerate(data):
            plain = ((fb + cnt) & 0xFF) ^ cipher
            out[idx] = plain
            fb = plain
            cnt = (cnt + 1) & 0xFF
        self.feedback = fb
        self.counter = cnt
        return bytes(out)


class RadioLzss:
    """按 0xffeb6bf7、0xffeb6c13 逐块解压，跨读取保留字典及标志位。"""

    def __init__(self):
        self.ring = bytearray(4096)
        self.cursor = 0xFEE
        self.flags = 0
        self.have_flag_bit = 0

    def decompress_chunk(self, src: bytes | bytearray, max_out: int) -> tuple[bytes, int]:
        """返回解码字节与消费长度。末尾回引用最多可超出目标长度 17 字节。"""
        out = bytearray()
        pos = 0
        rem = len(src)
        while rem > 0:
            if self.have_flag_bit == 0:
                self.flags >>= 1
                if (self.flags & 0x100) == 0:
                    self.flags = src[pos] | 0xFF00
                    pos += 1
                    rem -= 1
                self.have_flag_bit = 1
            if self.flags & 1:
                if rem == 0:
                    break
                val = src[pos]
                pos += 1
                rem -= 1
                out.append(val)
                self.ring[self.cursor] = val
                self.cursor = (self.cursor + 1) & 0xFFF
            else:
                if rem < 2:
                    break
                lo = src[pos]
                hi = src[pos + 1]
                pos += 2
                rem -= 2
                start = lo | ((hi & 0xF0) << 4)
                count = (hi & 0x0F) + 3
                for j in range(count):
                    val = self.ring[(start + j) & 0xFFF]
                    out.append(val)
                    self.ring[self.cursor] = val
                    self.cursor = (self.cursor + 1) & 0xFFF
            self.have_flag_bit = 0
            if len(out) >= max_out:
                break
        return bytes(out), pos


@dataclass
class RadioFlashState:
    """记录更新涉及的主控、资源和副控版本状态。"""

    component1: bytes
    component4: bytes
    sub_version: bytes = b"3.02-E00"
    dsp_version: bytes = b"3.61-000"

    @classmethod
    def from_dat(cls, dat_raw: bytes) -> "RadioFlashState":
        images, _ = dat.unpack(dat_raw)
        by_name = dict(images)
        fields = dat.parse_header(dat_raw)["fields_raw"]
        return cls(
            component1=bytes(by_name["component1.bin"]),
            component4=bytes(by_name["component4.bin"]),
            sub_version=fields[1],
            dsp_version=fields[2],
        )


def post_boot_version_audit(state: RadioFlashState) -> dict:
    """检查启动版本审计 0xffead7c2 与显示资源版本 0xfff2b921。"""
    c1 = state.component1
    c4 = state.component4
    expected_sub = c1[0x05442C:0x054434]
    expected_dsp = c1[0x054435:0x05443D]
    expected_b2 = c1[COMP1_AUDIT_BANK2_MARKER_OFFSET:COMP1_AUDIT_BANK2_MARKER_OFFSET + 16]
    expected_b1 = c1[COMP1_AUDIT_BANK1_MARKER_OFFSET:COMP1_AUDIT_BANK1_MARKER_OFFSET + 16]
    expected_b0 = c1[COMP1_AUDIT_BANK0_MARKER_OFFSET:COMP1_AUDIT_BANK0_MARKER_OFFSET + 16]
    expected_display_b0 = c1[COMP1_DISPLAY_BANK0_MARKER_OFFSET:COMP1_DISPLAY_BANK0_MARKER_OFFSET + 16]

    actual_b2 = c4[0xF9FFF0:0xFA0000]
    actual_b1 = c4[0xEFFFF0:0xF00000]
    actual_b0 = c4[0x01FFF0:0x020000]

    flags = {
        "sub_mismatch": state.sub_version != expected_sub,
        "dsp_mismatch": state.dsp_version != expected_dsp,
        "bank2_mismatch": actual_b2 != expected_b2,
        "bank1_mismatch": actual_b1 != expected_b1,
        "bank0_mismatch": actual_b0 != expected_b0,
        "display_bank0_mismatch": actual_b0 != expected_display_b0,
    }
    return {
        "passed": not any(flags.values()),
        "flags": flags,
        "bank0_expected": expected_b0.decode("ascii", errors="replace"),
        "bank0_display_expected": expected_display_b0.decode("ascii", errors="replace"),
        "bank0_actual": actual_b0.decode("ascii", errors="replace"),
        "bank1_expected": expected_b1.decode("ascii", errors="replace"),
        "bank1_actual": actual_b1.decode("ascii", errors="replace"),
    }


def _changed_main_blocks(old_c1: bytes, new_c1: bytes) -> list[dict]:
    """按 0x0007d3b3 的 32 KiB 和 8 KiB 擦写块比较主控镜像。"""
    blocks = []
    offset = 0
    while offset < COMP1_SIZE:
        size = MAIN_FLASH_BLOCK_32K if offset < 0x1F0000 else MAIN_FLASH_BLOCK_8K
        if old_c1[offset:offset + size] != new_c1[offset:offset + size]:
            blocks.append({
                "offset": f"0x{offset:06x}",
                "address": f"0x{0xFFE00000 + offset:08x}",
                "size": size,
                "is_boot_block": offset >= COMP1_BOOT_BLOCK_OFFSET,
            })
        offset += size
    return blocks


def simulate_radio_update(dat_raw: bytes, installed: RadioFlashState) -> tuple[RadioFlashState, dict]:
    """校验 DAT 字节并模拟主控与外部 NOR 更新。"""
    if len(dat_raw) < 0x200:
        raise ValueError("DAT is smaller than the 512-byte header table read (0xffead59c)")
    header = dat.parse_header(dat_raw)
    fields = header["fields_raw"]
    dirty = [1] * 7
    if fields[1] == installed.sub_version:
        dirty[1] = 0
    if fields[2] == installed.dsp_version:
        dirty[2] = 0
    for _, field_idx, _, _, _, marker_off in EXTROM_BANKS:
        if fields[field_idx] == installed.component4[marker_off + 8:marker_off + 16]:
            dirty[field_idx] = 0

    if dirty[1] or dirty[2]:
        raise ValueError("界面汉化更新须保留副控与 DSP 的版本字段")

    # Stage 3: 50-byte Component 1 prefix decode in validate_dat_header_trailer (0xffeacb30..0xffeacbb7).
    prefix_cipher = dat_raw[dat.HEADER_SIZE:dat.HEADER_SIZE + 0x32]
    if len(prefix_cipher) != 0x32:
        raise ValueError("Stage 3 (0xffeacb6e): short read on Component 1 50-byte prefix (0xed)")
    prefix_plain = RadioAutokey(sum(fields[0]) & 0xFF, 0x43).decrypt_into(prefix_cipher)
    prefix_decoded, _ = RadioLzss().decompress_chunk(prefix_plain, 0x32)
    if len(prefix_decoded) < 0x2C:
        raise ValueError(
            f"Stage 3 (0xffeacbb3): 50-byte prefix decoded only {len(prefix_decoded)} bytes (< 44)"
        )

    # Stage 4: Edition tag check (0xffeac805).
    incoming_tag = prefix_decoded[COMP1_EDITION_TAG_OFFSET:COMP1_EDITION_TAG_OFFSET + 10]
    installed_tag = installed.component1[COMP1_EDITION_TAG_OFFSET:COMP1_EDITION_TAG_OFFSET + 10]
    if incoming_tag != installed_tag:
        raise ValueError(
            f"Stage 4 (0xffeac805): edition tag mismatch {incoming_tag!r} vs {installed_tag!r} (0xf2)"
        )

    # Stage 5: Minimum version floor check (0xffeacbd3 -> 0xffeacf8b).
    incoming_main_ver = prefix_decoded[COMP1_MAIN_VER_OFFSET:COMP1_MAIN_VER_OFFSET + 8]
    installed_floor = installed.component1[COMP1_MIN_FLOOR_OFFSET:COMP1_MIN_FLOOR_OFFSET + 8]
    if incoming_main_ver < installed_floor:
        raise ValueError(
            f"Stage 5 (0xffeacf8b): incoming {incoming_main_ver!r} < installed floor {installed_floor!r} (0xf2)"
        )

    if dat_raw[-2:] != dat.TRAILER:
        raise ValueError(f"Stage 6 (0xffeac780): trailer mismatch {dat_raw[-2:].hex()} != 3867 (0xf2)")

    comp_entries = header["sizes"]
    offsets = []
    pos = dat.HEADER_SIZE
    for i, (stored_size, decoded_size) in enumerate(comp_entries):
        if stored_size == 0 or not 0 < decoded_size <= (32 * 1024 * 1024) or pos + stored_size + 16 > len(dat_raw):
            raise ValueError(f"Component {i + 1}: invalid size entry in DAT header")
        offsets.append(pos)
        pos += stored_size + 16
    if pos + 2 != len(dat_raw):
        raise ValueError(f"DAT trailing offset {pos} + 2 != file length {len(dat_raw)}")

    # Stage 7: Pre-flash per-component MD5 verification (0xffeacc3f, 32 KiB chunks).
    preflash_md5_checked = []
    for i in range(4):
        stored_size, _ = comp_entries[i]
        if dirty[i]:
            start = offsets[i]
            h = hashlib.md5()
            for chunk_off in range(0, stored_size, 0x8000):
                h.update(dat_raw[start + chunk_off:start + min(stored_size, chunk_off + 0x8000)])
            expected_md5 = dat_raw[start + stored_size:start + stored_size + 16]
            if h.digest() != expected_md5:
                raise ValueError(f"Stage 7 (0xffeacc3f): Component {i + 1} pre-flash MD5 mismatch (0xed)")
            preflash_md5_checked.append(i + 1)

    # Stage 8: stage_main_cpu_comp1 (0xffead94e) — 512-byte prefetch + 32 KiB chunks + MD5.
    c1_stored, c1_decoded_len = comp_entries[0]
    if c1_decoded_len != COMP1_SIZE:
        raise ValueError(f"Stage 8: Component 1 decoded size 0x{c1_decoded_len:x} != 0x{COMP1_SIZE:x}")
    c1_autokey = RadioAutokey(sum(fields[0]) & 0xFF, 0x43)
    c1_lzss = RadioLzss()
    c1_md5 = hashlib.md5()
    c1_pos = offsets[0]
    c1_rem = c1_stored
    c1_in_buf = bytearray()
    c1_out_buf = bytearray()
    staged_c1 = bytearray()

    # 512 字节头部读取余下的内容用于首段预读。
    prefetch = min(0x200 - dat.HEADER_SIZE, c1_rem)
    chunk = dat_raw[c1_pos:c1_pos + prefetch]
    c1_pos += prefetch
    c1_rem -= prefetch
    c1_md5.update(chunk)
    c1_in_buf.extend(c1_autokey.decrypt_into(chunk))

    while len(staged_c1) < c1_decoded_len:
        while len(c1_out_buf) < 0x8000:
            if len(c1_in_buf) < 0x200 and c1_rem > 0:
                take = min(0x200, c1_rem)
                chunk = dat_raw[c1_pos:c1_pos + take]
                c1_pos += take
                c1_rem -= take
                c1_md5.update(chunk)
                c1_in_buf.extend(c1_autokey.decrypt_into(chunk))
            need = 0x8000 - len(c1_out_buf)
            dec, used = c1_lzss.decompress_chunk(c1_in_buf, need)
            del c1_in_buf[:used]
            c1_out_buf.extend(dec)
            if used == 0 and c1_rem == 0:
                break
        if len(c1_out_buf) < 0x8000:
            raise ValueError("Stage 8 (0xffead94e): Component 1 stream truncated before 2 MiB")
        staged_c1.extend(c1_out_buf[:0x8000])
        del c1_out_buf[:0x8000]

    if c1_rem != 0 or len(c1_in_buf) != 0 or len(c1_out_buf) != 0:
        raise ValueError(
            f"Stage 8 (0xffead94e): Component 1 unconsumed data at EOF "
            f"(rem={c1_rem}, in_buf={len(c1_in_buf)}, out_buf={len(c1_out_buf)})"
        )
    if c1_md5.digest() != dat_raw[offsets[0] + c1_stored:offsets[0] + c1_stored + 16]:
        raise ValueError("Stage 8 (0xffead94e): Component 1 stream-time MD5 mismatch (0xfd)")

    # Stage 9: Component 4 ExtROM streaming (0xffe80ca3 + 0xffeadd1b + 0xffeadcd9).
    update_comp4 = any(dirty[3:7])
    bank_dirty_mask = 0
    for _, field_idx, bit, _, _, _ in EXTROM_BANKS:
        if dirty[field_idx]:
            bank_dirty_mask |= bit

    new_c4 = bytearray(installed.component4)
    erased_extrom_sectors = []
    comp4_md5_verified = False

    if update_comp4:
        c4_stored, c4_decoded_len = comp_entries[3]
        if c4_decoded_len != COMP4_SIZE:
            raise ValueError(f"Stage 9: Component 4 decoded size 0x{c4_decoded_len:x} != 0x{COMP4_SIZE:x}")
        c4_autokey = RadioAutokey(sum(b"".join(fields[3:7])) & 0xFF, 0x43)
        c4_lzss = RadioLzss()
        c4_md5 = hashlib.md5()
        c4_pos = offsets[3]
        c4_rem = c4_stored
        c4_in_buf = bytearray()
        c4_out_buf = bytearray()
        c4_expected_md5 = dat_raw[offsets[3] + c4_stored:offsets[3] + c4_stored + 16]

        # 更新先清除选中 bank 的版本扇区，再写回新版本标记。
        for _, field_idx, _, _, end_sec, _ in EXTROM_BANKS:
            if dirty[field_idx]:
                s0 = end_sec * EXTROM_SECTOR_SIZE
                new_c4[s0:s0 + EXTROM_SECTOR_SIZE] = b"\xff" * EXTROM_SECTOR_SIZE

        def sector_is_dirty(sec: int) -> bool:
            for _, _, bit, s_start, s_end, _ in EXTROM_BANKS:
                if s_start <= sec <= s_end:
                    return bool(bank_dirty_mask & bit)
            return False

        written_offset = 0
        sector_buf = bytearray(EXTROM_SECTOR_SIZE)
        sector_differs = False

        while written_offset < c4_decoded_len:
            # Model stream_comp_md5_autokey (0xffeadd1b): refill while remaining > 0 and buffered <= 0x400.
            if c4_rem > 0:
                while c4_rem > 0 and len(c4_in_buf) <= 0x400:
                    take = min(0x200, c4_rem)
                    chunk = dat_raw[c4_pos:c4_pos + take]
                    c4_pos += take
                    c4_rem -= take
                    c4_md5.update(chunk)
                    c4_in_buf.extend(c4_autokey.decrypt_into(chunk))
                if c4_rem == 0:
                    if c4_md5.digest() != c4_expected_md5:
                        raise ValueError("Stage 9 (0xffeadd1b): Component 4 stream-time MD5 mismatch (0xe0)")
                    comp4_md5_verified = True

            # Model lzss_chunk_wrapper (0xffeadcd9): produce 0x200 decoded bytes.
            block_len = min(0x200, c4_decoded_len - written_offset)
            if len(c4_out_buf) < block_len:
                need = block_len - len(c4_out_buf)
                dec, used = c4_lzss.decompress_chunk(c4_in_buf, need)
                del c4_in_buf[:used]
                c4_out_buf.extend(dec)
            if len(c4_out_buf) < block_len:
                raise ValueError(f"Stage 9 (0xffe80ca3): Component 4 stream truncated at 0x{written_offset:x}")
            blk = bytes(c4_out_buf[:block_len])
            del c4_out_buf[:block_len]

            in_sec = written_offset & (EXTROM_SECTOR_SIZE - 1)
            sector_buf[in_sec:in_sec + block_len] = blk
            if not sector_differs and new_c4[written_offset:written_offset + block_len] != blk:
                sector_differs = True
            written_offset += block_len

            if (written_offset & (EXTROM_SECTOR_SIZE - 1)) == 0:
                sec_idx = (written_offset // EXTROM_SECTOR_SIZE) - 1
                if sector_differs and sector_is_dirty(sec_idx):
                    s0 = sec_idx * EXTROM_SECTOR_SIZE
                    new_c4[s0:s0 + EXTROM_SECTOR_SIZE] = sector_buf
                    erased_extrom_sectors.append(sec_idx)
                sector_differs = False

        if not comp4_md5_verified or c4_rem != 0 or len(c4_in_buf) != 0 or len(c4_out_buf) != 0:
            raise ValueError(
                f"Stage 9 (0xffe80ca3): Component 4 incomplete MD5/EOF state "
                f"(md5={comp4_md5_verified}, rem={c4_rem}, in_buf={len(c4_in_buf)}, out_buf={len(c4_out_buf)})"
            )

    new_c1 = bytes(staged_c1)
    main_blocks = _changed_main_blocks(installed.component1, new_c1)
    boot_block_untouched = not any(b["is_boot_block"] for b in main_blocks)

    new_state = RadioFlashState(
        component1=new_c1,
        component4=bytes(new_c4),
        sub_version=installed.sub_version,
        dsp_version=installed.dsp_version,
    )
    audit = post_boot_version_audit(new_state)

    summary = {
        "dirty_flags": dirty,
        "bank_dirty_mask": f"0x{bank_dirty_mask:02x}",
        "edition_tag_mask": 1,
        "incoming_main_version": incoming_main_ver.decode("ascii"),
        "installed_min_floor": installed_floor.decode("ascii"),
        "preflash_md5_checked_components": preflash_md5_checked,
        "sub_cpu_updated": bool(dirty[1]),
        "dsp_updated": bool(dirty[2]),
        "extrom_updated": update_comp4,
        "comp4_stream_md5_verified": comp4_md5_verified,
        "main_cpu_blocks_changed": len(main_blocks),
        "main_cpu_changed_block_list": main_blocks,
        "boot_block_untouched": boot_block_untouched,
        "extrom_sectors_programmed": len(erased_extrom_sectors),
        "extrom_sector_indices": erased_extrom_sectors,
        "post_boot_version_audit": audit,
    }
    return new_state, summary
