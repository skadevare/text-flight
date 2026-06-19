# TextFlight

Generate animated text as **GIF**, **RGBA PNG sequence**, or **alpha-channel video**
(WebM/VP9 or MOV/ProRes 4444) — for use as moving text overlays in video.

Features: custom font & size, motion direction, scale animation (up/down-scale
while moving), gradient shading, 3D extrusion, and directional lighting/bevel.

## Install

```sh
python -m pip install -r requirements.txt
```

For alpha-channel video export, also install **ffmpeg** and make sure it's on PATH:

```sh
winget install Gyan.FFmpeg     # Windows
# or: choco install ffmpeg / brew install ffmpeg / apt install ffmpeg
```

GIF and PNG-sequence export work without ffmpeg.

## Run the GUI

```sh
python -m textflight
```

Edit the controls on the left; a looping preview updates on the right (over a
transparency checkerboard). Then export:

- **Export GIF** — animated `.gif`. Note: GIF transparency is 1-bit, so edges
  against video look hard/jagged.
- **Export PNG seq** — a folder of full-alpha PNG frames. Composites cleanly
  over video in any editor.
- **Export WebM / MOV (alpha)** — a single video file with a real alpha channel
  (needs ffmpeg). MOV/ProRes 4444 imports directly into most NLEs.

Use **Save/Load preset** to store settings as JSON.

### Plotting a custom motion path

Instead of a fixed direction you can hand-draw the path the text follows:

1. Tick **Use plotted path** under *Motion — plotted path*.
2. The preview is a **stage** — it shows more area than the output frame, with
   the frame drawn as a dashed rectangle. Click on the stage to drop waypoints.
   Each click adds one point; consecutive points are **`Sec / point`** apart
   (default 0.5 s), so the clip length follows your number of clicks.
3. Click **outside** the dashed frame to make the text fly off-screen / vanish
   beyond the borders.
4. **Drag** a point to move it, **right-click** a point to delete it, or use
   **Undo point** / **Clear path**.
5. Tick **Smooth (curved) path** for Catmull-Rom curves through the points
   instead of straight segments.

Scale animation still applies along the path, so text can grow/shrink as it
travels. From Python, set `use_path=True` and pass `path=[(x, y), ...]` in
canvas pixels (values may be negative or exceed width/height):

```python
cfg = RenderConfig(text="FLY", use_path=True, path_interval=0.5,
                   path=[(-300, 135), (240, 135), (780, 135)])  # off-left → center → off-right
```

## Use from Python

```python
from textflight.config import RenderConfig
from textflight.render import render_frames
from textflight.export import save_gif, save_png_sequence, save_alpha_video

cfg = RenderConfig(text="HELLO", direction="right",
                   scale_mode="linear", scale_start=0.7, scale_end=1.2,
                   depth=20, light_angle=135)
frames = render_frames(cfg)
save_gif(frames, "out.gif", cfg.fps)
save_png_sequence(frames, "out_frames")
save_alpha_video(frames, "out.webm", cfg.fps, fmt="webm")  # needs ffmpeg
```

## Settings reference

| Group | Key | Meaning |
|-------|-----|---------|
| Text | `text`, `font_path`, `font_size` | content, `.ttf/.otf` path (blank = system default), glyph height px |
| Canvas | `width`, `height`, `fps`, `duration` | output size, frame rate, seconds |
| Motion | `direction`, `motion_angle`, `travel` | preset dir or `"angle"` + angle; `travel` = how far it crosses (1 = one full pass) |
| Path | `use_path`, `path`, `path_interval`, `path_smooth` | when on, text follows `path` waypoints (canvas px, may be off-screen), `path_interval` s apart; `path_smooth` = curved |
| Scale | `scale_mode`, `scale_start`, `scale_end` | `none`/`linear`/`pulse`; size multipliers over the clip |
| Shading | `color_top`, `color_bottom` | vertical face gradient |
| 3D | `depth`, `extrude_angle`, `depth_color` | extrusion thickness px, direction, back colour |
| Lighting | `light_angle`, `light_intensity`, `ambient`, `specular` | bevel light direction & strengths |
| Quality | `supersample` | internal anti-aliasing factor 1–4 |

Angles are in degrees, screen-space y-up: 0 = right, 90 = up, 180 = left, 270 = down.
