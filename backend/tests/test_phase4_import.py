"""Phase 4 – consequence result importers. Every template describes the same synthetic jet fire
(squares around E 1045 / N 2000, 75 s after release); mapped with E 1000 / N 2000 at page (0, 0) and
1 m per unit it lands on the hand-worked corridor, so every format must give the same result:
normal route kept, RSET 80 s, arrival margin 3.3 s (strict: ASET 75 s, margin −5 s)."""
import json
from pathlib import Path

import pytest

from evaq.engine.scenario import assess
from evaq.hazard_import import ImportError_, ImportOptions, LayerRule, import_file
from evaq.models import CoordinateMapping, HazardScenario, ImpairmentLimit

from .phase4_cases import cal, plan, settings

TPL = Path(__file__).resolve().parents[2] / "docs" / "phase4" / "hazard-import-templates"
MAP = CoordinateMapping(units="m", origin_page=[0, 0], ref_file=[1000, 2000], y_up=True)
LIM = [ImpairmentLimit(hazard_type="thermal_radiation", value=12.5, unit="kW/m2")]


def load(name, **opts):
    return import_file(name, (TPL / name).read_bytes(), ImportOptions(**opts))


def scenario(fps):
    return HazardScenario(id="imp", name="Imported", footprints=fps, mapping=MAP, limits=LIM)


@pytest.mark.parametrize("name", ["hazard_contours.csv", "hazard_contours.xlsx", "hazard_contours.geojson",
                                  "hazard_contours.dxf"])
def test_contour_templates_give_the_hand_worked_result(name):
    fps, log = load(name)
    assert len(fps) == 3
    assert {f.value for f in fps} == {5.0, 12.5, 37.5}
    assert all(f.hazard_type == "thermal_radiation" and f.unit == "kW/m2" and f.time_s == 75 for f in fps)
    x = assess(plan(), cal(), settings(), scenario(fps))["locations"][0]
    assert x["scenario_status"] == "Unaffected"
    assert x["aset_strict_s"] == pytest.approx(75.0) and x["margin_strict_s"] == pytest.approx(-5.0)
    assert x["margin_s"] == pytest.approx(75 - 50 / 1.2 - 30, abs=0.06)
    assert log[0]["level"] == "info"


def test_grid_template():
    fps, log = load("hazard_grid.csv")
    assert len(fps) == 1 and fps[0].shape == "grid"
    g = fps[0].grid
    assert (g["nx"], g["ny"], g["dx"], g["dy"]) == (25, 25, 1.0, 1.0)
    assert any("25 × 25 cells" in m["message"] for m in log)
    x = assess(plan(), cal(), settings(), scenario(fps))["locations"][0]
    # cells ≥ 12.5 kW/m2 cover x = 39.5 … 50.5 m: still passed at 30 + 50.5/1.2 = 72.1 s < 75 s
    assert x["scenario_status"] == "Unaffected" and x["aset_strict_s"] == pytest.approx(75.0)
    assert x["margin_s"] == pytest.approx(75 - 50.5 / 1.2 - 30, abs=0.06)


def test_other_types_template():
    fps, _ = load("hazard_other_types.csv")
    assert sorted({f.hazard_type for f in fps}) == ["overpressure", "toxic"]
    assert sorted(f.time_s for f in fps if f.hazard_type == "toxic") == [60, 180]


def test_csv_hole_and_defaults():
    csv = ("value,contour_id,part,x,y\n"
           "10,A,outer,0,0\n10,A,outer,10,0\n10,A,outer,10,10\n10,A,outer,0,10\n"
           "10,A,hole,4,4\n10,A,hole,6,4\n10,A,hole,6,6\n")
    fps, _ = import_file("x.csv", csv.encode(), ImportOptions(hazard_type="thermal", unit="kW/m2", time_s=30))
    assert len(fps) == 1 and len(fps[0].holes) == 1
    assert fps[0].hazard_type == "thermal_radiation" and fps[0].time_s == 30


def test_semicolon_csv_and_unit_alias():
    csv = "hazard_type;value;unit;x;y;contour_id\nop;0.1;barg;0;0;a\nop;0.1;barg;5;0;a\nop;0.1;barg;5;5;a\n"
    fps, _ = import_file("x.csv", csv.encode(), ImportOptions())
    assert fps[0].hazard_type == "overpressure" and fps[0].unit == "bar"


def test_irregular_grid_is_refused():
    csv = "hazard_type,unit,x,y,value\nthermal,kW/m2,0,0,1\nthermal,kW/m2,1,0,1\nthermal,kW/m2,2.5,0,1\n"
    with pytest.raises(ImportError_):
        import_file("g.csv", csv.encode(), ImportOptions())


def test_missing_columns_and_unknown_type():
    with pytest.raises(ImportError_):
        import_file("x.csv", b"a,b\n1,2\n", ImportOptions())
    with pytest.raises(ImportError_):
        import_file("x.csv", b"hazard_type,value,x,y,contour_id\nbanana,1,0,0,a\n", ImportOptions())
    with pytest.raises(ImportError_):
        import_file("x.shp", b"", ImportOptions())


def test_dxf_layer_map_and_ignored_layers():
    dxf = "\n".join(["0", "SECTION", "2", "ENTITIES",
                     "0", "LWPOLYLINE", "8", "FIRE-ZONE", "90", "3", "70", "1",
                     "10", "0", "20", "0", "10", "10", "20", "0", "10", "10", "20", "10",
                     "0", "LWPOLYLINE", "8", "WALLS", "90", "3", "70", "1",
                     "10", "0", "20", "0", "10", "1", "20", "0", "10", "1", "20", "1",
                     "0", "ENDSEC", "0", "EOF"])
    opts = ImportOptions(layer_map={"FIRE-ZONE": LayerRule(hazard_type="thermal", value=12.5, unit="kW/m2",
                                                           time_s=40)})
    fps, log = import_file("p.dxf", dxf.encode(), opts)
    assert len(fps) == 1 and fps[0].value == 12.5 and fps[0].time_s == 40
    assert any("WALLS" in m["message"] for m in log)


def test_geojson_multipolygon_and_properties():
    feat = dict(type="Feature", properties=dict(hazard_type="flammable", value=0.5, unit="LFL_fraction", time_s=12),
                geometry=dict(type="MultiPolygon", coordinates=[[[[0, 0], [4, 0], [4, 4], [0, 0]]],
                                                               [[[10, 10], [14, 10], [14, 14], [10, 10]]]]))
    fps, _ = import_file("f.geojson", json.dumps(dict(type="FeatureCollection", features=[feat])).encode(),
                         ImportOptions())
    assert len(fps) == 2 and all(f.hazard_type == "flammable" and f.time_s == 12 for f in fps)
