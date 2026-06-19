"""Frame rendering: build a lit, 3D-extruded, shaded text sprite and animate it.

Pipeline per render:
  1. Build the text sprite once at the largest scale we'll need (supersampled).
       - glyph mask -> 3D extrusion body -> gradient face -> bevel lighting
  2. For each frame, downscale that sprite to the current animated scale and
     paste it onto a transparent canvas at the current motion position.

Downscaling a high-res sprite (LANCZOS) keeps edges crisp and is much faster
than re-lighting the geometry every frame.
"""

from __future__ import annotations

import math
import os
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

from .config import RenderConfig

# Common font fallbacks per platform, tried in order when no font is chosen.
_FONT_FALLBACKS = [
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/Library/Fonts/Arial.ttf",
]


def load_font(font_path: str, px: int) -> ImageFont.FreeTypeFont:
    """Load a TrueType font at ``px`` size, falling back to a system font."""
    candidates = [font_path] if font_path else []
    candidates += _FONT_FALLBACKS
    for path in candidates:
        if path and os.path.exists(path):
            try:
                return ImageFont.truetype(path, px)
            except OSError:
                continue
    # Last resort: PIL's built-in bitmap font (size arg ignored).
    return ImageFont.load_default()


def _angle_vec(deg: float) -> Tuple[float, float]:
    """Unit vector for a screen-space angle (y-up): returns (dx, dy) with y-down px."""
    rad = math.radians(deg)
    return math.cos(rad), -math.sin(rad)  # negate y so 90deg points up on screen


def _text_mask(text: str, font: ImageFont.FreeTypeFont, pad: int) -> Image.Image:
    """Render ``text`` to a tight L-mode alpha mask with ``pad`` px of margin."""
    # Measure with a throwaway draw context.
    tmp = Image.new("L", (10, 10), 0)
    d = ImageDraw.Draw(tmp)
    bbox = d.textbbox((0, 0), text, font=font)
    w = max(1, bbox[2] - bbox[0]) + pad * 2
    h = max(1, bbox[3] - bbox[1]) + pad * 2
    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    d.text((pad - bbox[0], pad - bbox[1]), text, fill=255, font=font)
    return mask


def _gradient_fill(size: Tuple[int, int], top, bottom) -> np.ndarray:
    """Vertical RGB gradient as a (h, w, 3) float array in 0..255."""
    w, h = size
    t = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]   # (h,1)
    top = np.array(top, dtype=np.float32)
    bottom = np.array(bottom, dtype=np.float32)
    col = top[None, None, :] * (1 - t)[..., None] + bottom[None, None, :] * t[..., None]
    return np.repeat(col, w, axis=1)


def build_sprite(cfg: RenderConfig, render_px: int) -> Image.Image:
    """Build the full 3D/lit/shaded text sprite as an RGBA image at ``render_px`` font size."""
    ss = max(1, int(cfg.supersample))
    px = render_px * ss
    depth = int(round(cfg.depth * render_px / max(1, cfg.font_size) * ss))
    pad = max(8 * ss, depth + 6 * ss)

    font = load_font(cfg.font_path, px)
    face_mask = _text_mask(cfg.text, font, pad)
    w, h = face_mask.size
    face_a = np.asarray(face_mask, dtype=np.float32) / 255.0  # (h,w) 0..1

    # --- 3D extrusion body -------------------------------------------- #
    # Stack offset copies of the mask along the extrude direction; the deeper a
    # layer is, the darker (lerp depth_color -> face base colour).
    ex, ey = _angle_vec(cfg.extrude_angle)
    out = np.zeros((h, w, 4), dtype=np.float32)  # accumulate RGBA, premultiplied feel
    face_base = np.array(cfg.color_bottom, dtype=np.float32)
    depth_col = np.array(cfg.depth_color, dtype=np.float32)

    steps = max(1, depth)
    for i in range(steps, 0, -1):
        ox = int(round(ex * i))
        oy = int(round(ey * i))
        layer = np.roll(np.roll(face_a, oy, axis=0), ox, axis=1)
        # roll wraps; zero out the wrapped band so edges don't ghost
        if oy > 0:
            layer[:oy, :] = 0
        elif oy < 0:
            layer[oy:, :] = 0
        if ox > 0:
            layer[:, :ox] = 0
        elif ox < 0:
            layer[:, ox:] = 0
        f = i / steps                       # 1 at back, ->0 near front
        col = depth_col * f + face_base * (1 - f)
        alpha = layer[..., None]
        rgb = col[None, None, :] * alpha
        # paint where this layer is opaque (painter's algorithm, back to front)
        m = layer > 0.001
        out[m, :3] = rgb[m]
        out[m, 3] = layer[m] * 255.0

    # --- Face: gradient shading --------------------------------------- #
    grad = _gradient_fill((w, h), cfg.color_top, cfg.color_bottom)  # (h,w,3)

    # --- Lighting / bevel on the face --------------------------------- #
    # Fake surface normals from the gradient of a blurred alpha (edges slope).
    blur_r = max(1.0, depth * 0.6)
    soft = np.asarray(
        face_mask.filter(ImageFilter.GaussianBlur(blur_r)), dtype=np.float32
    ) / 255.0
    gy, gx = np.gradient(soft)
    nz = np.full_like(soft, 0.55)            # surface "flatness"
    nlen = np.sqrt(gx * gx + gy * gy + nz * nz) + 1e-6
    nx, ny, nz = -gx / nlen, -gy / nlen, nz / nlen

    lx, ly = _angle_vec(cfg.light_angle)
    lz = 0.7
    llen = math.sqrt(lx * lx + ly * ly + lz * lz)
    lx, ly, lz = lx / llen, ly / llen, lz / llen

    diffuse = np.clip(nx * lx + ny * ly + nz * lz, 0, 1)
    shade = cfg.ambient + cfg.light_intensity * diffuse
    lit = grad * shade[..., None]

    # Specular highlight along edges (where the normal tilts toward the light).
    spec = np.power(diffuse, 8.0) * cfg.specular * 255.0
    lit = lit + spec[..., None]
    lit = np.clip(lit, 0, 255)

    # Composite the lit face on top of the extruded body.
    fa = face_a[..., None]
    out[..., :3] = lit * fa + out[..., :3] * (1 - fa)
    out[..., 3] = np.maximum(out[..., 3], face_a * 255.0)

    sprite = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGBA")

    # Down from supersample to the requested render size.
    if ss > 1:
        sprite = sprite.resize(
            (max(1, w // ss), max(1, h // ss)), Image.LANCZOS
        )
    return sprite


def _catmull_rom(p0, p1, p2, p3, t):
    """Centripetal-ish Catmull-Rom interpolation between p1 and p2 at t in [0,1]."""
    t2, t3 = t * t, t * t * t
    def comp(a, b, c, d):
        return 0.5 * ((2 * b) + (-a + c) * t +
                      (2 * a - 5 * b + 4 * c - d) * t2 +
                      (-a + 3 * b - 3 * c + d) * t3)
    return comp(p0[0], p1[0], p2[0], p3[0]), comp(p0[1], p1[1], p2[1], p3[1])


def path_position(cfg: RenderConfig, p: float) -> Tuple[float, float]:
    """Center position along the plotted path at progress p in [0,1]."""
    pts = [tuple(pt) for pt in cfg.path]
    if not pts:
        return cfg.width / 2.0, cfg.height / 2.0
    if len(pts) == 1:
        return float(pts[0][0]), float(pts[0][1])

    n = len(pts) - 1
    pos = max(0.0, min(1.0, p)) * n
    i = min(int(pos), n - 1)
    t = pos - i
    if not cfg.path_smooth:
        a, b = pts[i], pts[i + 1]
        return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
    p0 = pts[i - 1] if i > 0 else pts[i]
    p1 = pts[i]
    p2 = pts[i + 1]
    p3 = pts[i + 2] if i + 2 < len(pts) else pts[i + 1]
    return _catmull_rom(p0, p1, p2, p3, t)


def motion_position(cfg: RenderConfig, p: float, sprite_size) -> Tuple[float, float]:
    """Center position at progress p for the active motion mode (path or directional)."""
    if cfg.use_path and cfg.path:
        return path_position(cfg, p)

    sw, sh = sprite_size
    angle = cfg.resolved_motion_angle()
    cx, cy = cfg.width / 2.0, cfg.height / 2.0
    if angle is None:
        return cx, cy
    dx, dy = _angle_vec(angle)
    span = 0.5 * ((cfg.width + sw) * abs(dx) + (cfg.height + sh) * abs(dy)) * cfg.travel
    return cx - dx * span + (2 * dx * span) * p, cy - dy * span + (2 * dy * span) * p


def _scale_at(cfg: RenderConfig, p: float) -> float:
    """Scale multiplier at progress p in [0,1]."""
    if cfg.scale_mode == "none":
        return 1.0
    if cfg.scale_mode == "pulse":
        # start -> end -> start, smooth
        return cfg.scale_start + (cfg.scale_end - cfg.scale_start) * math.sin(math.pi * p)
    return cfg.scale_start + (cfg.scale_end - cfg.scale_start) * p  # linear


def render_frames(cfg: RenderConfig, progress=None) -> List[Image.Image]:
    """Render the full animation as a list of RGBA frames.

    ``progress`` is an optional callback ``fn(done, total)`` for UI feedback.
    """
    n = cfg.n_frames()
    max_scale = max(_scale_at(cfg, t / max(1, n - 1)) for t in range(n))
    max_scale = max(max_scale, 1e-3)

    # Build the sprite once at the largest scale we'll ever show, then shrink.
    base_render_px = max(8, int(round(cfg.font_size * max_scale)))
    sprite = build_sprite(cfg, base_render_px)
    sw, sh = sprite.size

    frames: List[Image.Image] = []
    for i in range(n):
        p = i / max(1, n - 1)
        scale = _scale_at(cfg, p)

        px_, py_ = motion_position(cfg, p, (sw, sh))

        frame = Image.new("RGBA", (cfg.width, cfg.height), tuple(cfg.background))

        rel = scale / max_scale  # sprite was built at max_scale
        tw = max(1, int(round(sw * rel)))
        th = max(1, int(round(sh * rel)))
        spr = sprite if rel == 1.0 else sprite.resize((tw, th), Image.LANCZOS)

        ox = int(round(px_ - tw / 2))
        oy = int(round(py_ - th / 2))
        frame.alpha_composite(spr, (ox, oy))
        frames.append(frame)

        if progress:
            progress(i + 1, n)

    return frames


def render_preview_frame(cfg: RenderConfig, p: float) -> Image.Image:
    """Render a single frame at progress ``p`` (0..1) for fast GUI preview."""
    n = cfg.n_frames()
    max_scale = max(_scale_at(cfg, t / max(1, n - 1)) for t in range(n))
    max_scale = max(max_scale, 1e-3)
    base_render_px = max(8, int(round(cfg.font_size * max_scale)))
    sprite = build_sprite(cfg, base_render_px)
    sw, sh = sprite.size

    px_, py_ = motion_position(cfg, p, (sw, sh))
    scale = _scale_at(cfg, p)
    rel = scale / max_scale
    tw, th = max(1, int(sw * rel)), max(1, int(sh * rel))
    spr = sprite if rel == 1.0 else sprite.resize((tw, th), Image.LANCZOS)

    frame = Image.new("RGBA", (cfg.width, cfg.height), tuple(cfg.background))
    frame.alpha_composite(spr, (int(px_ - tw / 2), int(py_ - th / 2)))
    return frame
