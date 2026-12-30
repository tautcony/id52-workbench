"""ID-52 1.27 Simplified Chinese localization app (app_id=0).

Integrates with App Hub (`install_bundle`) and provides the standalone offline
builder (`id52 build` / `python3 -m tools.apps.zh_cn`).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from tools.apps.rx_asm import BASE
from tools.apps.zh_cn.patcher import (
    C1_ALLOC_END,
    C1_ALLOC_START,
    DEFAULT_FONT,
    DEFAULT_WORDS,
    EMPTY_STRING_OFFSET,
    ROOT,
    TARGET_FONTS,
    BuildError,
    app_translations,
    apply_patches,
    apply_pointer_overrides,
    collect_shared_targets,
    collect_targets,
    encode_app_labels,
    is_text_boundary,
    load_pointer_overrides,
    load_translations,
    patch_in_memory,
    pointer_index,
    pointer_table_words,
    split_display_language,
    stray_owners,
)
from tools.apps.zh_cn.standalone import (
    DEFAULT_OUT,
    build,
    check_catalog,
    main,
    print_summary,
    verify,
    write_reference_review,
    write_review_list,
)

if TYPE_CHECKING:
    from tools.apps import app_hub as hub

APP_ID = 0
APP_VER = 0x00010000  # v1.0.0

__all__ = [
    "APP_ID",
    "APP_VER",
    "C1_ALLOC_END",
    "C1_ALLOC_START",
    "DEFAULT_FONT",
    "DEFAULT_OUT",
    "DEFAULT_WORDS",
    "EMPTY_STRING_OFFSET",
    "ROOT",
    "TARGET_FONTS",
    "BuildError",
    "app_translations",
    "apply_patches",
    "apply_pointer_overrides",
    "build",
    "check_catalog",
    "collect_shared_targets",
    "collect_targets",
    "encode_app_labels",
    "install_bundle",
    "is_text_boundary",
    "load_pointer_overrides",
    "load_translations",
    "main",
    "patch_in_memory",
    "pointer_index",
    "pointer_table_words",
    "print_summary",
    "split_display_language",
    "stray_owners",
    "verify",
    "write_reference_review",
    "write_review_list",
]


def install_bundle(ctx: hub.BundleContext, *, words_path: Path | None = None) -> None:
    """Install Simplified Chinese localization via App Hub (Data Pool + guarded comp4 font)."""
    from tools.apps import app_hub as hub

    if ctx.dat_sha256 not in hub.SUPPORTED_ZH_CN_SHA256:
        raise ValueError(
            f"zh_cn translation wordlist currently targets unmodified ID-52 1.27 (52E127.dat / 52J127.dat); "
            f"skip zh_cn when building against {ctx.dat_path} (SHA-256={ctx.dat_sha256[:12]}...)."
        )
    if ctx.descriptors:
        raise ValueError("zh_cn must be installed first (before Screen Saver clones settings table)")
    words = words_path or DEFAULT_WORDS
    c1_start = (ctx.data_cursor + 15) & ~15
    info = patch_in_memory(
        ctx.comp1,
        ctx.comp4,
        dat_path=ctx.dat_path,
        dat_sha256=ctx.dat_sha256,
        words_path=words,
        c1_alloc_start=c1_start,
        c1_alloc_end=hub.DATA_POOL_END,
    )
    for entry in info["skipped_entries"]:
        print(f"zh_cn 跳过 {entry['offset']} {entry['jp']!r}（{entry['skip']}）")
    c1_end = (info["comp1_end"] + 15) & ~15
    ctx.reserve_comp1(c1_start, c1_end, "zh_cn", require_empty=False)
    ctx.data_cursor = c1_end
    ctx.zh_mapping = info["zh_mapping"]
    ctx.app_labels = info["app_labels"]

    font_start, font_end = info["comp4_font_start"], info["comp4_font_end"]
    if font_end > hub.NOR_POOL_END:
        raise ValueError(
            f"zh_cn font region [{font_start:#x}..{font_end:#x}) overflows NOR_POOL_END ({hub.NOR_POOL_END:#x})"
        )
    ctx.reserve_comp4(font_start, font_end, "zh_cn")
    ctx.nor_cursor = max(ctx.nor_cursor, (font_end + hub.NOR_ALIGN - 1) & ~(hub.NOR_ALIGN - 1))

    app_id = ctx.alloc_app_id()
    ctx.register_app(
        hub.AppDescriptor(
            app_id=app_id,
            flags=hub.FLAG_SYSTEM_LAYER | hub.FLAG_RAW_NOR_RANGE,
            app_ver=APP_VER,
            slug="zh_cn",
            code_start=BASE + c1_start,
            code_size=info["comp1_end"] - c1_start,
            nor_res_addr=hub.NOR_BASE + font_start,
            nor_res_size=font_end - font_start,
        )
    )
    print(
        f"zh_cn (App Hub): comp1 relocated strings={info['comp1_end'] - c1_start} B @ {BASE + c1_start:#010x}, "
        f"comp4 font={info['comp4_font_bytes']:,} B @ {hub.NOR_BASE + font_start:#010x}..{hub.NOR_BASE + font_end:#010x} "
        f"({info['hanzi_count']} hanzi, {info['written']} strings, {info['tiles_redrawn']} tiles)"
    )


if __name__ == "__main__":
    raise SystemExit(main())
