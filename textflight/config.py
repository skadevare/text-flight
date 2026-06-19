"""Render configuration for TextFlight.

A single ``RenderConfig`` dataclass holds every knob the renderer and GUI use.
It is plain data: serialisable to/from a dict so presets can be saved as JSON.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from typing import Tuple

RGBA = Tuple[int, int, int, int]
RGB = Tuple[int, int, int]

# Motion direction presets, expressed as an angle in degrees.
# 0 = move right, 90 = move up, 180 = left, 270 = down (screen-space, y-up).
DIRECTIONS = {
    "left": 180.0,
    "right": 0.0,
    "up": 90.0,
    "down": 270.0,
    "up-left": 135.0,
    "up-right": 45.0,
    "down-left": 225.0,
    "down-right": 315.0,
    "static": None,
}

SCALE_MODES = ("none", "linear", "pulse")


@dataclass
class RenderConfig:
    # --- Text & font ---
    text: str = "TextFlight"
    font_path: str = ""          # empty -> renderer picks a default system font
    font_size: int = 140         # nominal glyph height in px at scale 1.0

    # --- Canvas / timing ---
    width: int = 1280
    height: int = 720
    fps: int = 30
    duration: float = 3.0        # seconds
    background: RGBA = (0, 0, 0, 0)   # transparent by default

    # --- Motion ---
    direction: str = "right"     # key in DIRECTIONS, or "angle" to use motion_angle
    motion_angle: float = 0.0    # used when direction == "angle"
    # Fraction of a full off-screen->off-screen pass to travel over the clip.
    # 1.0 = enters one side and exits the other exactly once.
    travel: float = 1.0

    # --- Custom plotted path (overrides direction when enabled) ---
    use_path: bool = False
    # Waypoints as [x, y] in canvas pixels; values may be negative or exceed
    # width/height so the text can travel off-screen.
    path: list = field(default_factory=list)
    path_interval: float = 0.5   # seconds between consecutive waypoints
    path_smooth: bool = False    # Catmull-Rom smoothing vs straight segments

    # --- Scale animation (upscale / downscale while moving) ---
    scale_mode: str = "linear"   # none | linear | pulse
    scale_start: float = 0.6
    scale_end: float = 1.3

    # --- Shading (gradient face fill) ---
    color_top: RGB = (255, 210, 90)
    color_bottom: RGB = (255, 120, 0)

    # --- 3D extrusion ---
    depth: int = 18              # extrusion thickness in px (0 = flat)
    extrude_angle: float = 315.0  # direction the body extrudes toward (deg, y-up)
    depth_color: RGB = (90, 35, 0)   # colour of the deepest part of the body

    # --- Lighting / bevel ---
    light_angle: float = 135.0   # direction light comes from (deg, y-up)
    light_intensity: float = 0.9  # 0..2, strength of the diffuse bevel shading
    ambient: float = 0.55        # 0..1, base lighting so faces never go black
    specular: float = 0.6        # 0..1, edge highlight strength

    # --- Quality ---
    supersample: int = 3         # internal AA factor (1-4); higher = smoother/slower

    # ------------------------------------------------------------------ #
    def effective_duration(self) -> float:
        """Clip length in seconds. In path mode it's derived from the waypoints
        so that each plotted point lands exactly ``path_interval`` apart."""
        if self.use_path and len(self.path) >= 2:
            return (len(self.path) - 1) * self.path_interval
        return self.duration

    def n_frames(self) -> int:
        return max(1, int(round(self.effective_duration() * self.fps)))

    def resolved_motion_angle(self):
        """Return the motion angle in degrees, or None for a static render."""
        if self.direction == "angle":
            return self.motion_angle
        return DIRECTIONS.get(self.direction, 0.0)

    # --- serialisation ------------------------------------------------- #
    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "RenderConfig":
        known = {f.name for f in fields(cls)}
        clean = {}
        for k, v in data.items():
            if k not in known:
                continue
            if k == "path":
                # keep as a list of (x, y) tuples
                v = [tuple(pt) for pt in v]
            elif isinstance(v, list):
                # other tuple fields (colours) come back from JSON as lists
                v = tuple(v)
            clean[k] = v
        return cls(**clean)

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=2)

    @classmethod
    def load(cls, path: str) -> "RenderConfig":
        with open(path, "r", encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))
