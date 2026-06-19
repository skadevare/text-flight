"""Exporters: animated GIF, RGBA PNG sequence, and alpha-channel video.

GIF gives you the requested file but only 1-bit transparency. For clean
compositing over video, use the PNG sequence (full alpha) or the alpha video
(WebM/VP9 or MOV/ProRes 4444), both of which require ffmpeg on PATH.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from typing import List

from PIL import Image


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def save_gif(frames: List[Image.Image], path: str, fps: int,
             loop: int = 0, dither: bool = True) -> str:
    """Save frames as an animated GIF with binary transparency."""
    duration_ms = int(round(1000.0 / max(1, fps)))
    conv = []
    for fr in frames:
        # Quantise to a palette and derive a 1-bit transparency mask from alpha.
        rgba = fr.convert("RGBA")
        alpha = rgba.getchannel("A")
        d = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
        p = rgba.convert("RGB").quantize(colors=255, dither=d)
        # Reserve palette index 255 for transparency; mark fully-clear pixels.
        mask = alpha.point(lambda a: 255 if a < 128 else 0)
        p.paste(255, mask=mask)
        p.info["transparency"] = 255
        conv.append(p)

    conv[0].save(
        path, save_all=True, append_images=conv[1:],
        duration=duration_ms, loop=loop, disposal=2,
        transparency=255, optimize=False,
    )
    return path


def save_png_sequence(frames: List[Image.Image], folder: str,
                      prefix: str = "frame") -> str:
    """Write each frame as a full-alpha PNG into ``folder``. Returns the folder."""
    os.makedirs(folder, exist_ok=True)
    pad = max(4, len(str(len(frames))))
    for i, fr in enumerate(frames):
        fr.convert("RGBA").save(os.path.join(folder, f"{prefix}_{i:0{pad}d}.png"))
    return folder


def _frames_to_tmpdir(frames: List[Image.Image]) -> str:
    tmp = tempfile.mkdtemp(prefix="textflight_")
    save_png_sequence(frames, tmp, prefix="f")
    return tmp


def save_alpha_video(frames: List[Image.Image], path: str, fps: int,
                     fmt: str = "webm") -> str:
    """Encode frames into an alpha-channel video using ffmpeg.

    fmt: "webm" -> VP9 with alpha (yuva420p)
         "mov"  -> ProRes 4444 with alpha (yuva444p10le), great for NLEs.
    Raises RuntimeError if ffmpeg is missing.
    """
    if not ffmpeg_available():
        raise RuntimeError(
            "ffmpeg not found on PATH. Install it (e.g. `winget install "
            "Gyan.FFmpeg` or `choco install ffmpeg`) to export alpha video, "
            "or use the PNG sequence / GIF export instead."
        )

    tmp = _frames_to_tmpdir(frames)
    pad = max(4, len(str(len(frames))))
    pattern = os.path.join(tmp, f"f_%0{pad}d.png")
    try:
        if fmt == "mov":
            codec = ["-c:v", "prores_ks", "-profile:v", "4444",
                     "-pix_fmt", "yuva444p10le"]
        else:  # webm / vp9 with alpha
            codec = ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p",
                     "-b:v", "0", "-crf", "24",
                     "-auto-alt-ref", "0", "-metadata:s:v:0", "alpha_mode=1"]
        cmd = [
            "ffmpeg", "-y", "-framerate", str(fps), "-i", pattern,
            *codec, path,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed:\n{proc.stderr[-2000:]}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return path
