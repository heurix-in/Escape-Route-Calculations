"""Phase 5: headless video export of an agent-based simulation run.

Draws the 3D plant scene (scene3d.build_scene) in a fixed bird's-eye perspective with Pillow and pipes the
frames to the ffmpeg program (MP4 H.264 or WebM VP9). No browser or graphics card is needed. ffmpeg is a
separate program that must be installed on the server; without it the export says so and the browser's
own recording (3D view, WebM) is still available.
"""
from __future__ import annotations

import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from .scene3d import active_hazards, positions_at

CAT_COLORS = {"worker": "#0EA5E9", "ppe": "#F59E0B", "visitor": "#A855F7", "mobility_impaired": "#DC2626",
              "responder": "#16A34A"}
EDGE_COLORS = {"stair": "#B45309", "ladder": "#7C2D12", "ramp": "#A16207", "road": "#64748B"}
MAX_FRAMES = 3000


def _font(size: int):
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except TypeError:            # Pillow before 10.1
        return ImageFont.load_default()


class VideoUnavailable(RuntimeError):
    pass


def ffmpeg_path() -> Optional[str]:
    return shutil.which("ffmpeg")


def _rgb(h: str) -> tuple:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


class _Camera:
    """Fixed view from the south-east, looking down at `elev_deg`; fits the plant into the picture."""

    def __init__(self, bounds: dict, width: int, height: int, az_deg: float = -35.0, elev_deg: float = 50.0,
                 margin: int = 40, top_px: int = 60):
        self.ca, self.sa = math.cos(math.radians(az_deg)), math.sin(math.radians(az_deg))
        self.ce, self.se = math.cos(math.radians(elev_deg)), math.sin(math.radians(elev_deg))
        lo, hi = bounds["min"], bounds["max"]
        corners = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
        pr = [self._raw(*c) for c in corners]
        minx, maxx = min(p[0] for p in pr), max(p[0] for p in pr)
        miny, maxy = min(p[1] for p in pr), max(p[1] for p in pr)
        sx = (width - 2 * margin) / max(1e-6, maxx - minx)
        sy = (height - 2 * margin - top_px) / max(1e-6, maxy - miny)
        self.s = min(sx, sy)
        self.ox = margin + ((width - 2 * margin) - (maxx - minx) * self.s) / 2 - minx * self.s
        self.oy = margin + top_px + ((height - 2 * margin - top_px) - (maxy - miny) * self.s) / 2 + maxy * self.s

    def _raw(self, e, n, z):
        x = e * self.ca - n * self.sa
        y = e * self.sa + n * self.ca          # depth-ish axis on the ground
        return x, y * self.se + z * self.ce

    def p(self, e, n, z=0.0):
        x, y = self._raw(e, n, z)
        return (self.ox + x * self.s, self.oy - y * self.s)

    def depth(self, e, n):
        return e * self.sa + n * self.ca


def _draw_static(scene: dict, cam: _Camera, width: int, height: int):
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), (248, 250, 252))
    d = ImageDraw.Draw(img)
    # level planes (outline of the plant at each level)
    lo, hi = scene["bounds"]["min"], scene["bounds"]["max"]
    for lvl in scene["levels"]:
        z = lvl["elevation_m"]
        quad = [cam.p(lo[0], lo[1], z), cam.p(hi[0], lo[1], z), cam.p(hi[0], hi[1], z), cam.p(lo[0], hi[1], z)]
        d.polygon(quad, outline=(203, 213, 225))
    # flat areas first, then segments, then solids sorted far to near
    for zn in scene["zones"]:
        if zn["kind"] == "restricted":
            d.polygon([cam.p(e, n, zn["z"]) for e, n in zn["outline"]], fill=(254, 226, 226), outline=(248, 113, 113))
    for ed in scene["edges"]:
        pts = [cam.p(*p) for p in ed["points"]]
        col = (203, 213, 225) if ed["closed"] else _rgb(EDGE_COLORS.get(ed["kind"], "#94A3B8"))
        w = max(1, int(round(ed["width_m"] * cam.s)))
        d.line(pts, fill=col, width=w, joint="curve")
    solids = [z for z in scene["zones"] if z["kind"] in ("obstacle", "building", "wall")]
    solids.sort(key=lambda zn: -max(cam.depth(e, n) for e, n in zn["outline"]))
    for zn in solids:
        base, top = zn["z"], zn["z"] + zn["height_m"]
        ring = zn["outline"] + ([zn["outline"][0]] if zn["closed"] else [])
        side = (148, 163, 184) if zn["kind"] != "building" else (191, 219, 254)
        for (e1, n1), (e2, n2) in zip(ring, ring[1:]):
            d.polygon([cam.p(e1, n1, base), cam.p(e2, n2, base), cam.p(e2, n2, top), cam.p(e1, n1, top)],
                      fill=side, outline=(100, 116, 139))
        if zn["closed"]:
            fill = (203, 213, 225) if zn["kind"] == "obstacle" else (219, 234, 254)
            d.polygon([cam.p(e, n, top) for e, n in zn["outline"]], fill=fill, outline=(100, 116, 139))
    for de in scene["destinations"]:
        x, y = cam.p(*de["position"])
        col = (22, 163, 74) if de["available"] else (148, 163, 184)
        d.rectangle([x - 7, y - 7, x + 7, y + 7], fill=col, outline=(255, 255, 255))
        d.text((x + 10, y - 8), de["name"][:28], fill=(21, 128, 61), font=_font(13))
    for lo_ in scene["locations"]:
        x, y = cam.p(*lo_["position"])
        d.polygon([(x, y - 7), (x - 6, y + 4), (x + 6, y + 4)], fill=(30, 64, 175))
    return img


def _hazard_layer(scene: dict, cam: _Camera, regions: list, width: int, height: int):
    from PIL import Image, ImageDraw

    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for r in regions:
        c = _rgb(r["color"])
        d.polygon([cam.p(e, n, r["z"]) for e, n in r["outline"]], fill=c + (70,), outline=c + (200,))
        d.polygon([cam.p(e, n, r["top"]) for e, n in r["outline"]], fill=c + (40,), outline=c + (160,))
    return layer


def plan_timing(end_s: float, speed: Optional[float], fps: int) -> tuple:
    """(speed, number of frames). Default speed keeps the video near 40 s."""
    if not speed or speed <= 0:
        speed = max(1.0, math.ceil(end_s / 40.0))
    n = int(math.ceil(end_s / speed * fps)) + fps        # hold the last picture for one second
    if n > MAX_FRAMES:
        speed = end_s * fps / (MAX_FRAMES - fps)
        n = MAX_FRAMES
    return speed, n


def render_video(scene: dict, rec: dict, fmt: str = "mp4", speed: Optional[float] = None, fps: int = 20,
                 width: int = 1280, height: int = 720, hazards: bool = True, title: str = "") -> bytes:
    """Render the run's playback to MP4 (H.264) or WebM (VP9). Raises VideoUnavailable without ffmpeg."""
    from PIL import Image, ImageDraw

    font, small = _font(16), _font(13)
    exe = ffmpeg_path()
    if not exe:
        raise VideoUnavailable("Video export needs the ffmpeg program on the server, which is not installed. "
                               "Use 'Record WebM' in the 3D view instead, or install ffmpeg.")
    if fmt not in ("mp4", "webm"):
        raise ValueError("format must be mp4 or webm")
    width, height = int(width) // 2 * 2, int(height) // 2 * 2
    frames = rec.get("frames") or []
    if not frames:
        raise ValueError("This run has no playback frames (Monte Carlo repeats keep frames only for the run "
                         "nearest the median)")
    end = frames[-1]["t"]
    speed, n = plan_timing(end, speed, fps)
    cam = _Camera(scene["bounds"], width, height)
    base = _draw_static(scene, cam, width, height)
    cat = {a["id"]: a.get("category", "") for a in rec.get("agent_index") or []}
    elev = {l["id"]: l["elevation_m"] for l in scene["levels"]}
    hz = scene.get("hazards") if hazards else None
    pop = rec.get("population", 0)
    hyd = (rec.get("hydraulic") or {}).get("clearance_time_s")
    cache_key, cache_img = None, None

    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / f"out.{fmt}"
        codec = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "23",
                 "-movflags", "+faststart"] if fmt == "mp4" else \
            ["-c:v", "libvpx-vp9", "-pix_fmt", "yuv420p", "-b:v", "1500k", "-deadline", "realtime",
             "-cpu-used", "8", "-row-mt", "1"]
        cmd = [exe, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
               "-r", str(fps), "-i", "-", *codec, str(out)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for k in range(n):
                t = min(end, k * speed / fps)
                act = active_hazards(hz, t)
                key = tuple(id(r) for r in act)
                if key != cache_key:
                    cache_key = key
                    cache_img = base.convert("RGBA")
                    if act:
                        cache_img = Image.alpha_composite(cache_img, _hazard_layer(scene, cam, act, width, height))
                    cache_img = cache_img.convert("RGB")
                img = cache_img.copy()
                d = ImageDraw.Draw(img)
                pos = positions_at(rec, t, scene["frame"], elev)
                pos.sort(key=lambda p: -cam.depth(p[1], p[2]))
                waiting = 0
                r = max(3.5, min(7.0, 0.45 * cam.s))
                for pid, e, nn, z, wt in pos:
                    x, y = cam.p(e, nn, z + 0.9)
                    col = _rgb(CAT_COLORS.get(cat.get(pid, ""), "#334155"))
                    d.ellipse([x - r, y - r, x + r, y + r], fill=col,
                              outline=(220, 38, 38) if wt else (255, 255, 255))
                    waiting += 1 if wt else 0
                cur = frames[0]
                for f in frames:
                    if f["t"] <= t:
                        cur = f
                    else:
                        break
                ev = cur.get("evacuated", 0)
                d.rectangle([0, 0, width, 50], fill=(16, 28, 50))
                head = f"{title}  " if title else ""
                d.text((16, 7), f"{head}t = {t:6.1f} s   ({speed:g}x)", fill=(255, 255, 255), font=font)
                d.text((16, 29), f"evacuated {ev} / {pop}   on the move {len(pos)}   waiting {waiting}"
                       + (f"   hydraulic clearance {hyd:.0f} s" if hyd else "")
                       + (f"   hazard zones shown: {len(act)}" if hz else ""), fill=(203, 213, 225), font=small)
                d.text((16, height - 22), "EVAQ agent-based playback. Display heights are illustrative. "
                                          "Not a validated result.", fill=(100, 116, 139), font=small)
                proc.stdin.write(img.tobytes())
            proc.stdin.close()
            err = proc.stderr.read().decode(errors="replace")
            if proc.wait() != 0:
                raise RuntimeError(f"ffmpeg failed: {err[-400:]}")
        except BrokenPipeError:
            err = proc.stderr.read().decode(errors="replace")
            proc.wait()
            raise RuntimeError(f"ffmpeg stopped: {err[-400:]}")
        return out.read_bytes()
