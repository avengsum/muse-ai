"""Pillow PNG story-card renderer for Cooper Wrapped with irreversible Gaussian blur."""

from __future__ import annotations

import io
import os
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

_CURRENCY_RE = re.compile(r"(?:₹|Rs\.?|INR|\$)\s?\d[\d,]*(?:\.\d{1,2})?", re.IGNORECASE)

_THEMES = {
    "midnight_ember": {"top": (18, 12, 28), "bottom": (58, 22, 18), "accent": (249, 115, 22), "card": (255, 255, 255, 20)},
    "cobalt_pulse": {"top": (11, 21, 44), "bottom": (22, 52, 108), "accent": (56, 189, 248), "card": (255, 255, 255, 20)},
    "emerald_focus": {"top": (7, 29, 24), "bottom": (14, 72, 56), "accent": (52, 211, 153), "card": (255, 255, 255, 20)},
    "violet_night": {"top": (24, 14, 46), "bottom": (64, 24, 96), "accent": (192, 132, 252), "card": (255, 255, 255, 20)},
    "crimson_rush": {"top": (32, 11, 20), "bottom": (96, 18, 42), "accent": (251, 113, 133), "card": (255, 255, 255, 20)},
}

_FONT_CANDIDATES_BOLD = (
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)
_FONT_CANDIDATES_REG = (
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REG
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default(size=size)


def _gradient_canvas(width: int, height: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    base = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(base)
    for y in range(height):
        t = y / max(1, height - 1)
        r = int(top[0] + (bottom[0] - top[0]) * t)
        g = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        draw.line([(0, y), (width, y)], fill=(r, g, b, 255))
    return base


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> list[str]:
    words = (text or "").split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _draw_text_with_blur_targets(
    draw: ImageDraw.ImageDraw,
    pos: tuple[int, int],
    lines: list[str],
    font: Any,
    fill: tuple[int, int, int, int],
    line_height: int,
    blur_boxes: list[tuple[int, int, int, int]],
    *,
    track_currency: bool,
):
    x0, y0 = pos
    for idx, line in enumerate(lines):
        y = y0 + idx * line_height
        if not track_currency:
            draw.text((x0, y), line, font=font, fill=fill)
            continue

        cursor_x = x0
        pos_i = 0
        for match in _CURRENCY_RE.finditer(line):
            prefix = line[pos_i : match.start()]
            if prefix:
                draw.text((cursor_x, y), prefix, font=font, fill=fill)
                pb = draw.textbbox((cursor_x, y), prefix, font=font)
                cursor_x = pb[2]
            tok = match.group(0)
            draw.text((cursor_x, y), tok, font=font, fill=fill)
            tb = draw.textbbox((cursor_x, y), tok, font=font)
            blur_boxes.append((tb[0] - 8, tb[1] - 6, tb[2] + 8, tb[3] + 6))
            cursor_x = tb[2]
            pos_i = match.end()
        tail = line[pos_i:]
        if tail:
            draw.text((cursor_x, y), tail, font=font, fill=fill)


def _apply_gaussian_blur_regions(image: Image.Image, boxes: list[tuple[int, int, int, int]]):
    w, h = image.size
    for bx0, by0, bx1, by1 in boxes:
        x0, y0 = max(0, bx0), max(0, by0)
        x1, y1 = min(w, bx1), min(h, by1)
        if x1 <= x0 or y1 <= y0:
            continue
        region = image.crop((x0, y0, x1, y1)).filter(ImageFilter.GaussianBlur(radius=22))
        image.paste(region, (x0, y0))
        overlay = ImageDraw.Draw(image, "RGBA")
        overlay.rounded_rectangle([x0, y0, x1, y1], radius=14, fill=(255, 255, 255, 42), outline=(255, 255, 255, 110), width=2)


def render_wrapped_card_png(
    card: dict[str, Any],
    *,
    period_label: str,
    agent_name: str = "Cooper",
    fmt: str = "story",
    blur: bool = False,
) -> bytes:
    is_story = (fmt or "story").lower() != "x"
    width, height = (1080, 1920) if is_story else (1600, 900)
    theme = _THEMES.get(str(card.get("theme") or "midnight_ember"), _THEMES["midnight_ember"])
    accent = theme["accent"]

    canvas = _gradient_canvas(width, height, theme["top"], theme["bottom"])
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse([width - 520, -180, width + 180, 520], fill=(*accent, 52))
    gdraw.ellipse([-220, height - 480, 440, height + 180], fill=(*accent, 36))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=90))
    canvas = Image.alpha_composite(canvas, glow)

    draw = ImageDraw.Draw(canvas, "RGBA")
    pad = 86 if is_story else 90
    content_w = width - pad * 2
    blur_boxes: list[tuple[int, int, int, int]] = []

    f_badge = _load_font(28 if is_story else 24, bold=True)
    f_kicker = _load_font(34 if is_story else 26, bold=True)
    f_hero = _load_font(128 if is_story else 96, bold=True)
    f_hero_lbl = _load_font(34 if is_story else 26, bold=False)
    f_head = _load_font(58 if is_story else 44, bold=True)
    f_sub = _load_font(36 if is_story else 28, bold=False)
    f_bar_lbl = _load_font(24 if is_story else 20, bold=True)
    f_footer = _load_font(26 if is_story else 22, bold=True)

    # Top pill
    y_cursor = 110 if is_story else 64
    badge_text = f"{agent_name.upper()} RECAP  •  {period_label.upper()}"
    bb = draw.textbbox((0, 0), badge_text, font=f_badge)
    pill_w = (bb[2] - bb[0]) + 48
    pill_h = (bb[3] - bb[1]) + 28
    draw.rounded_rectangle([pad, y_cursor, pad + pill_w, y_cursor + pill_h], radius=pill_h // 2, fill=(255, 255, 255, 26), outline=(255, 255, 255, 65), width=2)
    draw.text((pad + 24, y_cursor + 12), badge_text, font=f_badge, fill=(248, 250, 252, 240))

    # Kicker
    y_cursor += pill_h + (80 if is_story else 42)
    draw.text((pad, y_cursor), str(card.get("kicker") or "INSIGHT").upper(), font=f_kicker, fill=(*accent, 255))

    # Hero Stat
    y_cursor += (54 if is_story else 40)
    hero_stat = str(card.get("hero_stat") or "")
    draw.text((pad, y_cursor), hero_stat, font=f_hero, fill=(255, 255, 255, 255))
    hb = draw.textbbox((pad, y_cursor), hero_stat, font=f_hero)
    if blur and _CURRENCY_RE.search(hero_stat):
        blur_boxes.append((hb[0] - 14, hb[1] - 10, hb[2] + 14, hb[3] + 12))

    y_cursor = hb[3] + 18
    draw.text((pad, y_cursor), str(card.get("hero_stat_label") or ""), font=f_hero_lbl, fill=(203, 213, 225, 230))

    # Headline + Subtext
    y_cursor += (96 if is_story else 54)
    head_lines = _wrap_lines(draw, str(card.get("headline") or ""), f_head, content_w if is_story else int(content_w * 0.58))
    _draw_text_with_blur_targets(
        draw,
        (pad, y_cursor),
        head_lines[:4],
        f_head,
        (255, 255, 255, 255),
        74 if is_story else 56,
        blur_boxes,
        track_currency=blur,
    )
    y_cursor += len(head_lines[:4]) * (74 if is_story else 56) + (28 if is_story else 18)

    sub_lines = _wrap_lines(draw, str(card.get("subtext") or ""), f_sub, content_w if is_story else int(content_w * 0.58))
    _draw_text_with_blur_targets(
        draw,
        (pad, y_cursor),
        sub_lines[:3],
        f_sub,
        (203, 213, 225, 235),
        48 if is_story else 38,
        blur_boxes,
        track_currency=blur,
    )

    # Mini Bar Visualization
    viz = card.get("viz") or {}
    labels = list(viz.get("labels") or [])[:9]
    values = [float(v) for v in (viz.get("values") or [])[:9]]
    if labels and values:
        chart_x = pad if is_story else int(width * 0.62)
        chart_y = (height - 520) if is_story else 210
        chart_w = content_w if is_story else int(width * 0.31)
        chart_h = 300 if is_story else 450
        draw.rounded_rectangle([chart_x, chart_y, chart_x + chart_w, chart_y + chart_h], radius=28, fill=theme["card"], outline=(255, 255, 255, 38), width=2)

        n = len(values)
        max_v = max(values) or 1.0
        inner_pad = 36
        bar_area_w = chart_w - inner_pad * 2
        bar_area_h = chart_h - 110
        slot_w = bar_area_w / max(1, n)
        bar_w = max(18, min(68, int(slot_w * 0.56)))
        hi_idx = viz.get("highlight_index")
        if hi_idx is None:
            hi_idx = max(range(n), key=lambda i: values[i])

        for idx, val in enumerate(values):
            bx = int(chart_x + inner_pad + idx * slot_w + (slot_w - bar_w) / 2)
            bh = max(14, int((val / max_v) * bar_area_h))
            by = chart_y + 42 + (bar_area_h - bh)
            bar_color = (*accent, 255) if idx == hi_idx else (255, 255, 255, 88)
            draw.rounded_rectangle([bx, by, bx + bar_w, chart_y + 42 + bar_area_h], radius=10, fill=bar_color)
            lbl = str(labels[idx])[:6]
            lb = draw.textbbox((0, 0), lbl, font=f_bar_lbl)
            draw.text((bx + (bar_w - (lb[2] - lb[0])) // 2, chart_y + chart_h - 52), lbl, font=f_bar_lbl, fill=(226, 232, 240, 220))

    if blur and blur_boxes:
        _apply_gaussian_blur_regions(canvas, blur_boxes)

    # Footer
    footer_y = height - (100 if is_story else 72)
    draw = ImageDraw.Draw(canvas, "RGBA")
    privacy_note = "AMOUNTS BLURRED  •  " if blur else ""
    draw.text((pad, footer_y), f"{privacy_note}GENERATED BY {agent_name.upper()}  •  COOPER AI", font=f_footer, fill=(226, 232, 240, 190))

    buf = io.BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
