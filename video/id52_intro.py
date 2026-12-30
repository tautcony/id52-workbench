"""ID-52E 固件汉化、App Hub 与硬件虚拟机

先录制真实模拟器截图序列:
    uv run --locked --isolated --python pypy3.11 python video/record_clips.py

渲染预览 (720p30):
    build/video/.venv/bin/manim -qm --media_dir build/video/media video/id52_intro.py ID52Intro

渲染高清 (1080p60):
    build/video/.venv/bin/manim -qh --media_dir build/video/media video/id52_intro.py ID52Intro
"""

from __future__ import annotations

import bisect
import json
from pathlib import Path

import numpy as np
from manim import (
    DOWN,
    LEFT,
    RIGHT,
    UP,
    Arrow,
    Brace,
    Create,
    Dot,
    FadeIn,
    FadeOut,
    GrowFromCenter,
    GrowFromEdge,
    ImageMobject,
    LaggedStart,
    Line,
    Rectangle,
    ReplacementTransform,
    RoundedRectangle,
    Scene,
    Text,
    UpdateFromAlphaFunc,
    VGroup,
    Write,
    config,
    linear,
    smooth,
)
from PIL import Image

# ---------------------------------------------------------------------------
# Paths & Minimalist Matte-Obsidian Palette (inspired by reference)
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parent.parent
IMG_DIR = REPO_ROOT / "docs" / "images"
CLIPS_DIR = REPO_ROOT / "build" / "video" / "clips"

BG = "#0A0B0D"            # Matte obsidian
GRID_LINE = "#15181E"     # Barely-visible hairline grid
SURFACE = "#13161B"       # Neutral dark card/cell fill
BORDER = "#2A2F37"        # Subtle hairline border
BORDER_SOFT = "#1E2228"

TEAL = "#45B39D"          # Primary calm mint-teal accent
TEAL_DIM = "#18332E"      # Subtle teal cell fill
AMBER = "#D9915B"         # Secondary warm peach/amber highlight
AMBER_DIM = "#332217"     # Subtle amber cell fill
RED = "#C85A54"           # Muted terracotta red (error/missing)
RED_DIM = "#331A19"

INK = "#EAECEF"           # Crisp off-white primary text
MUTED = "#8A919C"         # Cool grey secondary text
DIM = "#4D535E"           # Inactive text / tracks

FONT_CN = "Hiragino Sans GB"
FONT_MONO = "Menlo"

CHAPTERS = ["实机演示", ".dat 容器", "汉化与字库", "App Hub", "SD 动态应用", "虚拟机与多机型"]

config.background_color = BG


# ---------------------------------------------------------------------------
# Clean Typography & Minimalist Components
# ---------------------------------------------------------------------------
def txt(content: str, size: int = 24, color: str = INK, weight: str = "NORMAL") -> Text:
    return Text(content, font=FONT_CN, font_size=size, color=color, weight=weight)


def mono(content: str, size: int = 18, color: str = MUTED) -> Text:
    return Text(content, font=FONT_MONO, font_size=size, color=color)


def heading(main: str, note: str = "", y: float = 2.85) -> VGroup:
    """Clean centered title with optional subtle muted inline subtitle — no boxes."""
    t = txt(main, size=34, color=INK, weight="BOLD")
    if note:
        n = txt(note, size=18, color=MUTED)
        g = VGroup(t, n).arrange(RIGHT, buff=0.28, aligned_edge=DOWN).move_to([0, y, 0])
        return g
    return VGroup(t.move_to([0, y, 0]))


def hairline_box(w: float, h: float, stroke: str = BORDER, fill: str = SURFACE, radius: float = 0.1, sw: float = 1.2) -> RoundedRectangle:
    return RoundedRectangle(
        width=w, height=h, corner_radius=radius,
        fill_color=fill, fill_opacity=1.0,
        stroke_color=stroke, stroke_width=sw,
    )


def tag_chip(label: str, color: str = INK, stroke: str = BORDER, fill: str = SURFACE, size: int = 16) -> VGroup:
    t = txt(label, size=size, color=color)
    b = hairline_box(t.width + 0.38, t.height + 0.2, stroke=stroke, fill=fill, radius=0.08, sw=1.1).move_to(t)
    return VGroup(b, t)


def cell_card(title: str, sub: str, desc: str, accent: str = TEAL, width: float = 2.95, height: float = 1.62) -> VGroup:
    """Minimalist reference-style card: neutral matte fill, hairline border, crisp hierarchy."""
    box = hairline_box(width, height, stroke=BORDER, fill=SURFACE, radius=0.1, sw=1.2)
    content = VGroup(
        txt(title, size=20, color=INK, weight="SEMIBOLD"),
        mono(sub, size=13, color=accent),
        txt(desc, size=15, color=MUTED),
    ).arrange(DOWN, buff=0.12)
    max_w = width - 0.36
    max_h = height - 0.28
    if content.width > max_w:
        content.scale(max_w / content.width)
    if content.height > max_h:
        content.scale(max_h / content.height)
    content.move_to(box)
    return VGroup(box, content)


def dot_arrow(start, end, color: str = DIM) -> VGroup:
    """Delicate reference-style connector: tiny origin dot + hairline shaft + subtle tip."""
    d = Dot(point=start, radius=0.038, color=color)
    a = Arrow(start, end, color=color, stroke_width=1.4, buff=0.04, tip_length=0.11, max_stroke_width_to_length_ratio=10)
    return VGroup(d, a)


def make_grid_bg() -> VGroup:
    lines = VGroup()
    for x in range(-7, 8):
        lines.add(Line([x, -4.2, 0], [x, 4.2, 0], stroke_color=GRID_LINE, stroke_width=0.7, stroke_opacity=0.55))
    for y in range(-4, 5):
        lines.add(Line([-7.5, y, 0], [7.5, y, 0], stroke_color=GRID_LINE, stroke_width=0.7, stroke_opacity=0.55))
    return lines


def load_lcd_png(path: Path, height: float = 4.2, target_aspect: float = 320 / 280) -> ImageMobject:
    """Integer 4x NEAREST upscale + locked exact aspect ratio for razor-sharp LCD sequences."""
    im = Image.open(path).convert("RGB")
    im_sharp = im.resize((im.width * 4, im.height * 4), Image.Resampling.NEAREST)
    img = ImageMobject(np.array(im_sharp))
    img.stretch_to_fit_height(height)
    img.stretch_to_fit_width(height * target_aspect)
    return img


def load_photo_png(path: Path, width: float = 8.4) -> ImageMobject:
    im = Image.open(path).convert("RGB")
    img = ImageMobject(np.array(im))
    img.width = width
    return img


def load_lcd_rgba(path: Path, scale: int = 2) -> np.ndarray:
    """Load an LCD PNG as an integer-nearest-upscaled RGBA uint8 array for live pixel_array playback."""
    im = Image.open(path).convert("RGBA")
    if scale > 1:
        im = im.resize((im.width * scale, im.height * scale), Image.Resampling.NEAREST)
    return np.array(im, dtype=np.uint8)


def lcd_frame(img: ImageMobject, stroke: str = BORDER, buff: float = 0.1, radius: float = 0.12) -> RoundedRectangle:
    return hairline_box(
        img.width + buff * 2, img.height + buff * 2,
        stroke=stroke, fill="#050608", radius=radius, sw=1.4,
    ).move_to(img)


def load_timeline(clip_name: str) -> tuple[Path, list[dict]]:
    d = CLIPS_DIR / clip_name
    tl = json.loads((d / "timeline.json").read_text(encoding="utf-8"))
    return d, tl


# ---------------------------------------------------------------------------
# Bottom Minimalist Chapter Progress Bar (exact reference signature)
# ---------------------------------------------------------------------------
def build_chapter_bar(active_idx: int, progress: float = 1.0) -> VGroup:
    n = len(CHAPTERS)
    total_w = 12.6
    gap = 0.18
    seg_w = (total_w - gap * (n - 1)) / n
    y_bar = -3.66
    y_lbl = -3.44
    start_x = -total_w / 2

    grp = VGroup()
    for i, name in enumerate(CHAPTERS):
        cx = start_x + i * (seg_w + gap) + seg_w / 2
        if i < active_idx:
            t_col = MUTED
            track_col = "#343942"
            fill_frac = 1.0
        elif i == active_idx:
            t_col = INK
            track_col = "#242830"
            fill_frac = max(0.05, min(1.0, progress))
        else:
            t_col = DIM
            track_col = "#1D2026"
            fill_frac = 0.0

        lbl = txt(name, size=13, color=t_col, weight="SEMIBOLD" if i == active_idx else "NORMAL")
        lbl.move_to([cx, y_lbl, 0]).align_to([start_x + i * (seg_w + gap), 0, 0], LEFT)
        track = Line(
            [start_x + i * (seg_w + gap), y_bar, 0],
            [start_x + i * (seg_w + gap) + seg_w, y_bar, 0],
            stroke_color=track_col,
            stroke_width=3.0,
        )
        grp.add(lbl, track)
        if fill_frac > 0:
            fg_col = INK if i == active_idx else "#5A616C"
            fill = Line(
                [start_x + i * (seg_w + gap), y_bar, 0],
                [start_x + i * (seg_w + gap) + seg_w * fill_frac, y_bar, 0],
                stroke_color=fg_col,
                stroke_width=3.0,
            )
            grp.add(fill)
    return grp


# ---------------------------------------------------------------------------
# Authentic ID-52 3-Column Keypad (matte-obsidian restyled)
# ---------------------------------------------------------------------------
def build_keypad(center):
    keys: dict[str, VGroup] = {}
    cx, cy, _ = center

    housing = hairline_box(4.65, 2.44, stroke=BORDER, fill="#0F1115", radius=0.18, sw=1.2).move_to(center)

    def side_btn(key_id: str, main_lbl: str, sub_lbl: str, pos):
        box = hairline_box(1.16, 0.58, stroke="#2B3038", fill=SURFACE, radius=0.09, sw=1.1).move_to(pos)
        t1 = mono(main_lbl, size=12, color=INK)
        t2 = txt(sub_lbl, size=10, color=DIM) if sub_lbl else None
        lbl_grp = VGroup(t1, t2).arrange(DOWN, buff=0.03) if t2 else VGroup(t1)
        lbl_grp.move_to(box)
        grp = VGroup(box, lbl_grp)
        keys[key_id] = grp
        return grp

    lx, rx = cx - 1.58, cx + 1.58
    left_bank = VGroup(
        side_btn("MENU", "MENU", "锁定", [lx, cy + 0.7, 0]),
        side_btn("MODE", "MODE", "SCAN", [lx, cy, 0]),
        side_btn("MAIN", "MAIN", "DUAL", [lx, cy - 0.7, 0]),
    )
    right_bank = VGroup(
        side_btn("V_MHZ", "VFO/MHz", "CLR CALL", [rx, cy + 0.7, 0]),
        side_btn("M_CALL", "MR", "MW", [rx, cy, 0]),
        side_btn("QUICK", "QUICK", "SPCH", [rx, cy - 0.7, 0]),
    )

    rocker_outer = RoundedRectangle(
        width=1.82, height=1.96, corner_radius=0.75,
        fill_color=SURFACE, fill_opacity=1.0,
        stroke_color="#323842", stroke_width=1.5,
    ).move_to([cx, cy, 0])

    def dir_btn(key_id: str, lbl: str, pos, w: float = 0.56, h: float = 0.4):
        box = RoundedRectangle(
            width=w, height=h, corner_radius=0.12,
            fill_color=TEAL_DIM, fill_opacity=0.0,
            stroke_color=TEAL, stroke_width=0.0,
        ).move_to(pos)
        t = mono(lbl, size=11, color=MUTED).move_to(box)
        grp = VGroup(box, t)
        keys[key_id] = grp
        return grp

    d_up = dir_btn("↑", "RX→CS", [cx, cy + 0.66, 0], w=0.82, h=0.38)
    d_dn = dir_btn("↓", "DR", [cx, cy - 0.66, 0], w=0.66, h=0.38)
    d_lt = dir_btn("←", "CD", [cx - 0.6, cy, 0], w=0.45, h=0.62)
    d_rt = dir_btn("→", "LO", [cx + 0.6, cy, 0], w=0.45, h=0.62)

    ent_box = RoundedRectangle(
        width=0.62, height=0.8, corner_radius=0.2,
        fill_color="#2A4F7A", fill_opacity=1.0,
        stroke_color="#4B7BB0", stroke_width=1.3,
    ).move_to([cx, cy, 0])
    ent_lbl = mono("ENT", size=11, color=INK).move_to(ent_box)
    keys["ENT"] = VGroup(ent_box, ent_lbl)

    return VGroup(housing, left_bank, right_bank, rocker_outer, d_up, d_dn, d_lt, d_rt, keys["ENT"]), keys


def highlight_key(keys: dict[str, VGroup], active_key: str, accent: str = TEAL):
    fill_tint = TEAL_DIM if accent == TEAL else AMBER_DIM
    for name, btn in keys.items():
        box, lbl = btn[0], btn[1]
        is_ent = name == "ENT"
        is_dir = name in ("↑", "↓", "←", "→")
        if name == active_key:
            box.set_fill(accent if is_ent else fill_tint, opacity=1.0)
            box.set_stroke(accent, width=1.6)
            lbl.set_color(BG if is_ent else INK)
        else:
            if is_ent:
                box.set_fill("#2A4F7A", opacity=1.0)
                box.set_stroke("#4B7BB0", width=1.3)
                lbl.set_color(INK)
            elif is_dir:
                box.set_fill(TEAL_DIM, opacity=0.0)
                box.set_stroke(TEAL, width=0.0)
                lbl.set_color(MUTED)
            else:
                box.set_fill(SURFACE, opacity=1.0)
                box.set_stroke("#2B3038", width=1.1)
                if len(lbl) > 1:
                    lbl[0].set_color(INK)
                    lbl[1].set_color(DIM)
                else:
                    lbl.set_color(INK)


# ---------------------------------------------------------------------------
# Main Scene
# ---------------------------------------------------------------------------
class ID52Intro(Scene):
    def construct(self):
        self.add(make_grid_bg())
        self.chapter_bar = build_chapter_bar(0, 0.2)
        self.add(self.chapter_bar)

        manifest_path = REPO_ROOT / "build" / "video" / "tts" / "manifest.json"
        self.tts_beats: dict[str, dict] = {}
        self.sync_events: list[dict] = []
        if manifest_path.exists():
            self.tts_beats = json.loads(manifest_path.read_text(encoding="utf-8")).get("beats", {})

        self.act1_demo()
        self.act2_dat_format()
        self.act3_localization()
        self.act4_app_hub()
        self.act5_sd_apps()
        self.act6_emulator()

        if self.sync_events:
            sync_path = REPO_ROOT / "build" / "video" / "tts" / "timeline_sync.json"
            sync_path.write_text(json.dumps(self.sync_events, ensure_ascii=False, indent=2), encoding="utf-8")

    def mark_beat(self, beat_id: str, gap: float = 0.45) -> float:
        """Record exact scene time where a TTS beat starts and return target duration."""
        t0 = float(self.renderer.time)
        b = self.tts_beats.get(beat_id)
        if not b:
            return 0.0
        dur = float(b["duration"])
        self.sync_events.append({
            "id": beat_id,
            "start": round(t0, 3),
            "audio_end": round(t0 + dur, 3),
            "end": round(t0 + dur + gap, 3),
            "subtitle": b["subtitle"],
            "audio": b["audio"],
        })
        return dur + gap

    def hold_until_beat(self, beat_id: str, elapsed: float, min_wait: float = 0.4, gap: float = 0.45) -> None:
        """Wait until the current beat's audio (+ breath gap) has finished."""
        b = self.tts_beats.get(beat_id)
        if not b:
            self.wait(min_wait)
            return
        remaining = float(b["duration"]) + gap - elapsed
        self.wait(max(min_wait, remaining))

    def set_chapter(self, idx: int, progress: float = 1.0):
        new_bar = build_chapter_bar(idx, progress)
        self.remove(self.chapter_bar)
        self.add(new_bar)
        self.chapter_bar = new_bar

    # ------------------------------------------------------------------
    # ACT 1: 实机演示 — 简体中文界面导航 + 2048 游玩
    # ------------------------------------------------------------------
    def act1_demo(self):
        clip_dir, steps = load_timeline("act1_nav_2048")
        pos = LEFT * 2.25 + UP * 0.22
        height = 4.95

        first = steps[0]
        cur_img = load_lcd_png(clip_dir / first["file"], height=height).move_to(pos)
        frame = lcd_frame(cur_img, stroke=BORDER, buff=0.1, radius=0.14)

        panel_x = 3.55
        stage_lbl = txt("简体中文界面", size=30, color=INK, weight="BOLD").move_to([panel_x, 2.05, 0])
        scope_lbl = txt("主菜单 · 设置项 · 弹窗 · 图标标签", size=16, color=MUTED).move_to([panel_x, 1.48, 0])
        action_lbl = txt(first["label"], size=20, color=TEAL, weight="SEMIBOLD").move_to([panel_x, 0.78, 0])

        keypad_group, keypad = build_keypad([panel_x, -0.78, 0])
        highlight_key(keypad, "")

        t_1a_start = float(self.renderer.time)
        self.mark_beat("1a", gap=0.35)
        self.play(
            FadeIn(frame), FadeIn(cur_img),
            FadeIn(stage_lbl, shift=LEFT * 0.15),
            FadeIn(scope_lbl, shift=LEFT * 0.15),
            FadeIn(action_lbl, shift=LEFT * 0.15),
            FadeIn(keypad_group),
            run_time=0.75,
        )
        self.wait(max(1.3, float(first["hold"])))

        in_game = False
        total = max(1, len(steps) - 1)
        for i, step in enumerate(steps[1:], start=1):
            self.set_chapter(0, i / total)
            nxt_img = load_lcd_png(clip_dir / step["file"], height=height).move_to(pos)
            self.remove(cur_img)
            self.add(nxt_img)
            cur_img = nxt_img

            accent = AMBER if ("2048" in step["label"] or in_game) else TEAL
            new_action = txt(step["label"], size=20, color=accent, weight="SEMIBOLD").move_to([panel_x, 0.78, 0])
            self.remove(action_lbl)
            self.add(new_action)
            action_lbl = new_action
            highlight_key(keypad, step["key"], accent=accent)

            if not in_game and ("2048" in step["label"] or "第 2 页" in step["label"]):
                # Make sure beat 1a finishes before entering 2048 & starting beat 1b
                elapsed_1a = float(self.renderer.time) - t_1a_start
                self.hold_until_beat("1a", elapsed_1a, min_wait=0.2, gap=0.35)
                in_game = True
                t_1b_start = float(self.renderer.time)
                self.mark_beat("1b", gap=0.55)
                new_stage = txt("2048", size=32, color=INK, weight="BOLD").move_to([panel_x, 1.85, 0])
                self.remove(stage_lbl, scope_lbl)
                self.add(new_stage)
                stage_lbl = new_stage
                frame.set_stroke(TEAL, width=1.6)

            self.wait(float(step["hold"]))

        if in_game:
            self.hold_until_beat("1b", float(self.renderer.time) - t_1b_start, min_wait=0.3, gap=0.55)

        self.play(
            FadeOut(frame), FadeOut(cur_img), FadeOut(stage_lbl),
            FadeOut(action_lbl), FadeOut(keypad_group),
            run_time=0.5,
        )

    # ------------------------------------------------------------------
    # ACT 2: .dat 固件容器 → 正交总线 → 4 组件 → 承接到汉化
    # ------------------------------------------------------------------
    def act2_dat_format(self):
        self.set_chapter(1, 0.25)
        h = heading(".dat 固件容器", "ID-52 四组件结构")
        t_2a = float(self.renderer.time)
        self.mark_beat("2a", gap=0.45)
        self.play(FadeIn(h, shift=DOWN * 0.1), run_time=0.5)

        bar_y = 1.48
        file_bar = hairline_box(10.8, 1.05, stroke=BORDER, fill=SURFACE, radius=0.08, sw=1.3).move_to([0, bar_y, 0])
        file_txt = mono("52E127.dat  ·  8,875,891 B", size=22, color=INK).move_to(file_bar)
        self.play(Create(file_bar), Write(file_txt), run_time=0.8)
        self.wait(0.35)

        # Clean segmented bar (reference hash-table aesthetic!)
        seg_specs = [
            ("Magic", "33 88 66 77", 1.75, AMBER, AMBER_DIM),
            ("版本字段", "7 × ASCII", 1.95, MUTED, SURFACE),
            ("4 段编码流 + MD5", "Autokey + LZSS", 5.55, TEAL, TEAL_DIM),
            ("机型", "38 67", 1.55, MUTED, SURFACE),
        ]
        segs = VGroup()
        cursor = -5.4
        for l1, l2, w, col, fill in seg_specs:
            r = hairline_box(w - 0.06, 1.05, stroke=col if fill != SURFACE else BORDER, fill=fill, radius=0.06, sw=1.2).move_to([cursor + w / 2, bar_y, 0])
            t = VGroup(txt(l1, size=15, color=INK if fill != SURFACE else MUTED), mono(l2, size=13, color=col)).arrange(DOWN, buff=0.06).move_to(r)
            segs.add(VGroup(r, t))
            cursor += w

        self.set_chapter(1, 0.5)
        self.play(ReplacementTransform(VGroup(file_bar, file_txt), segs), run_time=0.85)
        self.wait(0.3)

        # Minimal inline decode pipeline
        p_in = tag_chip("编码字节流", color=INK, stroke=TEAL, fill=TEAL_DIM, size=15)
        p_ak = tag_chip("Autokey 自反馈异或", color=INK, stroke=AMBER, fill=AMBER_DIM, size=15)
        p_lz = tag_chip("Okumura LZSS (4096 B · 3–18)", color=INK, stroke=BORDER, fill=SURFACE, size=15)
        pipe = VGroup(p_in, p_ak, p_lz).arrange(RIGHT, buff=0.68).move_to([0, 0.25, 0])
        a1 = dot_arrow(p_in.get_right(), p_ak.get_left(), color=MUTED)
        a2 = dot_arrow(p_ak.get_right(), p_lz.get_left(), color=MUTED)

        self.play(
            FadeIn(p_in), Create(a1), FadeIn(p_ak), Create(a2), FadeIn(p_lz),
            run_time=0.9,
        )
        self.hold_until_beat("2a", float(self.renderer.time) - t_2a, min_wait=0.3, gap=0.45)

        t_2b = float(self.renderer.time)
        self.mark_beat("2b", gap=0.55)
        cards = VGroup(
            cell_card("Component 1", "2 MiB · 0xFFE00000", "RX71M 主控固件", TEAL, width=2.98, height=1.58),
            cell_card("Component 2", "32 KiB · 0x08000000", "STM32L051 副控", MUTED, width=2.98, height=1.58),
            cell_card("Component 3", "256 KiB · 双引导", "TMS320C5517 DSP", MUTED, width=2.98, height=1.58),
            cell_card("Component 4", "16 MiB · 0x05000000", "并行 NOR Flash", AMBER, width=2.98, height=1.58),
        ).arrange(RIGHT, buff=0.18).move_to([0, -1.62, 0])

        # Hairline orthogonal bus with uniform tips
        bus_top_y = pipe.get_bottom()[1] - 0.1
        card_top_y = cards[0].get_top()[1] + 0.04
        bus_mid_y = (bus_top_y + card_top_y) / 2
        xs_c = [c.get_center()[0] for c in cards]

        trunk = Line([0, bus_top_y, 0], [0, bus_mid_y, 0], stroke_color=DIM, stroke_width=1.3)
        rail = Line([xs_c[0], bus_mid_y, 0], [xs_c[-1], bus_mid_y, 0], stroke_color=DIM, stroke_width=1.3)
        drops = VGroup(*[
            Arrow([x, bus_mid_y, 0], [x, card_top_y, 0], color=DIM, stroke_width=1.3, buff=0, tip_length=0.11, max_stroke_width_to_length_ratio=10)
            for x in xs_c
        ])
        bus = VGroup(trunk, rail, drops)

        # High-signal reference-style technical footnote strip
        meta_strip = mono(
            "Autokey 初值 (sum & 0xFF):  0x43 · 0x95 · 0x85 · 0x0A    |    MD5 × 4    |    无损重打包逐字节一致",
            size=13, color=MUTED,
        ).move_to([0, -2.85, 0])

        self.set_chapter(1, 0.78)
        self.play(Create(trunk), Create(rail), LaggedStart(*[Create(d) for d in drops], lag_ratio=0.06), run_time=0.6)
        self.play(LaggedStart(*[FadeIn(c, shift=UP * 0.18) for c in cards], lag_ratio=0.12), FadeIn(meta_strip), run_time=0.95)
        self.wait(1.4)

        # Smooth bridge into Act 3: keep Component 1 & 4!
        c1, c2, c3, c4 = cards[0], cards[1], cards[2], cards[3]
        h_bridge = heading("汉化只需改动这两块存储")
        self.set_chapter(1, 1.0)
        self.play(
            FadeOut(h), FadeOut(segs), FadeOut(pipe), FadeOut(a1), FadeOut(a2), FadeOut(bus), FadeOut(meta_strip),
            FadeOut(c2), FadeOut(c3),
            c1.animate.scale(1.12).move_to(LEFT * 3.0 + DOWN * 0.1),
            c4.animate.scale(1.12).move_to(RIGHT * 3.0 + DOWN * 0.1),
            FadeIn(h_bridge, shift=DOWN * 0.08),
            run_time=0.9,
            rate_func=smooth,
        )
        c1[0].set_stroke(TEAL, width=1.5)
        c4[0].set_stroke(AMBER, width=1.5)
        b1 = txt("文案表 · 文本解码链", size=17, color=TEAL).next_to(c1, DOWN, buff=0.28)
        b4 = txt("9 套字库 · 1.78 MiB 空闲区", size=17, color=AMBER).next_to(c4, DOWN, buff=0.28)
        self.play(FadeIn(b1, shift=UP * 0.1), FadeIn(b4, shift=UP * 0.1), run_time=0.6)
        self.hold_until_beat("2b", float(self.renderer.time) - t_2b, min_wait=1.0, gap=0.55)

        self.play(FadeOut(h_bridge), FadeOut(c1), FadeOut(c4), FadeOut(b1), FadeOut(b4), run_time=0.5)

    # ------------------------------------------------------------------
    # ACT 3: 汉化与字库 — 解码链 · 9 套字库 · 缺口与 Noto 重绘 · 对照展示
    # ------------------------------------------------------------------
    def act3_localization(self):
        # 3a: Text decoding chain & language separation
        self.set_chapter(2, 0.18)
        h1 = heading("文本解码链与语言分离")
        n1 = cell_card("系统语言", "RAM 0xFF8002", "控制双字节 Shift-JIS 解码", AMBER, width=3.3, height=1.5).move_to(LEFT * 4.0 + UP * 0.72)
        n2 = cell_card("显示语言", "RAM 0xFF8003", "仅切换菜单文案指针", MUTED, width=3.3, height=1.5).move_to(LEFT * 4.0 + DOWN * 1.18)
        n1[0].set_stroke(AMBER, width=1.4)
        dec = cell_card("字符解码器 0xFFF10F3A", "R4 ≠ 0 → 双字节码位", "R4 == 0 退化为 0x81AC", TEAL, width=4.3, height=1.65).move_to(RIGHT * 2.4 + UP * 0.15)
        dec[0].set_stroke(TEAL, width=1.4)
        ar = dot_arrow(n1.get_right(), dec.get_left(), color=AMBER)

        t_3a = float(self.renderer.time)
        self.mark_beat("3a", gap=0.45)
        self.play(FadeIn(h1), FadeIn(n1), FadeIn(n2), FadeIn(dec), Create(ar), run_time=0.9)
        self.hold_until_beat("3a", float(self.renderer.time) - t_3a, min_wait=3.0, gap=0.45)
        self.play(FadeOut(h1), FadeOut(n1), FadeOut(n2), FadeOut(dec), FadeOut(ar), run_time=0.45)

        # 3b: 9 original fonts baseline (from docs/evidence/font-baseline.md)
        self.set_chapter(2, 0.38)
        h2 = heading("原厂 9 套字库", "共 9.93 MiB · 跨字体 0 共享点阵")
        ov_img = load_photo_png(IMG_DIR / "fonts" / "overview.png", width=6.15).move_to(LEFT * 3.1 + DOWN * 0.25)
        ov_frame = lcd_frame(ov_img, stroke=BORDER, buff=0.07, radius=0.1)

        f_cards = VGroup(
            cell_card("5 套完整日文字库", "Font 0 / 3 / 4 / 6 / 7", "34 / 21 / 27 / 50 / 68 px · 各 7,113 码位", TEAL, width=5.65, height=1.22),
            cell_card("Font 1 · Font 5（数字）", "14 px / 34 px · gray4", "仅含 0–9、冒号与小数点", AMBER, width=5.65, height=1.16),
            cell_card("Font 2 · Font 8（专用）", "18 px · gray4", "ASCII + 乘号 ×  |  罗盘 E/N/S/W", MUTED, width=5.65, height=1.16),
        ).arrange(DOWN, buff=0.2).move_to(RIGHT * 3.25 + DOWN * 0.15)
        note_f = mono("目录 0x4D010 (9×24 B) · 描述符 430,504 B · 点阵 9,986,962 B · 重绘 Font 0 / 3 / 4", size=13, color=TEAL).move_to([0, -2.72, 0])

        t_3b = float(self.renderer.time)
        self.mark_beat("3b", gap=0.45)
        self.play(FadeIn(h2), FadeIn(ov_frame), FadeIn(ov_img), LaggedStart(*[FadeIn(c, shift=LEFT * 0.15) for c in f_cards], lag_ratio=0.12), FadeIn(note_f), run_time=1.0)
        self.hold_until_beat("3b", float(self.renderer.time) - t_3b, min_wait=2.5, gap=0.45)
        self.play(FadeOut(h2), FadeOut(ov_frame), FadeOut(ov_img), FadeOut(f_cards), FadeOut(note_f), run_time=0.45)

        # 3c: GB2312 gap & Bank 1 memory map
        self.set_chapter(2, 0.58)
        h3 = heading("字库缺口与 Bank 1 无损注入")
        bar_w = 10.6
        hit_w = bar_w * (3331 / 6763)
        hit = Rectangle(width=hit_w, height=0.72, fill_color=TEAL_DIM, fill_opacity=1.0, stroke_color=TEAL, stroke_width=1.2).align_to([-bar_w / 2, 0, 0], LEFT).shift(UP * 1.35)
        miss = Rectangle(width=bar_w - hit_w, height=0.72, fill_color=RED_DIM, fill_opacity=1.0, stroke_color=RED, stroke_width=1.2).align_to([bar_w / 2, 0, 0], RIGHT).shift(UP * 1.35)
        hit_t = txt("Shift-JIS 可直接命中  3,331 (49.3%)", size=16, color=TEAL).move_to(hit)
        miss_t = txt("GB2312 缺失简体字  3,432 (50.7%)", size=16, color=RED).move_to(miss)

        map_w = 10.6
        mem_y = -0.55
        segs_data = [
            (3.25 / 16.0, "#1A1D24", BORDER),
            (9.52 / 16.0, "#17252B", "#2D4B52"),
            (0.45 / 16.0, "#241E2B", "#4B3E5E"),
            (1.78 / 16.0, TEAL_DIM, TEAL),
            (1.00 / 16.0, "#1A1D24", BORDER),
        ]
        cursor = -map_w / 2
        blocks = VGroup()
        for frac, fcol, scol in segs_data:
            w = map_w * frac
            blocks.add(Rectangle(width=w, height=0.86, fill_color=fcol, fill_opacity=1.0, stroke_color=scol, stroke_width=1.1).move_to([cursor + w / 2, mem_y, 0]))
            cursor += w

        bm_lbl = txt("9 套点阵区（0 B 间隙，不可原地扩写）", size=15, color=INK).move_to(blocks[1])
        free_br = Brace(blocks[3], DOWN, color=TEAL, buff=0.08)
        free_t = txt("1.78 MiB 空闲区", size=14, color=TEAL).next_to(free_br, DOWN, buff=0.08)
        inj = Rectangle(width=map_w * (0.26 / 16.0), height=0.86, fill_color=AMBER, fill_opacity=0.95, stroke_color=BG, stroke_width=0.8).align_to(blocks[3], LEFT).set_y(mem_y)
        inj_note = mono("0xD3808C–0xD7A65E · 559 字 = 405 原码位 + 154 安全空槽 (交集 340) · 265.5 KiB", size=13, color=AMBER).move_to([0, -2.55, 0])

        t_3c = float(self.renderer.time)
        self.mark_beat("3c", gap=0.45)
        self.play(FadeIn(h3), GrowFromEdge(hit, LEFT), FadeIn(hit_t), GrowFromEdge(miss, LEFT), FadeIn(miss_t), run_time=0.85)
        self.play(LaggedStart(*[FadeIn(b) for b in blocks], lag_ratio=0.08), FadeIn(bm_lbl), GrowFromCenter(free_br), FadeIn(free_t), run_time=0.8)
        self.play(GrowFromEdge(inj, LEFT), FadeIn(inj_note, shift=UP * 0.1), run_time=0.8)
        self.hold_until_beat("3c", float(self.renderer.time) - t_3c, min_wait=2.5, gap=0.45)
        self.play(FadeOut(h3), FadeOut(hit), FadeOut(miss), FadeOut(hit_t), FadeOut(miss_t), FadeOut(blocks), FadeOut(bm_lbl), FadeOut(free_br), FadeOut(free_t), FadeOut(inj), FadeOut(inj_note), run_time=0.45)

        # 3d: Why uniform Noto Sans SC (rendered with actual exported Font 0 firmware bitmaps)
        self.set_chapter(2, 0.78)
        h4 = heading("为何全部用 Noto Sans SC 重新生成")
        l_box = hairline_box(5.5, 2.85, stroke=RED, fill=SURFACE, radius=0.1, sw=1.2).move_to(LEFT * 3.05 + DOWN * 0.1)
        r_box = hairline_box(5.5, 2.85, stroke=TEAL, fill=SURFACE, radius=0.1, sw=1.2).move_to(RIGHT * 3.05 + DOWN * 0.1)

        fonts_dir = CLIPS_DIR / "act3_fonts"
        mixed_p = fonts_dir / "mixed.png"
        unified_p = fonts_dir / "unified.png"

        l_hdr = txt("仅补缺失 154 字（原厂 + Noto 混排）", size=15, color=RED).move_to(l_box.get_top() + DOWN * 0.42)
        l_foot = txt("橙字补入 Noto · 灰字原厂日文（偏/言/画结构不同）", size=12, color=DIM).move_to(l_box.get_bottom() + UP * 0.38)
        r_hdr = txt("全部 559 字统一 Noto Sans SC 重绘", size=15, color=TEAL).move_to(r_box.get_top() + DOWN * 0.42)
        r_foot = txt("实机 Font 0 (34 px) 点阵导出 · 字形、基线完全统一", size=12, color=MUTED).move_to(r_box.get_bottom() + UP * 0.38)

        if mixed_p.exists() and unified_p.exists():
            l_sample = load_photo_png(mixed_p, width=4.95).move_to(l_box.get_center() + DOWN * 0.02)
            r_sample = load_photo_png(unified_p, width=4.95).move_to(r_box.get_center() + DOWN * 0.02)
        else:
            l_sample = txt("频偏 · 语言 · 画质", size=28, color=MUTED).move_to(l_box.get_center())
            r_sample = txt("频偏 · 语言 · 画质", size=28, color=INK, weight="SEMIBOLD").move_to(r_box.get_center())

        t_3d = float(self.renderer.time)
        self.mark_beat("3d", gap=0.45)
        self.play(
            FadeIn(h4),
            FadeIn(l_box), FadeIn(l_hdr), FadeIn(l_sample), FadeIn(l_foot),
            FadeIn(r_box), FadeIn(r_hdr), FadeIn(r_sample), FadeIn(r_foot),
            run_time=0.85,
        )
        self.hold_until_beat("3d", float(self.renderer.time) - t_3d, min_wait=1.5, gap=0.45)
        self.play(
            FadeOut(h4),
            FadeOut(l_box), FadeOut(l_hdr), FadeOut(l_sample), FadeOut(l_foot),
            FadeOut(r_box), FadeOut(r_hdr), FadeOut(r_sample), FadeOut(r_foot),
            run_time=0.45,
        )

        # 3e: Full JA -> ZH comparison showcase
        self.set_chapter(2, 0.96)
        h5 = heading("实机对照")
        pairs = [
            ("main-ja.png", "main-zh.png", "九宫格主菜单 · 倒影还原重绘"),
            ("language-ja.png", "language-zh.png", "显示语言 · 独立选项表"),
            ("time-ja.png", "time-zh.png", "时间设置 · 0x0C 对齐"),
        ]
        xs = [-4.15, 0.0, 4.15]
        all_show = [h5]
        t_3e = float(self.renderer.time)
        self.mark_beat("3e", gap=0.55)
        self.play(FadeIn(h5), run_time=0.35)
        for (ja_f, zh_f, cap), x in zip(pairs, xs):
            ji = load_lcd_png(IMG_DIR / ja_f, height=2.12).move_to([x, 1.02, 0])
            zi = load_lcd_png(IMG_DIR / zh_f, height=2.12).move_to([x, -1.52, 0])
            jf = lcd_frame(ji, stroke=BORDER, buff=0.05, radius=0.08)
            zf = lcd_frame(zi, stroke=TEAL, buff=0.05, radius=0.08)
            ar = dot_arrow(jf.get_bottom() + DOWN * 0.02, zf.get_top() + UP * 0.02, color=AMBER)
            cl = txt(cap, size=13, color=MUTED).next_to(zf, DOWN, buff=0.14)
            self.play(FadeIn(jf), FadeIn(ji), Create(ar), FadeIn(zf), FadeIn(zi), FadeIn(cl), run_time=0.6)
            all_show.extend([jf, ji, zf, zi, ar, cl])
        self.hold_until_beat("3e", float(self.renderer.time) - t_3e, min_wait=2.0, gap=0.55)
        self.play(*[FadeOut(o) for o in all_show], run_time=0.5)

    # ------------------------------------------------------------------
    # ACT 4: App Hub 扩展架构 — 剩余空间 · 四层存储 · 2048 & sd_loader 例子
    # ------------------------------------------------------------------
    def act4_app_hub(self):
        self.set_chapter(3, 0.2)
        h1 = heading("剩余连续空闲区", "汉化完成后")
        c1_bg = hairline_box(10.4, 0.78, stroke=BORDER, fill=SURFACE, radius=0.07, sw=1.2).shift(UP * 0.78)
        c1_free = Rectangle(width=10.4 * (438.5 / 2048), height=0.74, fill_color=TEAL_DIM, fill_opacity=1.0, stroke_color=TEAL, stroke_width=1.2).align_to(c1_bg, RIGHT).set_y(0.78)
        c1_l = txt("component1  (2 MiB)", size=17, color=INK).move_to(c1_bg.get_left() + RIGHT * 1.9)
        c1_r = mono("剩余 ~438.5 KiB", size=14, color=TEAL).next_to(c1_free, DOWN, buff=0.12)

        c4_bg = hairline_box(10.4, 0.78, stroke=BORDER, fill=SURFACE, radius=0.07, sw=1.2).shift(DOWN * 0.78)
        c4_free = Rectangle(width=10.4 * (1.52 / 16.0), height=0.74, fill_color=AMBER_DIM, fill_opacity=1.0, stroke_color=AMBER, stroke_width=1.2).align_to(c4_bg, RIGHT).set_y(-0.78)
        c4_l = txt("component4 Bank 1  (已写字库 265.5 KiB)", size=17, color=INK).move_to(c4_bg.get_left() + RIGHT * 2.8)
        c4_r = mono("剩余 ~1.52 MiB", size=14, color=AMBER).next_to(c4_free, DOWN, buff=0.12)

        foot = txt("每次直接注入原厂固件不仅易冲突，写错还有整机变砖风险 → 设计 App Hub 统一托管", size=16, color=AMBER).move_to([0, -2.35, 0])

        t_4a = float(self.renderer.time)
        self.mark_beat("4a", gap=0.4)
        self.play(FadeIn(h1), Create(c1_bg), FadeIn(c1_l), GrowFromEdge(c1_free, RIGHT), FadeIn(c1_r), run_time=0.85)
        self.play(Create(c4_bg), FadeIn(c4_l), GrowFromEdge(c4_free, RIGHT), FadeIn(c4_r), FadeIn(foot), run_time=0.85)
        self.hold_until_beat("4a", float(self.renderer.time) - t_4a, min_wait=1.1, gap=0.4)
        self.play(FadeOut(h1), FadeOut(c1_bg), FadeOut(c1_free), FadeOut(c1_l), FadeOut(c1_r), FadeOut(c4_bg), FadeOut(c4_free), FadeOut(c4_l), FadeOut(c4_r), FadeOut(foot), run_time=0.45)

        self.set_chapter(3, 0.55)
        h2 = heading("App Hub 统一四层存储", "原厂只 Hook 一次 · 应用插件化注册")
        tiers = VGroup(
            cell_card("component1 Code / Data", "0x1B0000..0x1FBFFF", "Data 64 KiB + Code 240 KiB · ID52APPS 表头", TEAL, width=5.65, height=1.0),
            cell_card("component4 NOR Pool", "0xD40000..0xEFFFF0", "1.75 MiB · 4 KiB 扇区对齐 + CRC32", AMBER, width=5.65, height=1.0),
            cell_card("片内 Heap RAM 重划", "0x64000..0x75FFF", "32 K 草稿 / 32 K Arena / 7.75 K 状态池", MUTED, width=5.65, height=1.0),
            cell_card("EEPROM 设置槽", "0x3D71C..0x3D723", "8 B · 持久化开关与模块配置", INK, width=5.65, height=1.0),
        ).arrange(DOWN, buff=0.15).move_to(LEFT * 3.0 + DOWN * 0.22)

        h_dir, h_steps = load_timeline("act5_apphub")
        h_pos = RIGHT * 3.45 + DOWN * 0.22
        h_img = load_lcd_png(h_dir / h_steps[0]["file"], height=4.05).move_to(h_pos)
        h_frame = lcd_frame(h_img, stroke=TEAL, buff=0.08, radius=0.12)
        h_lbl = txt("设置 → 其他 → 本机信息 → 扩展模块", size=14, color=MUTED).next_to(h_frame, UP, buff=0.14)

        t_4b = float(self.renderer.time)
        self.mark_beat("4b", gap=0.45)
        self.play(FadeIn(h2), LaggedStart(*[FadeIn(c, shift=RIGHT * 0.15) for c in tiers], lag_ratio=0.12), FadeIn(h_frame), FadeIn(h_img), FadeIn(h_lbl), run_time=0.9)
        self.wait(float(h_steps[0]["hold"]))
        for k, step in enumerate(h_steps[1:], start=1):
            self.set_chapter(3, 0.55 + 0.22 * (k / max(1, len(h_steps) - 1)))
            nh_img = load_lcd_png(h_dir / step["file"], height=4.05).move_to(h_pos)
            self.remove(h_img)
            self.add(nh_img)
            h_img = nh_img
            self.wait(float(step["hold"]))

        self.hold_until_beat("4b", float(self.renderer.time) - t_4b, min_wait=0.6, gap=0.45)
        self.play(FadeOut(h2), FadeOut(tiers), FadeOut(h_frame), FadeOut(h_img), FadeOut(h_lbl), run_time=0.45)

        # 4c: Two built-in App Hub extension examples (2048 & sd_loader)
        self.set_chapter(3, 0.9)
        h3 = heading("两个内置拓展例子", "代码与资源分离 · 动态加载")
        ex_2048 = cell_card(
            "原生 2048（内置游戏）",
            "代码 1,638 B · NOR 图集 304 KiB",
            "双主题零拷贝直绘 · 主菜单第 2 页启动",
            TEAL, width=5.4, height=2.2,
        ).move_to(LEFT * 3.05 + DOWN * 0.15)
        ex_2048[0].set_stroke(TEAL, width=1.4)
        ex_loader = cell_card(
            "sd_loader（动态加载器）",
            "冻结 ABI v1.1 · 独立 32 KiB Arena",
            "刷一次固件，后续新增 .APP 无需再刷机",
            AMBER, width=5.4, height=2.2,
        ).move_to(RIGHT * 3.05 + DOWN * 0.15)
        ex_loader[0].set_stroke(AMBER, width=1.4)
        ex_arrow = dot_arrow(ex_2048.get_right(), ex_loader.get_left(), color=MUTED)
        ex_note = mono(
            "on_enter / on_key / on_render  统一由 App Hub 串接   |   主菜单第 2 页: 2048 · SD Apps",
            size=13, color=MUTED,
        ).move_to([0, -2.35, 0])

        t_4c = float(self.renderer.time)
        self.mark_beat("4c", gap=0.55)
        self.play(FadeIn(h3), FadeIn(ex_2048, shift=UP * 0.12), FadeIn(ex_loader, shift=UP * 0.12), Create(ex_arrow), FadeIn(ex_note), run_time=0.9)
        self.hold_until_beat("4c", float(self.renderer.time) - t_4c, min_wait=1.8, gap=0.55)
        self.play(FadeOut(h3), FadeOut(ex_2048), FadeOut(ex_loader), FadeOut(ex_arrow), FadeOut(ex_note), run_time=0.5)

    # ------------------------------------------------------------------
    # ACT 5: SD 动态应用 — 冻结 ABI v1.1 架构 + SD_FILES / SD_DUMP / NES
    # ------------------------------------------------------------------
    def act5_sd_apps(self):
        # 5a: Frozen ABI v1.1 container, 32 KiB isolated SRAM layout, 40-slot HostApiTable & lifecycle
        self.set_chapter(4, 0.25)
        h1 = heading("SD 动态应用架构", "冻结 ABI v1.1 · 零 Flash / NOR 占用")

        hdr_bar = hairline_box(11.0, 0.92, stroke=TEAL, fill=TEAL_DIM, radius=0.08, sw=1.3).move_to([0, 1.52, 0])
        hdr_t = VGroup(
            mono("SdAppHeader (80 B Big-Endian)", size=15, color=INK),
            mono("ID52SD1\\0  ·  abi_major=1  ·  required_caps  ·  app_ver  ·  IEEE CRC32", size=12, color=TEAL),
        ).arrange(DOWN, buff=0.08).move_to(hdr_bar)

        arena_segs = [
            ("32 KiB App Arena", "0x0006C000..0x00073FFF\ncode | rodata | .bss", 4.65, TEAL, TEAL_DIM),
            ("32 KiB 共享草稿区", "0x00064000..0x0006BFFF\n目录表 · 17.4 K 空隙 · 10 K LCD_BUF", 4.35, AMBER, AMBER_DIM),
            ("128 B 状态", "Zone 2 State\n句柄与状态机", 2.0, MUTED, SURFACE),
        ]
        ram_grp = VGroup()
        rx_cur = -5.5
        for l1, l2, w, col, fill in arena_segs:
            box = hairline_box(w - 0.08, 1.15, stroke=col if fill != SURFACE else BORDER, fill=fill, radius=0.07, sw=1.2).move_to([rx_cur + w / 2, 0.1, 0])
            lbl = VGroup(txt(l1, size=15, color=INK if fill != SURFACE else MUTED, weight="SEMIBOLD"), mono(l2, size=11, color=col)).arrange(DOWN, buff=0.06).move_to(box)
            ram_grp.add(VGroup(box, lbl))
            rx_cur += w

        api_box = hairline_box(11.0, 0.92, stroke=BORDER, fill=SURFACE, radius=0.08, sw=1.2).move_to([0, -1.25, 0])
        api_t = VGroup(
            mono("HostApiTable v1.1 (160 B · 40 槽):  UI/Tick  ·  托管 FS + CAP_FS_EXT  ·  EEPROM  ·  SPI Flash", size=13, color=INK),
            mono("生命周期:  on_enter  →  on_key  →  on_render  →  on_exit   |   [MENU]+[VFO] 紧急退出自动回收", size=12, color=MUTED),
        ).arrange(DOWN, buff=0.08).move_to(api_box)

        a_hdr = dot_arrow(hdr_bar.get_bottom(), ram_grp[0][0].get_top() + RIGHT * 1.4, color=TEAL)
        a_api = dot_arrow(ram_grp[0][0].get_bottom() + RIGHT * 1.4, api_box.get_top(), color=AMBER)
        foot = mono("路径: C:\\ID-52\\Apps\\*.APP   ·   坏包/旧版 ID52APP\\0 加载前安全拦截   ·   新能力按位增量扩展", size=12, color=DIM).move_to([0, -2.55, 0])

        t_5a = float(self.renderer.time)
        self.mark_beat("5a", gap=0.45)
        self.play(FadeIn(h1), Create(hdr_bar), Write(hdr_t), run_time=0.8)
        self.play(Create(a_hdr), LaggedStart(*[FadeIn(s, shift=UP * 0.1) for s in ram_grp], lag_ratio=0.12), run_time=0.8)
        self.play(Create(a_api), FadeIn(api_box), FadeIn(api_t), FadeIn(foot), run_time=0.8)
        self.hold_until_beat("5a", float(self.renderer.time) - t_5a, min_wait=2.0, gap=0.45)
        self.play(FadeOut(h1), FadeOut(hdr_bar), FadeOut(hdr_t), FadeOut(ram_grp), FadeOut(api_box), FadeOut(api_t), FadeOut(a_hdr), FadeOut(a_api), FadeOut(foot), run_time=0.45)

        # 5b–5d: Card + 32K Arena bar + live emulator PiP showcase (SD_FILES -> SD_DUMP -> NES)
        h_apps = heading("SD 动态应用实战", "从文件浏览、全机转储到 NES 模拟器")
        note_apps = mono(
            "另含 HELLO.APP (v1.0.0 · 1,488 B) 参考示例 · 全部通过单测与整机仿真，SD_DUMP 已完成真机采集",
            size=12, color=DIM,
        ).move_to([0, -2.82, 0])

        app_specs = [
            {
                "beat": "5b",
                "chap": (0.48, 0.68),
                "gap": 0.45,
                "chip": "01 文件浏览器",
                "title": "SD_FILES.APP",
                "sub": "v2.1.0  ·  5,060 B  ·  caps=0x4D (含 CAP_FS_EXT)",
                "bullets": [
                    "6×12 紧凑字体，一屏 14 行 50 列",
                    "长文件名 · 本地修改时间 · 卡容量读取",
                    "HEX / TEXT 双模式翻页预览 · 确认删除",
                ],
                "arena_frac": 17588 / 32768,
                "arena_lbl": "32K Arena: 17,588 / 32,768 B (53.7%)",
                "accent": TEAL,
                "clip": "act5_sd_files",
            },
            {
                "beat": "5c",
                "chap": (0.68, 0.84),
                "gap": 0.45,
                "chip": "02 全存储转储",
                "title": "SD_DUMP.APP",
                "sub": "v1.4.0  ·  8,756 B  ·  caps=0x3F (全硬件接口)",
                "bullets": [
                    "支持自由勾选 NVM 10 项或 ALL 13 项 (~39 MiB)",
                    "覆盖主控 Flash · 外部 NOR · EEPROM · SPI · RAM",
                    "超时非致命记日志跳过 · on_exit 自动回收",
                ],
                "arena_frac": 16932 / 32768,
                "arena_lbl": "32K Arena: 16,932 / 32,768 B (51.7%)",
                "accent": AMBER,
                "clip": "act5_sd_dump",
            },
            {
                "beat": "5d",
                "chap": (0.84, 0.99),
                "gap": 0.55,
                "chip": "03 NES 模拟器",
                "title": "NES.APP",
                "sub": "v0.3.0  ·  8,168 B  ·  caps=0x07 (纯 RX 汇编)",
                "bullets": [
                    "手写 6502 CPU (151 指令) + PPU 条带渲染",
                    "借草稿区空隙一次载入 NROM，运行期零读卡",
                    "16 行脏条带增量刷新 + TPU2 硬件定时器限速",
                ],
                "arena_frac": 27800 / 32768,
                "arena_lbl": "32K Arena: 27,800 B (84.8%) + 草稿区 17.4 KiB",
                "accent": INK,
                "clip": "act5_nes",
                "realtime": True,
            },
        ]

        left_x = -3.15
        pip_pos = RIGHT * 3.35 + UP * 0.05
        pip_h = 3.95
        bar_w = 5.6

        def build_pill_row(active_i: int) -> VGroup:
            pills = VGroup()
            for idx, sp in enumerate(app_specs):
                is_act = idx == active_i
                col = sp["accent"] if is_act else DIM
                fill = (TEAL_DIM if col == TEAL else AMBER_DIM if col == AMBER else "#232830") if is_act else SURFACE
                stroke = col if is_act else BORDER_SOFT
                pills.add(tag_chip(sp["chip"], color=INK if is_act else MUTED, stroke=stroke, fill=fill, size=13))
            return pills.arrange(RIGHT, buff=0.16).move_to([left_x, 1.85, 0])

        def build_app_panel(sp: dict) -> VGroup:
            acc = sp["accent"]
            card_box = hairline_box(5.9, 2.55, stroke=acc, fill=SURFACE, radius=0.12, sw=1.5).move_to([left_x, 0.2, 0])
            title_t = txt(sp["title"], size=26, color=INK, weight="BOLD")
            sub_t = mono(sp["sub"], size=12, color=acc)
            bullet_grp = VGroup(*[txt(f"·  {line}", size=14, color=MUTED) for line in sp["bullets"]]).arrange(
                DOWN, buff=0.14, aligned_edge=LEFT
            )
            inner = VGroup(title_t, sub_t, bullet_grp).arrange(DOWN, buff=0.18, aligned_edge=LEFT)
            if inner.width > 5.35:
                inner.scale(5.35 / inner.width)
            inner.move_to(card_box)

            track = hairline_box(bar_w, 0.26, stroke=BORDER, fill=SURFACE, radius=0.05, sw=1.0).move_to([left_x, -1.55, 0])
            fill = Rectangle(
                width=max(0.15, bar_w * sp["arena_frac"]),
                height=0.22,
                fill_color=acc,
                fill_opacity=0.88,
                stroke_width=0,
            ).align_to(track, LEFT).set_y(-1.55)
            cap = mono(sp["arena_lbl"], size=12, color=acc).next_to(track, DOWN, buff=0.14)
            return VGroup(card_box, inner, track, fill, cap)

        def build_pip_caption(step: dict, acc: str) -> VGroup:
            key_s = step.get("key", "")
            lbl_s = step.get("label", "")
            text = f"[{key_s}]  {lbl_s}" if key_s else lbl_s
            return VGroup(txt(text, size=15, color=acc, weight="SEMIBOLD")).move_to([pip_pos[0], -2.28, 0])

        self.play(FadeIn(h_apps), FadeIn(note_apps), run_time=0.45)

        cur_pills = None
        cur_panel = None
        cur_pip_frame = None
        cur_pip_img = None
        cur_pip_hdr = None
        cur_pip_cap = None

        for idx, sp in enumerate(app_specs):
            c0, c1 = sp["chap"]
            self.set_chapter(4, c0)
            acc = sp["accent"]
            new_pills = build_pill_row(idx)
            new_panel = build_app_panel(sp)

            clip_tl_path = CLIPS_DIR / sp["clip"] / "timeline.json"
            has_clip = clip_tl_path.exists()
            if has_clip:
                clip_dir, c_steps = load_timeline(sp["clip"])
                new_pip_img = load_lcd_png(clip_dir / c_steps[0]["file"], height=pip_h).move_to(pip_pos)
                new_pip_frame = lcd_frame(new_pip_img, stroke=acc, buff=0.09, radius=0.12)
                new_pip_hdr = mono("仿真 LCD 实录 · 320×280", size=12, color=MUTED).next_to(new_pip_frame, UP, buff=0.14)
                new_pip_cap = build_pip_caption(c_steps[0], acc)
            else:
                c_steps = []
                ph_box = hairline_box(pip_h * (320 / 280), pip_h, stroke=acc, fill="#050608", radius=0.12, sw=1.4).move_to(pip_pos)
                ph_txt = VGroup(
                    txt("待录制仿真画面", size=18, color=MUTED),
                    mono(f"clips/{sp['clip']}", size=12, color=DIM),
                ).arrange(DOWN, buff=0.12).move_to(ph_box)
                new_pip_frame = ph_box
                new_pip_img = ph_txt
                new_pip_hdr = mono("仿真 LCD 实录 · 320×280", size=12, color=MUTED).next_to(ph_box, UP, buff=0.14)
                new_pip_cap = VGroup(mono("record_clips.py --only sd_apps", size=12, color=DIM)).move_to([pip_pos[0], -2.28, 0])

            t_beat = float(self.renderer.time)
            self.mark_beat(sp["beat"], gap=sp["gap"])

            if cur_panel is None:
                self.play(
                    FadeIn(new_pills),
                    FadeIn(new_panel, shift=RIGHT * 0.14),
                    FadeIn(new_pip_frame),
                    FadeIn(new_pip_img),
                    FadeIn(new_pip_hdr),
                    FadeIn(new_pip_cap),
                    run_time=0.65,
                )
            else:
                self.remove(cur_pills, cur_pip_img, cur_pip_cap)
                self.play(
                    FadeOut(cur_panel, shift=LEFT * 0.1),
                    FadeOut(cur_pip_frame),
                    FadeOut(cur_pip_hdr),
                    FadeIn(new_pills),
                    FadeIn(new_panel, shift=RIGHT * 0.1),
                    FadeIn(new_pip_frame),
                    FadeIn(new_pip_img),
                    FadeIn(new_pip_hdr),
                    FadeIn(new_pip_cap),
                    run_time=0.5,
                )

            cur_pills = new_pills
            cur_panel = new_panel
            cur_pip_frame = new_pip_frame
            cur_pip_img = new_pip_img
            cur_pip_hdr = new_pip_hdr
            cur_pip_cap = new_pip_cap

            if has_clip and c_steps:
                # Continuous gameplay uses the emulator clock (1 ms/tick).
                # Keep authored holds for the title, level intro and final still.
                realtime = sp.get("realtime", False)
                if realtime:
                    for current, following in zip(c_steps, c_steps[1:]):
                        if current["key"] in ("", "MENU"):
                            continue
                        delta = following["ticks"] - current["ticks"]
                        if delta > 0:
                            current["hold"] = delta / 1000
                beat_meta = self.tts_beats.get(sp["beat"])
                raw_total = sum(float(st["hold"]) for st in c_steps)
                if not realtime and beat_meta and raw_total > 0:
                    target_span = max(2.2, float(beat_meta["duration"]) - 0.55)
                    scale = target_span / raw_total
                else:
                    target_span = raw_total
                    scale = 1.0

                if len(c_steps) > 12:
                    # High-FPS smooth video playback via single UpdateFromAlphaFunc on pixel_array
                    # Use native 320x280 (scale=1) + NEAREST resampling for 4x lower memory & faster render
                    frames_rgba = [load_lcd_rgba(clip_dir / st["file"], scale=1) for st in c_steps]
                    cur_pip_img.set_resampling_algorithm(Image.Resampling.NEAREST)
                    cur_pip_img.pixel_array = frames_rgba[0]
                    cur_pip_img.orig_alpha_pixel_array = frames_rgba[0][:, :, 3].copy()

                    cum_t: list[float] = []
                    acc_t = 0.0
                    for st in c_steps:
                        acc_t += float(st["hold"])
                        cum_t.append(acc_t / max(1e-6, raw_total))

                    state_box = {"idx": 0, "cap_key": (c_steps[0].get("key", ""), c_steps[0].get("label", ""))}

                    def update_pip(mob, alpha: float):
                        fi = bisect.bisect_left(cum_t, alpha)
                        if fi >= len(frames_rgba):
                            fi = len(frames_rgba) - 1
                        if fi != state_box["idx"]:
                            state_box["idx"] = fi
                            cur_pip_img.pixel_array = frames_rgba[fi]
                            st = c_steps[fi]
                            ck = (st.get("key", ""), st.get("label", ""))
                            if ck != state_box["cap_key"]:
                                state_box["cap_key"] = ck
                                cur_pip_cap.become(build_pip_caption(st, acc))

                    # Animate both image and caption together so caption is not baked into static_image
                    self.play(
                        UpdateFromAlphaFunc(cur_pip_img, update_pip),
                        UpdateFromAlphaFunc(cur_pip_cap, lambda m, a: None),
                        run_time=max(2.0, target_span),
                        rate_func=linear,
                    )
                    self.set_chapter(4, c1)
                else:
                    self.wait(max(0.35, float(c_steps[0]["hold"]) * scale))
                    n_rest = max(1, len(c_steps) - 1)
                    for k, st in enumerate(c_steps[1:], start=1):
                        self.set_chapter(4, c0 + (c1 - c0) * (k / n_rest))
                        nxt_img = load_lcd_png(clip_dir / st["file"], height=pip_h).move_to(pip_pos)
                        nxt_cap = build_pip_caption(st, acc)
                        self.remove(cur_pip_img, cur_pip_cap)
                        self.add(nxt_img, nxt_cap)
                        cur_pip_img = nxt_img
                        cur_pip_cap = nxt_cap
                        self.wait(max(0.35, float(st["hold"]) * scale))

            self.hold_until_beat(sp["beat"], float(self.renderer.time) - t_beat, min_wait=0.5, gap=sp["gap"])

        self.play(
            FadeOut(h_apps),
            FadeOut(note_apps),
            FadeOut(cur_pills),
            FadeOut(cur_panel),
            FadeOut(cur_pip_frame),
            FadeOut(cur_pip_img),
            FadeOut(cur_pip_hdr),
            FadeOut(cur_pip_cap),
            run_time=0.5,
        )

    # ------------------------------------------------------------------
    # ACT 6: 虚拟机 — 控制台导览 · MCP · ID-52 PLUS & ID-50
    # ------------------------------------------------------------------
    def act6_emulator(self):
        self.set_chapter(5, 0.2)
        console_im = load_photo_png(IMG_DIR / "console.png", width=8.5).shift(UP * 0.28)
        c_frame = lcd_frame(console_im, stroke=BORDER, buff=0.07, radius=0.12)
        t_6a = float(self.renderer.time)
        console_duration = self.mark_beat("6a", gap=0.45)
        self.play(FadeIn(c_frame), FadeIn(console_im), run_time=0.7)

        cl, ct = console_im.get_left()[0], console_im.get_top()[1]
        cw, ch = console_im.width, console_im.height

        def region_rect(x0, y0, x1, y1, color):
            return RoundedRectangle(
                width=(x1 - x0) * cw, height=(y1 - y0) * ch, corner_radius=0.06,
                fill_opacity=0.0, stroke_color=color, stroke_width=2.6,
            ).move_to([cl + ((x0 + x1) / 2) * cw, ct - ((y0 + y1) / 2) * ch, 0])

        spots = [
            (region_rect(0.016, 0.147, 0.313, 0.916, TEAL), "面板交互：实时 LCD · 实体按键 · 双联旋钮 · PTT / SQL", TEAL),
            (region_rect(0.326, 0.147, 0.479, 0.969, AMBER), "硬件监控树：CPU · 中断 · GPIO · ADC · 电源 · 音频 · 副控 · 存储 · GPS · 蓝牙", AMBER),
            (region_rect(0.479, 0.147, 0.984, 0.969, "#2563EB"), "运行总览：仿真时间 · 运行模式 · 指令数 · 中断统计", INK),
        ]
        cur_s, cur_c = None, None
        for idx, (rect, cap_str, col) in enumerate(spots):
            self.set_chapter(5, 0.25 + idx * 0.14)
            cap = txt(cap_str, size=16, color=col).move_to([0, -2.85, 0])
            if cur_s is None:
                self.play(Create(rect), FadeIn(cap), run_time=0.55)
            else:
                self.play(ReplacementTransform(cur_s, rect), FadeOut(cur_c), FadeIn(cap), run_time=0.55)
            cur_s, cur_c = rect, cap
            self.wait(max(1.25, (console_duration - 2.35) / len(spots)))

        self.hold_until_beat("6a", float(self.renderer.time) - t_6a, min_wait=0.4, gap=0.45)
        self.play(FadeOut(c_frame), FadeOut(console_im), FadeOut(cur_s), FadeOut(cur_c), run_time=0.45)

        # MCP interface
        self.set_chapter(5, 0.68)
        hm = heading("原生提供 MCP 接口")
        ai_n = cell_card("AI Agent", "Claude / Codex / 自动化", "读屏 · 规划 · 回归测试", TEAL, width=3.15, height=1.7).move_to(LEFT * 4.2 + DOWN * 0.05)
        mcp_n = cell_card("MCP Server", "id52-emu mcp", "press_key · turn_encoder\nscreen · inspect_device", AMBER, width=3.5, height=1.7).move_to(DOWN * 0.05)
        vm_n = cell_card("同一虚拟机时钟", "共享状态 & 快照", "浏览器与 MCP 实时同步", INK, width=3.15, height=1.7).move_to(RIGHT * 4.2 + DOWN * 0.05)
        l1 = dot_arrow(ai_n.get_right(), mcp_n.get_left(), color=TEAL)
        l2 = dot_arrow(mcp_n.get_right(), vm_n.get_left(), color=AMBER)
        tools_bar = VGroup(
            mono('control("run")', size=14, color=MUTED),
            mono('press_key("MENU")', size=14, color=TEAL),
            mono("screen() → PNG", size=14, color=AMBER),
            mono("read_memory()", size=14, color=MUTED),
        ).arrange(RIGHT, buff=0.5).move_to([0, -1.95, 0])
        hw_strip = mono(
            "RX71M  ·  STM32L051 5线同步 (53 B帧)  ·  双片 GT24C1024 页交织  ·  CMT1→DMAC0→DAC  ·  SDHI  ·  SCI1 DSP",
            size=12, color=DIM,
        ).move_to([0, -2.65, 0])

        t_6b = float(self.renderer.time)
        self.mark_beat("6b", gap=0.45)
        self.play(FadeIn(hm), FadeIn(ai_n), FadeIn(mcp_n), FadeIn(vm_n), Create(l1), Create(l2), FadeIn(tools_bar), FadeIn(hw_strip), run_time=0.95)
        self.hold_until_beat("6b", float(self.renderer.time) - t_6b, min_wait=3.0, gap=0.45)
        self.play(FadeOut(hm), FadeOut(ai_n), FadeOut(mcp_n), FadeOut(vm_n), FadeOut(l1), FadeOut(l2), FadeOut(tools_bar), FadeOut(hw_strip), run_time=0.45)

        # Multi-model real clips: ID-52 PLUS & ID-50
        self.set_chapter(5, 0.88)
        hmm = heading("多机型适配")
        p_dir, p_steps = load_timeline("act3_plus")
        i_dir, i_steps = load_timeline("act3_id50")
        p_pos, i_pos = LEFT * 3.15 + DOWN * 0.12, RIGHT * 3.15 + DOWN * 0.12
        p_img = load_lcd_png(p_dir / p_steps[0]["file"], height=3.55).move_to(p_pos)
        i_img = load_lcd_png(i_dir / i_steps[0]["file"], height=3.55).move_to(i_pos)
        p_frame = lcd_frame(p_img, stroke=TEAL, buff=0.09, radius=0.12)
        i_frame = lcd_frame(i_img, stroke=AMBER, buff=0.09, radius=0.12)
        p_lbl = VGroup(txt("ID-52 PLUS", size=20, color=INK, weight="BOLD"), mono("320×280 ST7796S", size=13, color=MUTED)).arrange(DOWN, buff=0.05).next_to(p_frame, DOWN, buff=0.18)
        i_lbl = VGroup(txt("ID-50", size=20, color=INK, weight="BOLD"), mono("128×104 单色 · AMBE", size=13, color=MUTED)).arrange(DOWN, buff=0.05).next_to(i_frame, DOWN, buff=0.18)

        t_6c = float(self.renderer.time)
        self.mark_beat("6c", gap=0.9)
        self.play(FadeIn(hmm), FadeIn(p_frame), FadeIn(p_img), FadeIn(p_lbl), FadeIn(i_frame), FadeIn(i_img), FadeIn(i_lbl), run_time=0.75)
        self.wait(0.8)
        for k in range(1, max(len(p_steps), len(i_steps))):
            self.set_chapter(5, 0.88 + 0.12 * (k / max(1, max(len(p_steps), len(i_steps)) - 1)))
            if k < len(p_steps):
                np_img = load_lcd_png(p_dir / p_steps[k]["file"], height=3.55).move_to(p_pos)
                self.remove(p_img)
                self.add(np_img)
                p_img = np_img
            if k < len(i_steps):
                ni_img = load_lcd_png(i_dir / i_steps[k]["file"], height=3.55).move_to(i_pos)
                self.remove(i_img)
                self.add(ni_img)
                i_img = ni_img
            self.wait(0.75)

        self.hold_until_beat("6c", float(self.renderer.time) - t_6c, min_wait=1.5, gap=0.9)
        self.play(FadeOut(hmm), FadeOut(p_frame), FadeOut(p_img), FadeOut(p_lbl), FadeOut(i_frame), FadeOut(i_img), FadeOut(i_lbl), run_time=0.6)

        # Open-source repository closing card (minimal matte-obsidian style)
        self.set_chapter(5, 1.0)
        t_6d = float(self.renderer.time)
        self.mark_beat("6d", gap=1.0)

        outro_title = txt("项目已开源", size=34, color=INK, weight="BOLD").shift(UP * 0.95)
        url_text = mono("github.com/tautcony/id52-workbench", size=24, color=TEAL)
        url_box = hairline_box(url_text.width + 0.9, 0.96, stroke=TEAL, fill=TEAL_DIM, radius=0.1, sw=1.3).move_to(DOWN * 0.15)
        url_text.move_to(url_box)
        outro_foot = txt("固件分析 · 汉化与扩展 · 硬件虚拟机", size=16, color=MUTED).next_to(url_box, DOWN, buff=0.42)

        self.play(FadeIn(outro_title, shift=DOWN * 0.12), run_time=0.55)
        self.play(Create(url_box), Write(url_text), FadeIn(outro_foot, shift=UP * 0.1), run_time=0.85)
        self.hold_until_beat("6d", float(self.renderer.time) - t_6d, min_wait=2.0, gap=1.0)
        self.play(FadeOut(outro_title), FadeOut(url_box), FadeOut(url_text), FadeOut(outro_foot), run_time=0.75)
