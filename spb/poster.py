# -*- coding: utf-8 -*-
"""16:9 用户名海报（1080×594）—— 黑底暗纹 + @用户名 + Collectible Username"""
from __future__ import annotations

import io
import math
import random
import re
import threading
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 594

FONT_NAME_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
]
FONT_SUB_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc",
]


def _pick(cands):
    for p in cands:
        try:
            ImageFont.truetype(p, 20)
            return p
        except Exception:
            continue
    return None


FONT_NAME = _pick(FONT_NAME_CANDIDATES)
FONT_SUB = _pick(FONT_SUB_CANDIDATES)


def _gradient() -> Image.Image:
    """径向渐变：#1c1e1d 中心 → #0b0c0c 边缘"""
    sw, sh = 108, 60
    small = Image.new("RGB", (sw, sh))
    px = small.load()
    assert px is not None
    cx, cy = sw / 2, sh * 0.42
    for y in range(sh):
        for x in range(sw):
            d = math.hypot((x - cx) / (sw * 0.62), (y - cy) / (sh * 0.70))
            t = min(1.0, d)
            r = int(30 - 18 * t)
            g = int(32 - 20 * t)
            b = int(31 - 19 * t)
            px[x, y] = (max(r, 8), max(g, 9), max(b, 9))
    return small.resize((W, H), Image.Resampling.BICUBIC).filter(ImageFilter.GaussianBlur(6))


def _plane(draw: ImageDraw.ImageDraw, cx, cy, s, fill):
    """纸飞机"""
    pts = [(cx - s, cy + s * 0.45), (cx + s, cy - s * 0.35), (cx - s * 0.15, cy - s * 0.05),
           (cx - s * 0.35, cy + s * 0.55), (cx - s * 0.05, cy + s * 0.25), (cx + s * 0.5, cy + s * 0.1)]
    draw.polygon(pts, fill=fill)


def _crown(draw: ImageDraw.ImageDraw, cx, cy, s, fill):
    pts = [(cx - s, cy + s * 0.45), (cx - s, cy - s * 0.25), (cx - s * 0.45, cy + s * 0.05),
           (cx, cy - s * 0.55), (cx + s * 0.45, cy + s * 0.05), (cx + s, cy - s * 0.25),
           (cx + s, cy + s * 0.45)]
    draw.polygon(pts, fill=fill)
    draw.rectangle([cx - s, cy + s * 0.55, cx + s, cy + s * 0.72], fill=fill)


def _diamond(draw: ImageDraw.ImageDraw, cx, cy, s, fill):
    pts = [(cx, cy - s), (cx + s * 0.8, cy - s * 0.15), (cx, cy + s), (cx - s * 0.8, cy - s * 0.15)]
    draw.polygon(pts, fill=fill)


def _star4(draw: ImageDraw.ImageDraw, cx, cy, s, fill):
    pts = []
    for i in range(8):
        ang = i * math.pi / 4
        rr = s if i % 2 == 0 else s * 0.32
        pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
    draw.polygon(pts, fill=fill)


def _star5(draw: ImageDraw.ImageDraw, cx, cy, s, fill):
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rr = s if i % 2 == 0 else s * 0.45
        pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
    draw.polygon(pts, fill=fill)


def _sparkle(draw: ImageDraw.ImageDraw, cx, cy, s, fill):
    draw.line([(cx - s, cy), (cx + s, cy)], fill=fill, width=max(1, int(s * 0.2)))
    draw.line([(cx, cy - s), (cx, cy + s)], fill=fill, width=max(1, int(s * 0.2)))
    _star4(draw, cx, cy, s * 0.45, fill)


def build_base() -> Image.Image:
    """背景 + 暗纹，启动时生成一次，常驻内存（约 1.9MB）。"""
    base = _gradient()
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    rnd = random.Random(20261226)
    shapes = [_plane, _crown, _diamond, _star5, _star4, _sparkle]
    # 沿边缘/四角分布，中间留白
    spots = []
    for _ in range(46):
        x = rnd.uniform(0, W)
        y = rnd.uniform(0, H)
        # 中间 60% 区域避开（文字区）
        if 0.16 * W < x < 0.84 * W and 0.30 * H < y < 0.72 * H:
            continue
        spots.append((x, y, rnd.uniform(12, 34), rnd.choice(shapes), rnd.randint(18, 38)))
    for x, y, s, fn, a in spots:
        fn(d, x, y, s, (255, 255, 255, a))
    layer = layer.filter(ImageFilter.GaussianBlur(0.7))
    out = Image.alpha_composite(base.convert("RGBA"), layer).convert("RGB")
    return out


_BASE: Image.Image | None = None
_BASE_LOCK = threading.Lock()
_RENDER_LOCK = threading.Lock()


def get_base() -> Image.Image:
    global _BASE
    if _BASE is None:
        with _BASE_LOCK:
            if _BASE is None:
                _BASE = build_base()
    return _BASE


@lru_cache(maxsize=32)
def _font(path: str | None, size: int):
    if path:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow 10.0 的默认字体尚无 size 参数。
        return ImageFont.load_default()


@lru_cache(maxsize=32)
def render(name: str) -> bytes:
    """生成 1080×594 JPEG 字节。"""
    if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", name):
        raise ValueError("invalid username for poster")
    # Pillow 字体对象复用时串行绘制，避免多个 to_thread 同时扩张临时图层内存。
    with _RENDER_LOCK:
        return _render(name)


def _render(name: str) -> bytes:
    img = get_base().copy()
    d = ImageDraw.Draw(img)
    text = "@" + name

    # 自适应字号
    size = 128
    font = _font(FONT_NAME, size)
    while size > 16:
        box = d.textbbox((0, 0), text, font=font)
        if box[2] - box[0] <= 940:
            break
        size -= 4
        font = _font(FONT_NAME, size)

    box = d.textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    tx = (W - tw) / 2 - box[0]
    ty = H * 0.43 - th / 2 - box[1]
    # 轻微阴影
    d.text((tx + 2, ty + 3), text, font=font, fill=(0, 0, 0))
    d.text((tx, ty), text, font=font, fill=(252, 253, 254))

    sub = "Collectible Username"
    ssize = 34
    sfont = _font(FONT_SUB, ssize)
    sb = d.textbbox((0, 0), sub, font=sfont)
    sw = sb[2] - sb[0]
    d.text(((W - sw) / 2 - sb[0], H * 0.66), sub, font=sfont, fill=(138, 143, 140))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue()
