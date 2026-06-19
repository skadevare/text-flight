"""Tkinter GUI: edit settings, plot a motion path, preview, and export.

The preview is an interactive *stage*: it shows an area larger than the output
frame (the frame is outlined), so you can click waypoints outside the borders
and have the text travel off-screen. In path mode each click adds one waypoint,
spaced ``path_interval`` seconds apart; drag a point to move it, right-click to
delete it.
"""

from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

from PIL import Image, ImageTk

from .config import DIRECTIONS, SCALE_MODES, RenderConfig
from .export import ffmpeg_available, save_alpha_video, save_gif, save_png_sequence
from .render import build_sprite, motion_position, path_position, _scale_at

PREVIEW_MAX = 540          # longest stage edge in display px
STAGE_MARGIN = 0.45        # extra space around the frame (fraction of each dim)
PREVIEW_FRAMES = 48        # max sampled frames for the looping preview
HIT_RADIUS = 12            # px radius for grabbing/deleting a waypoint
CHECKER = (40, 40, 46, 255), (60, 60, 68, 255)


def _hex(rgb):
    return "#%02x%02x%02x" % (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def _checkerboard(size, sq=16):
    img = Image.new("RGBA", size, CHECKER[0])
    px = img.load()
    for y in range(size[1]):
        for x in range(size[0]):
            if ((x // sq) + (y // sq)) % 2:
                px[x, y] = CHECKER[1]
    return img


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("TextFlight — animated text generator")
        self.geometry("1140x760")
        self.minsize(960, 640)

        self.cfg = RenderConfig()
        self.vars = {}
        self._path = []                # waypoints in canvas coords (full res)

        # preview/playback state
        self._stage_imgs = []          # PhotoImage per sampled frame
        self._stage_size = (PREVIEW_MAX, PREVIEW_MAX)
        self._frame_idx = 0
        self._play_job = None
        self._rebuild_job = None
        self._drag_idx = None
        # stage <-> display mapping (set each rebuild)
        self._ds = 1.0
        self._mx = 0.0
        self._my = 0.0

        self._build_ui()
        self._load_cfg_into_vars()
        self.after(200, self._schedule_rebuild)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = ttk.Frame(self, padding=6)
        root.pack(fill="both", expand=True)

        # Left: scrollable controls.
        left = ttk.Frame(root)
        left.pack(side="left", fill="y")
        cv = tk.Canvas(left, width=380, highlightthickness=0)
        sb = ttk.Scrollbar(left, orient="vertical", command=cv.yview)
        self.ctrl = ttk.Frame(cv)
        self.ctrl.bind("<Configure>",
                       lambda e: cv.configure(scrollregion=cv.bbox("all")))
        cv.create_window((0, 0), window=self.ctrl, anchor="nw")
        cv.configure(yscrollcommand=sb.set)
        cv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        cv.bind_all("<MouseWheel>",
                    lambda e: cv.yview_scroll(int(-e.delta / 120), "units"))

        # Right: stage + actions.
        right = ttk.Frame(root, padding=(8, 0, 0, 0))
        right.pack(side="left", fill="both", expand=True)

        self.stage = tk.Canvas(right, background="#202024", highlightthickness=0,
                               width=PREVIEW_MAX, height=PREVIEW_MAX)
        self.stage.pack(pady=(0, 4))
        self.stage.bind("<Button-1>", self._on_press)
        self.stage.bind("<B1-Motion>", self._on_drag)
        self.stage.bind("<ButtonRelease-1>", self._on_release)
        self.stage.bind("<Button-3>", self._on_right_click)

        self.status = ttk.Label(right, text="Ready", anchor="w")
        self.status.pack(fill="x", pady=(2, 4))

        actions = ttk.Frame(right)
        actions.pack(fill="x")
        ttk.Button(actions, text="Export GIF", command=self.export_gif).pack(side="left", padx=2)
        ttk.Button(actions, text="Export PNG seq", command=self.export_png).pack(side="left", padx=2)
        ttk.Button(actions, text="Export WebM (alpha)",
                   command=lambda: self.export_video("webm")).pack(side="left", padx=2)
        ttk.Button(actions, text="Export MOV (alpha)",
                   command=lambda: self.export_video("mov")).pack(side="left", padx=2)
        presets = ttk.Frame(right)
        presets.pack(fill="x", pady=(4, 0))
        ttk.Button(presets, text="Save preset", command=self.save_preset).pack(side="left", padx=2)
        ttk.Button(presets, text="Load preset", command=self.load_preset).pack(side="left", padx=2)

        self._build_controls()

    def _section(self, title):
        ttk.Label(self.ctrl, text=title, font=("Segoe UI", 10, "bold")).pack(
            anchor="w", pady=(10, 2))

    def _row(self):
        f = ttk.Frame(self.ctrl)
        f.pack(fill="x", pady=1)
        return f

    def _entry(self, label, key, width=10):
        f = self._row()
        ttk.Label(f, text=label, width=14).pack(side="left")
        v = tk.StringVar()
        self.vars[key] = v
        ttk.Entry(f, textvariable=v, width=width).pack(side="left")
        v.trace_add("write", lambda *_: self._schedule_rebuild())

    def _scale(self, label, key, frm, to):
        f = self._row()
        ttk.Label(f, text=label, width=14).pack(side="left")
        v = tk.DoubleVar()
        self.vars[key] = v
        ttk.Scale(f, from_=frm, to=to, variable=v,
                  command=lambda *_: self._schedule_rebuild()).pack(
            side="left", fill="x", expand=True)
        lbl = ttk.Label(f, width=6)
        lbl.pack(side="left")
        v.trace_add("write", lambda *_: lbl.configure(text=f"{v.get():.2f}"))

    def _combo(self, label, key, values):
        f = self._row()
        ttk.Label(f, text=label, width=14).pack(side="left")
        v = tk.StringVar()
        self.vars[key] = v
        c = ttk.Combobox(f, textvariable=v, values=list(values), state="readonly", width=12)
        c.pack(side="left")
        c.bind("<<ComboboxSelected>>", lambda *_: self._schedule_rebuild())

    def _check(self, label, key, command=None):
        f = self._row()
        v = tk.BooleanVar()
        self.vars[key] = v

        def cb():
            if command:
                command()
            self._schedule_rebuild()
        ttk.Checkbutton(f, text=label, variable=v, command=cb).pack(side="left")

    def _color(self, label, key):
        f = self._row()
        ttk.Label(f, text=label, width=14).pack(side="left")
        sw = tk.Label(f, width=4, relief="raised")
        sw.pack(side="left")
        self.vars[key] = {"swatch": sw, "value": (255, 255, 255)}

        def pick():
            cur = self.vars[key]["value"]
            rgb, _ = colorchooser.askcolor(color=_hex(cur), parent=self)
            if rgb:
                rgb = tuple(int(c) for c in rgb)
                self.vars[key]["value"] = rgb
                sw.configure(background=_hex(rgb))
                self._schedule_rebuild()
        ttk.Button(f, text="pick", width=6, command=pick).pack(side="left", padx=4)

    def _build_controls(self):
        self._section("Text & font")
        self._entry("Text", "text", width=24)
        self._entry("Font file (.ttf)", "font_path", width=22)
        ttk.Button(self.ctrl, text="Browse font…", command=self._browse_font).pack(anchor="w")
        self._entry("Font size", "font_size")

        self._section("Canvas & timing")
        self._entry("Width", "width")
        self._entry("Height", "height")
        self._entry("FPS", "fps")
        self._entry("Duration (s)", "duration")

        self._section("Motion — plotted path")
        self._check("Use plotted path (click stage to add points)", "use_path")
        self._check("Smooth (curved) path", "path_smooth")
        self._entry("Sec / point", "path_interval")
        pf = self._row()
        ttk.Button(pf, text="Undo point", command=self._undo_point).pack(side="left", padx=2)
        ttk.Button(pf, text="Clear path", command=self._clear_path).pack(side="left", padx=2)

        self._section("Motion — direction (when no path)")
        self._combo("Direction", "direction", list(DIRECTIONS.keys()) + ["angle"])
        self._scale("Angle (deg)", "motion_angle", 0, 360)
        self._scale("Travel", "travel", 0.0, 2.0)

        self._section("Scale animation")
        self._combo("Mode", "scale_mode", SCALE_MODES)
        self._scale("Scale start", "scale_start", 0.1, 3.0)
        self._scale("Scale end", "scale_end", 0.1, 3.0)

        self._section("Shading (face)")
        self._color("Top colour", "color_top")
        self._color("Bottom colour", "color_bottom")

        self._section("3D extrusion")
        self._scale("Depth (px)", "depth", 0, 80)
        self._scale("Extrude angle", "extrude_angle", 0, 360)
        self._color("Depth colour", "depth_color")

        self._section("Lighting")
        self._scale("Light angle", "light_angle", 0, 360)
        self._scale("Intensity", "light_intensity", 0.0, 2.0)
        self._scale("Ambient", "ambient", 0.0, 1.0)
        self._scale("Specular", "specular", 0.0, 1.0)

        self._section("Quality")
        self._scale("Supersample", "supersample", 1, 4)

    # ----------------------------------------------------------- cfg <-> vars
    def _load_cfg_into_vars(self):
        c = self.cfg
        self._path = [tuple(p) for p in c.path]
        for key, var in self.vars.items():
            val = getattr(c, key)
            if isinstance(var, dict):
                var["value"] = tuple(val[:3])
                var["swatch"].configure(background=_hex(val))
            elif isinstance(var, tk.BooleanVar):
                var.set(bool(val))
            elif isinstance(var, tk.DoubleVar):
                var.set(float(val))
            else:
                var.set(str(val))

    def _cfg_from_vars(self) -> RenderConfig:
        c = RenderConfig()
        try:
            c.text = self.vars["text"].get()
            c.font_path = self.vars["font_path"].get()
            c.font_size = int(float(self.vars["font_size"].get()))
            c.width = int(float(self.vars["width"].get()))
            c.height = int(float(self.vars["height"].get()))
            c.fps = int(float(self.vars["fps"].get()))
            c.duration = float(self.vars["duration"].get())
            c.use_path = bool(self.vars["use_path"].get())
            c.path_smooth = bool(self.vars["path_smooth"].get())
            c.path_interval = max(0.05, float(self.vars["path_interval"].get()))
            c.path = list(self._path)
            c.direction = self.vars["direction"].get()
            c.motion_angle = float(self.vars["motion_angle"].get())
            c.travel = float(self.vars["travel"].get())
            c.scale_mode = self.vars["scale_mode"].get()
            c.scale_start = float(self.vars["scale_start"].get())
            c.scale_end = float(self.vars["scale_end"].get())
            c.color_top = self.vars["color_top"]["value"]
            c.color_bottom = self.vars["color_bottom"]["value"]
            c.depth = int(float(self.vars["depth"].get()))
            c.extrude_angle = float(self.vars["extrude_angle"].get())
            c.depth_color = self.vars["depth_color"]["value"]
            c.light_angle = float(self.vars["light_angle"].get())
            c.light_intensity = float(self.vars["light_intensity"].get())
            c.ambient = float(self.vars["ambient"].get())
            c.specular = float(self.vars["specular"].get())
            c.supersample = int(float(self.vars["supersample"].get()))
        except (ValueError, KeyError):
            pass  # mid-edit; keep defaults for the offending field
        return c

    # ----------------------------------------------------- coordinate mapping
    def _canvas_to_disp(self, x, y):
        return (x + self._mx) * self._ds, (y + self._my) * self._ds

    def _disp_to_canvas(self, px, py):
        return px / self._ds - self._mx, py / self._ds - self._my

    # ----------------------------------------------------------- preview loop
    def _schedule_rebuild(self):
        if self._rebuild_job:
            self.after_cancel(self._rebuild_job)
        self._rebuild_job = self.after(220, self._rebuild_preview)

    def _rebuild_preview(self):
        self._rebuild_job = None
        try:
            c = self._cfg_from_vars()
            self.cfg = c

            # Stage geometry in canvas units, then a display scale to fit PREVIEW_MAX.
            self._mx = STAGE_MARGIN * c.width
            self._my = STAGE_MARGIN * c.height
            stage_w = c.width + 2 * self._mx
            stage_h = c.height + 2 * self._my
            self._ds = PREVIEW_MAX / max(stage_w, stage_h)
            spx = (max(1, int(stage_w * self._ds)), max(1, int(stage_h * self._ds)))
            self._stage_size = spx

            # Preview-resolution sprite (built once), scaled down by display scale.
            pcfg = RenderConfig.from_dict(c.to_dict())
            pcfg.font_size = max(6, int(c.font_size * self._ds))
            pcfg.depth = max(0, int(c.depth * self._ds))
            pcfg.supersample = min(2, c.supersample)

            n = c.n_frames()
            max_scale = max((_scale_at(c, t / max(1, n - 1)) for t in range(n)), default=1.0)
            max_scale = max(max_scale, 1e-3)
            base_px = max(8, int(pcfg.font_size * max_scale))
            psprite = build_sprite(pcfg, base_px)
            psw, psh = psprite.size
            sw_full, sh_full = psw / self._ds, psh / self._ds  # for directional span

            checker = _checkerboard(spx)
            samples = min(PREVIEW_FRAMES, n)
            imgs = []
            for i in range(samples):
                p = i / max(1, samples - 1)
                scale = _scale_at(c, p)
                cx, cy = motion_position(c, p, (sw_full, sh_full))
                dx, dy = self._canvas_to_disp(cx, cy)
                rel = scale / max_scale
                tw, th = max(1, int(psw * rel)), max(1, int(psh * rel))
                spr = psprite if rel == 1.0 else psprite.resize((tw, th), Image.LANCZOS)
                stage_img = checker.copy()
                stage_img.alpha_composite(spr, (int(dx - tw / 2), int(dy - th / 2)))
                imgs.append(ImageTk.PhotoImage(stage_img.convert("RGB")))
            self._stage_imgs = imgs
            self._frame_idx = min(self._frame_idx, len(imgs) - 1)

            self.stage.config(width=spx[0], height=spx[1])
            self._redraw_overlay()

            mode = "path" if (c.use_path and self._path) else f"direction:{c.direction}"
            self.status.configure(
                text=f"{c.width}×{c.height} · {n} frames @ {c.fps}fps · "
                     f"{c.effective_duration():.2f}s · {mode} · "
                     f"{len(self._path)} points")

            if self._play_job is None:
                self._play()
        except Exception as e:  # noqa: BLE001 - surface render errors in the UI
            self.status.configure(text=f"Preview error: {e}")

    def _redraw_overlay(self):
        """Draw the current frame image + frame border + path markers."""
        s = self.stage
        s.delete("all")
        if self._stage_imgs:
            idx = min(self._frame_idx, len(self._stage_imgs) - 1)
            self._img_item = s.create_image(0, 0, anchor="nw",
                                            image=self._stage_imgs[idx], tags="bg")

        # Output frame border.
        x0, y0 = self._canvas_to_disp(0, 0)
        x1, y1 = self._canvas_to_disp(self.cfg.width, self.cfg.height)
        s.create_rectangle(x0, y0, x1, y1, outline="#7fd3ff", dash=(4, 3), width=1)

        if not (self.cfg.use_path and self._path):
            return

        # Path line (sample the real interpolation so smoothing shows).
        if len(self._path) >= 2:
            pts = []
            steps = 16 * (len(self._path) - 1)
            for k in range(steps + 1):
                p = k / steps
                cx, cy = path_position(self.cfg, p)
                pts.extend(self._canvas_to_disp(cx, cy))
            s.create_line(*pts, fill="#ffd35a", width=2, smooth=False)

        # Waypoint dots with index labels.
        for i, (cx, cy) in enumerate(self._path):
            dx, dy = self._canvas_to_disp(cx, cy)
            r = 6
            s.create_oval(dx - r, dy - r, dx + r, dy + r,
                          fill="#ff7a00", outline="white", width=1)
            s.create_text(dx, dy - 12, text=str(i + 1), fill="white",
                          font=("Segoe UI", 8, "bold"))

    def _play(self):
        if self._stage_imgs:
            self._frame_idx = (self._frame_idx + 1) % len(self._stage_imgs)
            if hasattr(self, "_img_item"):
                self.stage.itemconfig(self._img_item,
                                      image=self._stage_imgs[self._frame_idx])
        delay = int(1000 / max(1, self.cfg.fps))
        self._play_job = self.after(delay, self._play)

    # --------------------------------------------------------- path editing
    def _nearest_point(self, px, py):
        best, bd = None, HIT_RADIUS ** 2
        for i, (cx, cy) in enumerate(self._path):
            dx, dy = self._canvas_to_disp(cx, cy)
            d = (dx - px) ** 2 + (dy - py) ** 2
            if d <= bd:
                best, bd = i, d
        return best

    def _on_press(self, ev):
        if not self.vars["use_path"].get():
            self.status.configure(text="Enable 'Use plotted path' to plot a path.")
            return
        idx = self._nearest_point(ev.x, ev.y)
        if idx is None:
            self._path.append(self._disp_to_canvas(ev.x, ev.y))
            self._drag_idx = len(self._path) - 1
        else:
            self._drag_idx = idx
        self._redraw_overlay()
        self._schedule_rebuild()

    def _on_drag(self, ev):
        if self._drag_idx is None:
            return
        self._path[self._drag_idx] = self._disp_to_canvas(ev.x, ev.y)
        self._redraw_overlay()
        self._schedule_rebuild()

    def _on_release(self, _ev):
        self._drag_idx = None

    def _on_right_click(self, ev):
        if not self.vars["use_path"].get():
            return
        idx = self._nearest_point(ev.x, ev.y)
        if idx is not None:
            self._path.pop(idx)
            self._redraw_overlay()
            self._schedule_rebuild()

    def _undo_point(self):
        if self._path:
            self._path.pop()
            self._redraw_overlay()
            self._schedule_rebuild()

    def _clear_path(self):
        self._path = []
        self._redraw_overlay()
        self._schedule_rebuild()

    # --------------------------------------------------------------- actions
    def _browse_font(self):
        path = filedialog.askopenfilename(
            title="Choose font", filetypes=[("Fonts", "*.ttf *.otf"), ("All", "*.*")],
            initialdir=r"C:\Windows\Fonts" if os.name == "nt" else "/")
        if path:
            self.vars["font_path"].set(path)

    def _render_async(self, fn, done_msg):
        self.status.configure(text="Rendering…")

        def report(done, total):
            if done % 5 == 0 or done == total:
                self.after(0, lambda: self.status.configure(
                    text=f"Rendering {done}/{total}…"))

        def work():
            try:
                cfg = self._cfg_from_vars()
                from .render import render_frames
                frames = render_frames(cfg, progress=report)
                fn(frames, cfg)
                self.after(0, lambda: self.status.configure(text=done_msg))
            except Exception as e:  # noqa: BLE001
                self.after(0, lambda: messagebox.showerror("Export failed", str(e)))
                self.after(0, lambda: self.status.configure(text="Export failed"))
        threading.Thread(target=work, daemon=True).start()

    def export_gif(self):
        path = filedialog.asksaveasfilename(defaultextension=".gif",
                                            filetypes=[("GIF", "*.gif")])
        if path:
            self._render_async(lambda fr, c: save_gif(fr, path, c.fps),
                               f"Saved {os.path.basename(path)}")

    def export_png(self):
        folder = filedialog.askdirectory(title="Choose output folder for PNG frames")
        if folder:
            self._render_async(lambda fr, c: save_png_sequence(fr, folder),
                               f"Saved PNG sequence to {folder}")

    def export_video(self, fmt):
        if not ffmpeg_available():
            messagebox.showwarning(
                "ffmpeg required",
                "Alpha video export needs ffmpeg on PATH.\n\n"
                "Install with:  winget install Gyan.FFmpeg\n"
                "Then restart this app.\n\n"
                "You can use 'Export PNG seq' (full alpha) in the meantime.")
            return
        ext = ".webm" if fmt == "webm" else ".mov"
        path = filedialog.asksaveasfilename(defaultextension=ext,
                                            filetypes=[(fmt.upper(), f"*{ext}")])
        if path:
            self._render_async(lambda fr, c: save_alpha_video(fr, path, c.fps, fmt),
                               f"Saved {os.path.basename(path)}")

    def save_preset(self):
        path = filedialog.asksaveasfilename(defaultextension=".json",
                                            filetypes=[("JSON", "*.json")])
        if path:
            self._cfg_from_vars().save(path)
            self.status.configure(text=f"Saved preset {os.path.basename(path)}")

    def load_preset(self):
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if path:
            self.cfg = RenderConfig.load(path)
            self._load_cfg_into_vars()
            self._schedule_rebuild()
            self.status.configure(text=f"Loaded preset {os.path.basename(path)}")


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
