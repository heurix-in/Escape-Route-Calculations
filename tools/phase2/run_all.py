"""Run the measurement harness on every test plan; write one JSON per plan/mode/placement and a summary."""
import json
import sys
from pathlib import Path

import measure

HERE = Path(__file__).parent


def plans(plan_dir: Path):
    return [
        ("legacy-vector", plan_dir / "legacy" / "test-plan-vector.pdf", HERE / "truth_legacy.json"),
        ("legacy-scanned", plan_dir / "legacy" / "test-plan-scanned.pdf", HERE / "truth_legacy.json"),
        ("legacy-unmarked", plan_dir / "legacy" / "test-plan-unmarked.pdf", HERE / "truth_legacy_unmarked.json"),
        ("b-vector", plan_dir / "plant-b-vector.pdf", plan_dir / "plant-b-truth.json"),
        ("b-scanned", plan_dir / "plant-b-scanned.pdf", plan_dir / "plant-b-truth.json"),
        ("b-unmarked", plan_dir / "plant-b-unmarked.pdf", plan_dir / "plant-b-truth.json"),
    ]


def main():
    plan_dir, out_dir, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else "auto"
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for name, pdf, truth in plans(plan_dir):
        for placement in ("truth", "suggested"):
            r = measure.measure(str(pdf), str(truth), mode, placement)
            (out_dir / f"{name}-{placement}.json").write_text(json.dumps(r, indent=1))
            rows.append(dict(plan=name, placement=placement, **{k: r[k] for k in (
                "segments", "route_coverage_pct", "spurious_length_pct", "starts_routed", "within_5pct",
                "mean_abs_error_pct", "manual_steps", "provisional_results", "drawing_check")}))
            print(json.dumps(rows[-1]))
    (out_dir / "summary.json").write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
