"""Drawing scale calibration.

Page units are PDF points (1/72 inch = 0.352777… mm on paper).
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Optional

from .models import Calibration

MM_PER_POINT = 25.4 / 72.0

# ISO 216 A-series sizes, portrait (mm)
PAPER_SIZES_MM = {
    "A0": (841, 1189),
    "A1": (594, 841),
    "A2": (420, 594),
    "A3": (297, 420),
    "A4": (210, 297),
    "ANSI D": (559, 864),
    "ANSI E": (864, 1118),
}


class CalibrationError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def two_point(p1: list[float], p2: list[float], known_distance_m: float) -> Calibration:
    """Calibrate from two picked points and a known real distance.

    Example: measured 50 units, actual 10 m → 0.2 m per unit.
    """
    if known_distance_m is None or known_distance_m <= 0:
        raise CalibrationError("Known distance must be a positive number of metres")
    measured = math.dist(p1, p2)
    if measured < 1e-6:
        raise CalibrationError("Calibration points are coincident")
    mpu = known_distance_m / measured
    confidence = "high" if measured >= 100 else ("medium" if measured >= 30 else "low")
    return Calibration(
        status="confirmed",
        metres_per_unit=mpu,
        method="two_point",
        scale_ratio=mpu * 1000.0 / MM_PER_POINT,
        confidence=confidence,
        p1=list(p1),
        p2=list(p2),
        known_distance_m=known_distance_m,
        measured_units=measured,
        note=(
            f"Two-point calibration: {measured:.2f} page units = {known_distance_m:g} m"
            + (" (short reference – pick points further apart for higher accuracy)" if confidence == "low" else "")
        ),
        confirmed_at=_now(),
    )


def from_scale_ratio(
    ratio: float,
    page_size_pt: Optional[tuple[float, float]] = None,
    nominal_paper: Optional[str] = None,
) -> Calibration:
    """Calibrate from a drawing scale 1:N.

    If the scale is stated for a nominal paper size (e.g. "1:200 @ A1") and the
    PDF page is a different size, the ratio is corrected for the print
    reduction/enlargement.
    """
    if ratio is None or ratio <= 0:
        raise CalibrationError("Scale ratio must be positive")
    effective = ratio
    note = f"Scale 1:{ratio:g} applied to PDF page size"
    if nominal_paper and page_size_pt:
        factor = paper_scale_factor(page_size_pt, nominal_paper)
        if factor is not None and abs(factor - 1.0) > 0.02:
            effective = ratio / factor
            note = (
                f"Scale 1:{ratio:g} @ {nominal_paper}; PDF page is {factor:.3f}× the nominal sheet, "
                f"effective 1:{effective:.1f}"
            )
    mpu = MM_PER_POINT * effective / 1000.0
    return Calibration(
        status="confirmed",
        metres_per_unit=mpu,
        method="scale_ratio",
        scale_ratio=effective,
        confidence="medium",
        note=note + ". Verify against a known dimension.",
        confirmed_at=_now(),
    )


def paper_scale_factor(page_size_pt: tuple[float, float], nominal: str) -> Optional[float]:
    dims = PAPER_SIZES_MM.get(nominal.upper())
    if not dims:
        return None
    w_mm = page_size_pt[0] * MM_PER_POINT
    h_mm = page_size_pt[1] * MM_PER_POINT
    long_page, long_nom = max(w_mm, h_mm), max(dims)
    return long_page / long_nom


def detect_paper_size(page_size_pt: tuple[float, float], tol: float = 0.03) -> str:
    w_mm = page_size_pt[0] * MM_PER_POINT
    h_mm = page_size_pt[1] * MM_PER_POINT
    s, l = sorted((w_mm, h_mm))
    for name, (a, b) in PAPER_SIZES_MM.items():
        if abs(s - a) / a < tol and abs(l - b) / b < tol:
            return name
    return f"{w_mm:.0f}×{h_mm:.0f} mm"


SCALE_RE = re.compile(
    r"(?:SCALE\s*[:=]?\s*)?\b1\s*[:/]\s*(\d{2,5}(?:[.,]\d+)?)\b(?:\s*(?:@|AT)\s*(A[0-4]|ANSI\s*[DE]))?",
    re.IGNORECASE,
)


def find_scale_statements(text_items: list[dict]) -> list[dict]:
    """Search extracted text for statements like 'SCALE 1:200 @ A1'."""
    out = []
    seen = set()
    for t in text_items:
        s = t.get("text", "")
        for m in SCALE_RE.finditer(s):
            ratio = float(m.group(1).replace(",", "."))
            if ratio < 5 or ratio > 20000:
                continue
            paper = (m.group(2) or "").upper().replace("  ", " ") or None
            has_keyword = "SCALE" in s.upper()
            key = (ratio, paper)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "ratio": ratio,
                    "paper": paper,
                    "text": s.strip(),
                    "bbox": t.get("bbox"),
                    "confidence": "medium" if has_keyword else "low",
                }
            )
    out.sort(key=lambda c: c["confidence"] != "medium")
    return out


DIM_RE = re.compile(r"^\s*(\d{1,6}(?:[.,]\d{1,3})?)\s*(mm|m)?\s*$", re.IGNORECASE)


def find_dimension_scales(text_items: list[dict], segments: list[tuple[float, float, float, float]]) -> list[dict]:
    """Estimate scale from dimension annotations.

    For each numeric text label, the nearest straight line segment roughly
    parallel to and centred under the text is taken as its dimension line. Each
    pair yields a candidate metres-per-unit. Candidates that agree with each
    other (within 2 %) form a cluster; the largest cluster is reported.
    """
    candidates = []
    if not segments:
        return []
    import numpy as np

    seg = np.array(segments, dtype=float)
    mid = np.column_stack(((seg[:, 0] + seg[:, 2]) / 2, (seg[:, 1] + seg[:, 3]) / 2))
    length = np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1])
    keep = length > 20
    seg, mid, length = seg[keep], mid[keep], length[keep]
    if len(seg) == 0:
        return []
    for t in text_items:
        m = DIM_RE.match(t.get("text", ""))
        if not m or not t.get("bbox"):
            continue
        value = float(m.group(1).replace(",", "."))
        unit = (m.group(2) or "").lower()
        if value <= 0:
            continue
        if unit == "m":
            metres = value
        elif unit == "mm" or (not unit and value >= 100 and float(value).is_integer()):
            metres = value / 1000.0
        else:
            continue
        x0, y0, x1, y1 = t["bbox"]
        c = np.array([(x0 + x1) / 2, (y0 + y1) / 2])
        th = max(y1 - y0, 4)
        d = np.hypot(mid[:, 0] - c[0], mid[:, 1] - c[1])
        idx = np.argsort(d)[:3]
        for i in idx:
            if d[i] > 4 * th or length[i] < 2 * (x1 - x0) * 0.5:
                continue
            candidates.append({"text": t["text"], "metres": metres, "units": float(length[i]), "mpu": metres / float(length[i])})
            break
    if len(candidates) < 2:
        return []
    best: list[dict] = []
    for c in candidates:
        cluster = [o for o in candidates if abs(o["mpu"] - c["mpu"]) / c["mpu"] < 0.02]
        if len(cluster) > len(best):
            best = cluster
    if len(best) < 2:
        return []
    mpu = sum(o["mpu"] for o in best) / len(best)
    return [
        {
            "mpu": mpu,
            "ratio": mpu * 1000.0 / MM_PER_POINT,
            "support": len(best),
            "examples": [f"{o['text']} ↔ {o['units']:.1f} units" for o in best[:5]],
            "confidence": "medium" if len(best) >= 3 else "low",
        }
    ]


def suggestions(text_items, segments, page_size_pt) -> tuple[list[dict], Calibration]:
    """Return calibration candidates and a 'suggested' (unconfirmed) calibration."""
    cands: list[dict] = []
    for s in find_scale_statements(text_items):
        cal = from_scale_ratio(s["ratio"], page_size_pt, s["paper"])
        cands.append(
            {
                "method": "pdf_annotation",
                "label": f"Scale statement '{s['text'][:60]}'",
                "ratio": cal.scale_ratio,
                "metres_per_unit": cal.metres_per_unit,
                "confidence": s["confidence"],
                "note": cal.note,
            }
        )
    for d in find_dimension_scales(text_items, segments):
        cands.append(
            {
                "method": "dimension",
                "label": f"{d['support']} dimension annotations agree",
                "ratio": d["ratio"],
                "metres_per_unit": d["mpu"],
                "confidence": d["confidence"],
                "note": "; ".join(d["examples"]),
            }
        )
    if cands:
        c = cands[0]
        cal = Calibration(
            status="suggested",
            metres_per_unit=c["metres_per_unit"],
            method=c["method"],
            scale_ratio=c["ratio"],
            confidence=c["confidence"],
            note="Auto-detected – requires engineer confirmation before calculations. " + c["note"],
        )
    else:
        cal = Calibration(status="uncalibrated", note="No scale information found – calibrate manually.")
    return cands, cal


def require_confirmed(cal: Calibration) -> float:
    if cal.status != "confirmed" or not cal.metres_per_unit:
        raise CalibrationError(
            "Drawing scale is not confirmed. Calibrate the drawing (two-point, scale ratio, or confirm a "
            "detected scale) before calculating distances or travel times."
        )
    return cal.metres_per_unit
