"""Native App Hub menu with pool usage and per-module allocation details."""

from __future__ import annotations

from struct import pack, pack_into, unpack_from

from tools.apps import app_hub as hub
from tools.apps import screensaver as ss
from tools.apps.rx_asm import BASE

APP_ID = 4
APP_VER = 0x00010100  # v1.1.0
SCR_APP_INFO_SID = 274
LABEL_SIZE = 32

MODULE_LABELS = [
    ("zh_cn", "ZH-CN"),
    ("app_info", "AppInfo"),
    ("sd_loader", "SDApps"),
    ("game_2048", "2048"),
    ("screensaver", "Saver"),
    ("mem_scope", "Scope"),
]


def _fmt_ver(ver: int) -> str:
    return f"v{(ver >> 16) & 0xFF}.{(ver >> 8) & 0xFF}.{ver & 0xFF}"


def pool_rows(ctx: hub.BundleContext) -> list[tuple[str, str]]:
    fixed_ram = sum(
        end - start for region, start, end, _ in ctx.allocations
        if region == "ram" and ss.STATE <= start < end <= hub.HUB_RAM_CTRL
    )
    pools = [
        ("Code", hub.CODE_POOL_START, ctx.code_cursor, hub.CODE_POOL_END),
        ("Data", hub.DATA_POOL_START, ctx.data_cursor, hub.DATA_POOL_END),
        ("NOR", hub.NOR_POOL_START, ctx.nor_cursor, hub.NOR_POOL_END),
        ("State RAM", hub.RAM_STATE_START, ctx.ram_cursor, hub.RAM_STATE_END),
        ("Fixed RAM", ss.STATE, ss.STATE + fixed_ram, hub.HUB_RAM_CTRL),
    ]
    rows = []
    for free in (False, True):
        rows.append(("Free (bytes)" if free else "Used (bytes)", ""))
        for name, start, cursor, end in pools:
            size = end - cursor if free else cursor - start
            rows.append((name, f": {size:,}"))
    return rows


def module_rows(ctx: hub.BundleContext, slug: str, version: int) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = [("Version", " " + _fmt_ver(version))]
    for region, label in (("comp1", "Flash"), ("comp4", "NOR"), ("ram", "RAM")):
        size = sum(end - start for r, start, end, owner in ctx.allocations if owner == slug and r == region)
        rows.append((label, f": {size:,} B"))
    return rows


def about_rows() -> list[tuple[str, str]]:
    return [
        ("Author", ": TautCony"),
        ("Host", ": github.com"),
        ("Owner", ": tautcony"),
        ("Repo", ": id52-workbench"),
        ("Hub", ": " + _fmt_ver(hub.HUB_VER)),
    ]


def install_bundle(ctx: hub.BundleContext) -> None:
    p = ctx.profile
    hub.ensure_settings_table_relocated(ctx)
    hub.ensure_screen_tables_relocated(ctx)
    versions = {d.slug: d.app_ver for d in ctx.descriptors}
    versions["app_info"] = APP_VER
    bank = ctx.preview_bank1_version()
    count = f"{len(versions)}/{len(MODULE_LABELS)}"

    # Native menu items are (kind, index): 1 opens a screen, 2 is a read-only setting.
    screens = []
    labels = []

    translations = ctx.app_labels.get("app_info", {})

    def pair(name: str, suffix: str = "", *, status: str | None = None) -> tuple[bytes, bytes]:
        original = name.encode("ascii")
        localized = translations.get(original, original)
        if status:
            state = status.encode("ascii")
            return original + b": " + state, localized + b": " + translations.get(state, state)
        tail = suffix.encode("ascii")
        return original + tail, localized + tail

    def screen(name, items, *, suffix="", status=None):
        sid = ctx.next_screen_id
        menu = ctx.next_menu_id
        if sid > ctx.next_app_screen_id or menu > 185:
            raise ValueError("No free App Hub screen or menu slot")
        if any(ctx.comp1[p.menu_tbl + menu * 12 : p.menu_tbl + (menu + 1) * 12]):
            raise ValueError(f"Menu slot {menu} is occupied")
        ctx.next_screen_id += 1
        ctx.next_menu_id += 1
        screens.append((sid, menu, *pair(name, suffix, status=status), items))
        return 1, sid

    def setting(name, suffix="", *, status=None):
        idx = ctx.next_setting_idx
        if idx >= 360:
            raise ValueError("App Hub settings table full")
        ctx.next_setting_idx += 1
        labels.append((idx, *pair(name, suffix, status=status)))
        return 2, idx

    root = []
    entry = screen("App Hub", root)
    sd_loader_leaf = None
    if "sd_loader" in versions:
        sd_loader_idx = len(root)
        if ctx.sd_loader_sid is not None:
            sd_loader_leaf = (ctx.sd_loader_sid, *pair("SD App Loader"))
            root.append((1, ctx.sd_loader_sid))
        else:
            root.append(setting("SD App Loader"))
        if ctx.sd_loader_sid_patch_off is not None:
            pack_into(">HH", ctx.comp1, ctx.sd_loader_sid_patch_off, entry[1], sd_loader_idx)
    modules_menu = []
    root.append(screen("Modules", modules_menu, suffix=f": {count}"))
    details = {}
    for slug, name in MODULE_LABELS:
        if slug in versions:
            details[slug] = []
            modules_menu.append(screen(name, details[slug], status="ON"))
        else:
            modules_menu.append(setting(name, status="OFF"))
    usage = []
    root.append(screen("Pool Usage", usage))
    root.append(setting("Bank1", f": {bank}"))
    about = []
    root.append(screen("About", about))

    info = p.menu_tbl + p.menu_info_idx * 12
    old_items = unpack_from(">I", ctx.comp1, info + 4)[0] - BASE
    original = [unpack_from(">BH", ctx.comp1, old_items + i * 3) for i in range(ctx.comp1[info])]

    # Reserve the complete UI first so the Data and AppInfo figures include this menu.
    # Each screen has a bilingual title and each setting a bilingual label.
    about_items = about_rows()
    deferred_rows = len(pool_rows(ctx)) + sum(
        len(module_rows(ctx, slug, versions[slug])) for slug in details
    ) + len(about_items)
    row_count = len(labels) + deferred_rows
    menu_bytes = 3 * (len(original) + 1 + len(root) + len(modules_menu) + deferred_rows)
    extra_labels = 1 if sd_loader_leaf is not None else 0
    size = 12 + 2 * LABEL_SIZE * (len(screens) + row_count + extra_labels) + menu_bytes
    data_off = ctx.alloc_data(size, "app_info", align=16)
    data_va = BASE + data_off
    usage.extend(setting(*row) for row in pool_rows(ctx))
    for slug, items in details.items():
        items.extend(setting(*row) for row in module_rows(ctx, slug, versions[slug]))
    about.extend(setting(*row) for row in about_items)

    # A shared zero and empty option pair keep native setting rows read-only.
    blob = bytearray(pack(">III", 0, p.empty_str_va, p.empty_str_va))

    def add(data):
        addr = data_va + len(blob)
        blob.extend(data)
        return addr

    def strings(en, zh):
        left = en + b"\0"
        right = zh + b"\0"
        if max(len(left), len(right)) > LABEL_SIZE:
            raise ValueError(f"App Hub label too long: {en!r}")
        return add(left.ljust(LABEL_SIZE, b"\0")), add(right.ljust(LABEL_SIZE, b"\0"))

    template = ctx.comp1[p.display_lang_off : p.display_lang_off + 68]
    for idx, en, zh in labels:
        en_va, zh_va = strings(en, zh)
        rec = bytearray(template)
        pack_into(">I", rec, 0, data_va)
        pack_into(">I", rec, 0x10, 0)
        pack_into(">II", rec, 0x2C, en_va, p.empty_str_va)
        pack_into(">III", rec, 0x38, zh_va, p.empty_str_va, data_va + 4)
        dst = ss.TABLE + idx * 68
        ctx.comp1[dst : dst + 68] = rec

    def write_menu(index, items):
        addr = add(b"".join(pack(">BH", *item) for item in items))
        pack_into(">B3xII", ctx.comp1, p.menu_tbl + index * 12, len(items), addr, 0)

    for sid, menu, en, zh, items in screens:
        en_va, zh_va = strings(en, zh)
        pack_into(">BBBBIIII", ctx.comp1, ctx.scr_tbl_off + sid * 20,
                  1, 1, menu, 0, p.list_init_fn, 0, 0, p.list_scr_flags)
        pack_into(">8I", ctx.comp1, ctx.node_tbl_off + (sid - 1) * 32,
                  p.list_render_fn, 0x02010000, 0x02000000, en_va, en_va, 0x02000000, zh_va, zh_va)
        write_menu(menu, items)

    if sd_loader_leaf is not None:
        sid, en, zh = sd_loader_leaf
        en_va, zh_va = strings(en, zh)
        pack_into(">BBBBIIII", ctx.comp1, ctx.scr_tbl_off + sid * 20,
                  1, 1, 0, 0, p.list_init_fn, 0, 0, p.list_scr_flags)
        pack_into(">8I", ctx.comp1, ctx.node_tbl_off + (sid - 1) * 32,
                  p.list_render_fn, 0x02010000, 0x02000000, en_va, en_va, 0x02000000, zh_va, zh_va)

    write_menu(p.menu_info_idx, [*original, entry])
    if len(blob) != size:
        raise ValueError("App Hub menu size changed after allocation")
    ctx.comp1[data_off : data_off + size] = blob
    ctx.register_app(hub.AppDescriptor(
        app_id=ctx.alloc_app_id(), flags=hub.FLAG_DUAL_THEME, app_ver=APP_VER,
        slug="app_info", code_start=data_va, code_size=size,
    ))
    print(f"App Info: {len(screens)} screens, {len(labels)} rows, {size} B @ {data_va:#010x}")
