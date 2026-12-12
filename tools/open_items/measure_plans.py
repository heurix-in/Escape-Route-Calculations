"""Open items: measure the Phase 2 test plans plus their scanned versions without routes drawn.

Usage (from the backend folder, OMP_THREAD_LIMIT=1 keeps OCR fast when runs overlap):
    PYTHONPATH=. python ../tools/open_items/measure_plans.py <plan folder> <out folder>

<plan folder> holds the Phase 2 test plans (plant-b-*.pdf, plant-b-truth.json, legacy/test-plan-*.pdf)
and the two scanned unmarked sheets (plant-b-scanned-unmarked.pdf,
legacy/test-plan-scanned-unmarked.pdf). Start and muster points are placed at the truth
positions ("truth") or taken from the reader's suggestions ("suggested").
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "phase2"))
import measure  # noqa: E402

src, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
T2 = HERE.parent / "phase2"
plans = [
    ("b-scanned-unmarked", src / "plant-b-scanned-unmarked.pdf", src / "plant-b-truth.json"),
    ("legacy-scanned-unmarked", src / "legacy/test-plan-scanned-unmarked.pdf", T2 / "truth_legacy_unmarked.json"),
    ("b-unmarked", src / "plant-b-unmarked.pdf", src / "plant-b-truth.json"),
    ("b-scanned", src / "plant-b-scanned.pdf", src / "plant-b-truth.json"),
    ("b-vector", src / "plant-b-vector.pdf", src / "plant-b-truth.json"),
    ("legacy-unmarked", src / "legacy/test-plan-unmarked.pdf", T2 / "truth_legacy_unmarked.json"),
    ("legacy-scanned", src / "legacy/test-plan-scanned.pdf", T2 / "truth_legacy.json"),
    ("legacy-vector", src / "legacy/test-plan-vector.pdf", T2 / "truth_legacy.json"),
]
rows = []
for name, pdf, truth in plans:
    if not pdf.exists():
        print("missing", pdf)
        continue
    for placement in ("truth", "suggested"):
        r = measure.measure(str(pdf), str(truth), "auto", placement)
        (out / f"{name}-{placement}.json").write_text(json.dumps(r, indent=1))
        row = dict(plan=name, placement=placement, **{k: r.get(k) for k in (
            "segments", "route_coverage_pct", "spurious_length_pct", "starts_routed", "within_5pct",
            "mean_abs_error_pct", "manual_steps")})
        rows.append(row)
        print(json.dumps(row), flush=True)
(out / "summary.json").write_text(json.dumps(rows, indent=1))
