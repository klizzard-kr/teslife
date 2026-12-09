"""v1.22.1: road-level lines drawn one by one, period date inputs centred vertically."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
NAVER = (ROOT / "web/static/naver-map.js").read_text(encoding="utf-8")


def _between(src: str, start: str, end: str) -> str:
    i = src.index(start)
    j = src.index(end, i)
    return src[i:j]


def _script(src: str, marker: str) -> str:
    """The source of one top-level function inside an IIFE file (4-space indent)."""
    i = src.index(marker)
    return src[i:src.index("\n    }\n", i) + len("\n    }\n")]


# A stand-in for the Naver Maps v3 Polyline: every path entry must be a single point.
NAVER_STUB = """
const naver = { maps: {
  LatLng: function (lat, lng) { this._lat = lat; this._lng = lng; },
  Polyline: function (opts) { this.opts = opts; this.map = null; },
} };
naver.maps.Polyline.prototype.setMap = function (m) { this.map = m; };
naver.maps.Polyline.prototype.setOptions = function (o) { Object.assign(this.opts, o); };
naver.maps.Event = { addListener: function () {} };
function roadData() {
  // made-up round points, not a real place
  const a = [[10, 20], [10.001, 20]], b = [[10.002, 20], [10.003, 20], [10.004, 20.001]];
  const c = [[11, 21], [11.001, 21.001]], d = [[12, 22], [12.001, 22]];
  return { trips: 3, bounds: [[10, 20], [12, 22]], levels: [
    { min: 1, max: 1, lines: [a, b] },
    { min: 2, max: 3, lines: [c] },
    { min: 4, max: 9, lines: [] },
    { min: 10, max: null, lines: [d] },
  ] };
}
function fakeLayer() {
  return { items: [], cleared: 0,
    clearLayers() { this.cleared += 1; this.items = []; },
    addLayer(x) { this.items.push(x); } };
}
const ROAD_LEVELS = [
  { color: "#7fb8ec", weight: 2.5, label: "1" },
  { color: "#3f8ad6", weight: 3.5, label: "2" },
  { color: "#1d5fae", weight: 4.5, label: "3" },
  { color: "#0b2f6b", weight: 5.5, label: "4" },
];
"""


class VersionTests(unittest.TestCase):
    def test_version_strings(self) -> None:
        self.assertIn('const APP_VERSION = "v1.22.1"', HTML)
        self.assertIn('{ version: "1.22.1"', HTML)
        self.assertIn('{ version: "1.22.0"', HTML)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class RoadLevelsDrawTests(unittest.TestCase):
    def _run(self, lib_setup: str) -> dict:
        draw = _script(HTML, "    function drawRoadLevels(")
        src = (
            NAVER_STUB + lib_setup +
            "const fits = [];\nfunction fitTo(map, b) { fits.push(!!b); }\n" +
            draw +
            "const layer = fakeLayer();\n"
            "drawRoadLevels({}, layer, roadData());\n"
            "const first = summarize(layer);\n"
            "drawRoadLevels({}, layer, roadData());\n"
            "process.stdout.write(JSON.stringify({ first, second: summarize(layer), cleared: layer.cleared, fits }));\n"
        )
        out = subprocess.run(["node", "-e", src], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr[-800:])
        return json.loads(out.stdout)

    def test_naver_gets_one_line_per_polyline(self) -> None:
        # Use the real Naver wrapper source (ll, Overlay, Group, polyline) with a Naver stub.
        wrapper = "(function (root) {\n  function asLeaflet(naver) {\n    var maps = naver.maps;\n"
        body_ll = _script(NAVER, "    function ll(")
        body_group = _between(NAVER, "    function Group()", "    function Overlay(")
        body_overlay = _between(NAVER, "    function Overlay(", "    function strokeOf(")
        body_stroke = _between(NAVER, "    function strokeOf(", "    function polyline(")
        body_poly = _script(NAVER, "    function polyline(")
        lib = (
            wrapper + body_ll + body_group + body_overlay + body_stroke + body_poly +
            "    return { polyline: polyline, layerGroup: function () { return new Group(); } };\n"
            "  }\n  root.TeslifeNaver = { asLeaflet: asLeaflet };\n})(globalThis);\n"
            "const naverLib = globalThis.TeslifeNaver.asLeaflet(naver);\n"
            "function mapLib() { return naverLib; }\n"
            "function summarize(layer) {\n"
            "  const lines = layer.items.map(it => it._raw);\n"
            "  const bad = lines.filter(p => (p.opts.path || []).some(pt => !pt || !isFinite(pt._lat) || !isFinite(pt._lng))).length;\n"
            "  return { polylines: lines.length, bad_paths: bad,\n"
            "    points: lines.map(p => p.opts.path.length), colors: lines.map(p => p.opts.strokeColor),\n"
            "    weights: lines.map(p => p.opts.strokeWeight), on_map: lines.filter(p => p.map).length };\n"
            "}\n"
        )
        r = self._run(lib)
        f = r["first"]
        self.assertEqual(f["polylines"], 4)       # 2 + 1 + 0 + 1 lines
        self.assertEqual(f["bad_paths"], 0)       # no NaN coordinates
        self.assertEqual(f["points"], [2, 3, 2, 2])
        self.assertEqual(f["colors"], ["#7fb8ec", "#7fb8ec", "#3f8ad6", "#0b2f6b"])
        self.assertEqual(f["weights"], [2.5, 2.5, 3.5, 5.5])
        # redraw clears the old lines instead of stacking them
        self.assertEqual(r["cleared"], 2)
        self.assertEqual(r["second"]["polylines"], 4)
        self.assertEqual(r["fits"], [True, True])

    def test_leaflet_still_draws_every_line(self) -> None:
        lib = (
            "// Leaflet Polyline semantics: a flat list of points is one line; a nested list is\n"
            "// multi-polyline and keeps every ring. Record what would be drawn.\n"
            "function isPoint(p) { return Array.isArray(p) && typeof p[0] === 'number' && typeof p[1] === 'number'; }\n"
            "const leafletLib = { polyline: function (latlngs, style) {\n"
            "  const rings = (latlngs || []).length && isPoint(latlngs[0]) ? [latlngs] : (latlngs || []);\n"
            "  return { rings: rings, options: style || {}, addTo: function (layer) { layer.addLayer(this); return this; } };\n"
            "} };\n"
            "function mapLib() { return leafletLib; }\n"
            "function summarize(layer) {\n"
            "  const rings = layer.items.flatMap(p => p.rings);\n"
            "  const bad = rings.filter(r => !r.length || r.some(q => !isPoint(q) || !isFinite(q[0]) || !isFinite(q[1]))).length;\n"
            "  return { polylines: rings.length, bad_paths: bad,\n"
            "    points: rings.map(r => r.length), colors: layer.items.flatMap(p => p.rings.map(() => p.options.color)) };\n"
            "}\n"
        )
        r = self._run(lib)
        f = r["first"]
        self.assertEqual(f["polylines"], 4)
        self.assertEqual(f["bad_paths"], 0)
        self.assertEqual(f["points"], [2, 3, 2, 2])
        self.assertEqual(f["colors"], ["#7fb8ec", "#7fb8ec", "#3f8ad6", "#0b2f6b"])
        self.assertEqual(r["second"]["polylines"], 4)

    def test_source_draws_each_line(self) -> None:
        fn = _script(HTML, "    function drawRoadLevels(")
        self.assertIn("layer.clearLayers();", fn)
        self.assertIn("lv.lines.forEach(line => {", fn)
        self.assertNotIn("polyline(lv.lines", fn)
        self.assertIn("fitTo(map, data.bounds);", fn)


class PeriodDateInputCssTests(unittest.TestCase):
    def test_date_value_centred_vertically(self) -> None:
        self.assertIn(".range-inputs input::-webkit-date-and-time-value { text-align: center; min-height: 100%; }", HTML)
        self.assertIn(
            ".range-inputs input::-webkit-datetime-edit,\n"
            "    .range-inputs input::-webkit-datetime-edit-fields-wrapper { display: flex; align-items: center; justify-content: center; width: 100%; height: 100%; }",
            HTML,
        )
        self.assertIn('<input id="period-from" type="date"', HTML)
        self.assertIn('<input id="period-to" type="date"', HTML)


if __name__ == "__main__":
    unittest.main()
