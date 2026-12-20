"""ID-52E (v1.27) Native-Menu Installed Modules Status App (`app_info`, app_id=4).

Adds a 100% native ID-52E list menu ("App Hub" / "扩展模块") under:
    SET -> Others -> Information -> App Hub

Displays:
  - Total installed module count (e.g. 5/5)
  - Per-module installation status & version (Installed / Skipped) for every module in App Hub
  - Bank 1 version, component1 Code Pool remaining, and component4 NOR Pool remaining

Design highlights:
  - Relocates NODE_TBL (0x26348, 12 refs) and SCR_TBL (0x304CC, 13 refs) into DATA_POOL via
    `app_hub.ensure_screen_tables_relocated(ctx)` to allocate a brand-new `sid=274` without
    touching any stock screen (such as Charging @ sid=272 or LCD Check @ sid=273).
  - Uses unused stock menu slot `menu[173]` (@ 0x20554) and native `kind=2` read-only settings
    rows in the relocated settings table (0x190000), inheriting native title bar, scrollbar,
    Light/Dark theme, UP/DOWN/CLR/MENU navigation, and English/Chinese bilingual display.
  - Zero hard dependency on `screensaver` or `zh_cn`: works in any optional module combination.
"""

from __future__ import annotations

from struct import pack, pack_into

from tools._id52 import text as firmware_text
from tools.apps import app_hub as hub
from tools.apps import screensaver as ss
from tools.apps.screensaver import BASE

APP_ID = 4
APP_VER = 0x00010000  # v1.0.0

# Native firmware table coordinates (ID-52E v1.27)
MENU_TBL = 0x1FD38
MENU_INFO_IDX = 122           # SET -> Others -> Information (stock: Voltage=197, Version=198)
SCR_APP_INFO_SID = 274        # First newly allocated screen ID in relocated NODE_TBL / SCR_TBL

NATIVE_LIST_RENDER_FN = 0xFFE797D4
NATIVE_LIST_INIT_FN = 0xFFEC4716
NATIVE_LIST_SCR_FLAGS = 0x4480E000
NATIVE_EMPTY_STR_VA = 0xFFE56B64
TEMPLATE_ITEM_OFF = 0x2E6DC   # Stock item[209] (Display Language) in 0x2AF58

# Display labels for every known module (all Chinese chars verified in wordlists/zh_cn_menu.json)
MODULE_LABELS: list[tuple[str, str, str]] = [
    ("zh_cn", "ZH-CN", "中文界面"),
    ("screensaver", "Saver", "屏幕保护"),
    ("mem_scope", "Scope", "存储频谱"),
    ("game_2048", "2048", "2048"),
    ("app_info", "AppInfo", "模块信息"),
]


def _encode_zh(text: str, mapping: dict[str, int] | None, fallback_en: str) -> bytes:
    """Encode Chinese string with zh_cn font mapping; fall back to ASCII if zh_cn is skipped."""
    if not mapping:
        return fallback_en.encode("ascii") + b"\x00"
    buf, missing = firmware_text.encode_zh(text, mapping)
    if missing:
        raise ValueError(f"app_info Chinese label {text!r} contains unmapped chars: {''.join(missing)}")
    return buf + b"\x00"


def _fmt_ver(ver: int) -> str:
    return f"v{(ver >> 16) & 0xFF}.{(ver >> 8) & 0xFF}.{ver & 0xFF}"


def install_bundle(ctx: hub.BundleContext) -> None:
    """Install the native-menu App Info status screen into SET -> Others -> Information."""
    p = ctx.profile
    hub.ensure_settings_table_relocated(ctx)
    hub.ensure_screen_tables_relocated(ctx)

    sid = ctx.next_screen_id
    if sid >= p.scr_count + hub.EXTRA_SCREEN_SLOTS:
        raise ValueError(f"Screen table overflow: sid={sid}")
    ctx.next_screen_id += 1

    menu_idx = ctx.next_menu_id
    if menu_idx > 185:
        raise ValueError(f"Menu table cursor-save RAM overflow: menu_idx={menu_idx}")
    ctx.next_menu_id += 1

    # Build lookup of already-installed modules (plus app_info itself)
    installed: dict[str, hub.AppDescriptor] = {d.slug: d for d in ctx.descriptors}
    installed_count = len(installed) + 1  # including app_info
    total_count = len(MODULE_LABELS)

    zh_map = ctx.zh_mapping
    bank1_ver = ctx.preview_bank1_version()
    code_free_kib = (hub.CODE_POOL_END - ctx.code_cursor) // 1024
    nor_free_kib = (hub.NOR_POOL_END - ctx.nor_cursor) // 1024

    rows: list[tuple[str, str, str, str]] = [
        (
            f"Modules: {installed_count}/{total_count}",
            f"已装模块: {installed_count}/{total_count}",
            f"{installed_count}/{total_count} Installed",
            f"{installed_count}/{total_count} 已安装",
        ),
    ]
    for slug, en_name, zh_name in MODULE_LABELS:
        if slug == "app_info":
            ver_str = _fmt_ver(APP_VER)
            rows.append((f"{en_name}: ON", f"{zh_name}: 已装", f"{ver_str} ON", f"{ver_str} 已安装"))
        elif slug in installed:
            ver_str = _fmt_ver(installed[slug].app_ver)
            rows.append((f"{en_name}: ON", f"{zh_name}: 已装", f"{ver_str} ON", f"{ver_str} 已安装"))
        else:
            rows.append((f"{en_name}: OFF", f"{zh_name}: 未装", "Skipped", "未安装"))

    rows.extend(
        [
            (f"Bank1: {bank1_ver}", f"Bank1: {bank1_ver}", bank1_ver, bank1_ver),
            (f"Code: {code_free_kib} KiB", f"代码剩余: {code_free_kib}K", f"{code_free_kib} KiB", f"{code_free_kib} KiB"),
            (f"NOR: {nor_free_kib} KiB", f"NOR剩余: {nor_free_kib}K", f"{nor_free_kib} KiB", f"{nor_free_kib} KiB"),
        ]
    )

    # Assemble all strings, option pointer pairs, and menu arrays into a single DATA_POOL block
    blob = bytearray()
    zero_rel = 0
    blob.extend(b"\x00\x00\x00\x00")  # Constant 0 byte in ROM for read-only value pointer

    def add_bytes(data: bytes, align: int = 1) -> int:
        if align > 1:
            rem = len(blob) % align
            if rem:
                blob.extend(b"\x00" * (align - rem))
        off = len(blob)
        blob.extend(data)
        return off

    # Page title & entry label for sid ("APP HUB" / "扩展模块")
    en_title_rel = add_bytes(b"APP HUB\x00")
    en_label_rel = add_bytes(b"App Hub\x00")
    zh_title_rel = add_bytes(_encode_zh("扩展模块", zh_map, "APP HUB"))
    zh_label_rel = add_bytes(_encode_zh("扩展模块", zh_map, "App Hub"))

    # Per-row strings + 8-byte [en_opt, zh_opt] option tables
    row_meta: list[tuple[int, int, int, int, int]] = []
    for en_lbl, zh_lbl, en_val, zh_val in rows:
        en_lbl_rel = add_bytes(en_lbl.encode("ascii") + b"\x00")
        zh_lbl_rel = add_bytes(_encode_zh(zh_lbl, zh_map, en_lbl))
        en_val_rel = add_bytes(en_val.encode("ascii") + b"\x00")
        zh_val_rel = add_bytes(_encode_zh(zh_val, zh_map, en_val))
        opt_tbl_rel = add_bytes(b"\x00" * 8, align=4)
        row_meta.append((en_lbl_rel, zh_lbl_rel, opt_tbl_rel, en_val_rel, zh_val_rel))

    # Menu item arrays:
    # 1) menu[122] (SET -> Others -> Information): Voltage(197), Version(198), App Hub(sid)
    info_menu_items = pack(">BH", 1, 197) + pack(">BH", 1, 198) + pack(">BH", 1, sid)
    info_menu_rel = add_bytes(info_menu_items, align=4)

    # 2) menu[menu_idx] (App Hub): N read-only kind=2 setting items
    first_item_idx = ctx.next_setting_idx
    if first_item_idx + len(rows) > 360:
        raise ValueError(f"Settings table overflow: {first_item_idx + len(rows)} > 360")
    app_menu_items = b"".join(pack(">BH", 2, first_item_idx + i) for i in range(len(rows)))
    app_menu_rel = add_bytes(app_menu_items, align=4)

    # Allocate DATA_POOL space and finalize absolute pointers
    data_off = ctx.alloc_data(len(blob), "app_info", align=16)
    data_va = BASE + data_off

    for en_lbl_rel, zh_lbl_rel, opt_tbl_rel, en_val_rel, zh_val_rel in row_meta:
        pack_into(">II", blob, opt_tbl_rel, data_va + en_val_rel, data_va + zh_val_rel)

    ctx.comp1[data_off : data_off + len(blob)] = blob

    # Populate relocated settings table entries (68 B each, cloned from Display Language template)
    template = bytes(ctx.comp1[p.display_lang_off : p.display_lang_off + 68])
    for i, (en_lbl_rel, zh_lbl_rel, opt_tbl_rel, _, _) in enumerate(row_meta):
        item_idx = first_item_idx + i
        rec = bytearray(template)
        pack_into(">I", rec, 0x00, data_va + zero_rel)        # Constant 0 -> always selects option 0
        pack_into(">I", rec, 0x10, 0x00000000)                # max_val = 0 (single read-only option)
        pack_into(">I", rec, 0x2C, data_va + en_lbl_rel)      # EN label
        pack_into(">I", rec, 0x30, p.empty_str_va)            # EN secondary (empty)
        pack_into(">I", rec, 0x38, data_va + zh_lbl_rel)      # ZH/JP label
        pack_into(">I", rec, 0x3C, p.empty_str_va)            # ZH/JP secondary (empty)
        pack_into(">I", rec, 0x40, data_va + opt_tbl_rel)     # [EN_val, ZH_val]
        dst = ss.TABLE + item_idx * 68
        ctx.comp1[dst : dst + 68] = rec
    ctx.next_setting_idx = first_item_idx + len(rows)

    # Register native screen `sid` in relocated SCR_TBL & NODE_TBL, and `menu_idx` in MENU_TBL
    scr_off = ctx.scr_tbl_off + sid * 0x14
    pack_into(
        ">BBBBIIII",
        ctx.comp1,
        scr_off,
        1,
        1,
        menu_idx,
        0,
        p.list_init_fn,
        0,
        0,
        p.list_scr_flags,
    )

    # Verified NODE_TBL layout at node_tbl_off + (sid - 1) * 0x20:
    #   +0x00: fn, +0x04: arg, +0x08: en_flag, +0x0C: en_title, +0x10: en_label,
    #   +0x14: jp_flag, +0x18: jp_title, +0x1C: jp_label
    node_off = ctx.node_tbl_off + (sid - 1) * 0x20
    pack_into(
        ">IIIIIIII",
        ctx.comp1,
        node_off,
        p.list_render_fn,
        0x02010000,
        0x02000000,
        data_va + en_title_rel,
        data_va + en_label_rel,
        0x02000000,
        data_va + zh_title_rel,
        data_va + zh_label_rel,
    )

    menu_app_off = p.menu_tbl + menu_idx * 12
    pack_into(">B3xII", ctx.comp1, menu_app_off, len(rows), data_va + app_menu_rel, 0)

    # Hook SET -> Others -> Information to append App Hub (sid)
    menu_info_off = p.menu_tbl + p.menu_info_idx * 12
    pack_into(">B3xII", ctx.comp1, menu_info_off, 3, data_va + info_menu_rel, 0)

    app_id = ctx.alloc_app_id()
    ctx.register_app(
        hub.AppDescriptor(
            app_id=app_id,
            flags=hub.FLAG_DUAL_THEME,
            app_ver=APP_VER,
            slug="app_info",
            code_start=data_va,
            code_size=len(blob),
        )
    )
    print(
        f"App Info (Native Menu): {len(rows)} rows in SET->Others->Information->App Hub "
        f"(sid={sid}, menu={menu_idx}, items={first_item_idx}..{first_item_idx + len(rows) - 1}, "
        f"data={len(blob)} B @ {data_va:#010x})"
    )
