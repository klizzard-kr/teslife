"""v1.23.1: the long-period road map draws one SVG overlay (one path per level) on Naver."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web/static/index.html").read_text(encoding="utf-8")
NAVER = (ROOT / "web/static/naver-map.js").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
DESIGN = (ROOT / "docs/DESIGN.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def _between(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def _script(src: str, marker: str) -> str:
    i = src.index(marker)
    return src[i:src.index("\n    }\n", i) + len("\n    }\n")]


# A small DOM and a Naver Maps v3 stand-in. The projection is a flat made-up grid:
# x = (lng - 20) * k, y = (12 - lat) * k, where k is the zoom scale. Not a real place.
STUB = r"""
function El(tag) { this.tagName = tag; this.attrs = {}; this.style = {}; this.children = []; this.parentNode = null; }
El.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
El.prototype.getAttribute = function (k) { return this.attrs[k]; };
El.prototype.appendChild = function (c) { c.parentNode = this; this.children.push(c); return c; };
El.prototype.removeChild = function (c) { this.children = this.children.filter(x => x !== c); c.parentNode = null; return c; };
const document = { createElementNS: (ns, tag) => { const e = new El(tag); e.ns = ns; return e; },
  createElement: tag => new El(tag) };
const listeners = [];
const naver = { maps: {
  LatLng: function (lat, lng) { this._lat = lat; this._lng = lng; },
  Point: function (x, y) { this.x = x; this.y = y; },
  Event: {
    addListener: function (target, name, fn) { const h = { target, name, fn }; listeners.push(h); return h; },
    removeListener: function (h) { const i = listeners.indexOf(h); if (i >= 0) listeners.splice(i, 1); },
  },
} };
naver.maps.LatLng.prototype.lat = function () { return this._lat; };
naver.maps.LatLng.prototype.lng = function () { return this._lng; };
let projections = 0;
const fakeMap = {
  k: 1000, size: { width: 4000, height: 4000 }, center: new naver.maps.LatLng(11, 21),
  pane: new El("div"),
  getSize() { return this.size; },
  getCenter() { return this.center; },
};
const projection = { fromCoordToOffset(c) {
  projections += 1;
  return new naver.maps.Point((c._lng - 20) * fakeMap.k, (12 - c._lat) * fakeMap.k);
} };
// OverlayView like the SDK: setMap(map) runs onAdd then draw; setMap(null) runs onRemove.
naver.maps.OverlayView = function () {};
naver.maps.OverlayView.prototype.setMap = function (m) {
  if (this.__map === m) return;
  if (this.__map) { this.onRemove(); }
  this.__map = m || null;
  if (m) { this.onAdd(); this.draw(); }
};
naver.maps.OverlayView.prototype.getMap = function () { return this.__map || null; };
naver.maps.OverlayView.prototype.getPanes = function () { return { overlayLayer: this.__map.pane }; };
naver.maps.OverlayView.prototype.getProjection = function () { return this.__map ? projection : null; };
function fire(name) { listeners.filter(h => h.target === fakeMap && h.name === name).forEach(h => h.fn()); }
function roadData() {
  const a = [[10, 20], [10.001, 20]], b = [[10.002, 20], [10.003, 20], [10.0031, 20.0001], [10.004, 20.001]];
  const c = [[11, 21], [11.001, 21.001]], d = [[12, 22], [12.001, 22]];
  return { trips: 3, bounds: [[10, 20], [12, 22]], levels: [
    { min: 1, max: 1, lines: [a, b, [[10, 20]]] },
    { min: 2, max: 3, lines: [c] },
    { min: 4, max: 9, lines: [] },
    { min: 10, max: null, lines: [d] },
  ] };
}
const ROAD_LEVELS = [
  { color: "#7fb8ec", weight: 2.5, label: "1" },
  { color: "#3f8ad6", weight: 3.5, label: "2" },
  { color: "#1d5fae", weight: 4.5, label: "3" },
  { color: "#0b2f6b", weight: 5.5, label: "4" },
];
const fits = [];
function fitTo(map, b) { fits.push(!!b); }
let activeTab = "trips";
"""


def _naver_lib() -> str:
    return (
        "(function (root) {\n  function asLeaflet(naver) {\n    var maps = naver.maps;\n"
        + _script(NAVER, "    function ll(")
        + _between(NAVER, "    function Group()", "    function Overlay(")
        + _between(NAVER, "    function Overlay(", "    function strokeOf(")
        + _between(NAVER, "    var SVG_NS", "    function create(")
        + "    return { roadLevels: roadLevels, layerGroup: function () { return new Group(); },\n"
        "      polyline: function () { throw new Error('no per-line polyline on the road map'); } };\n"
        "  }\n  root.TeslifeNaver = { asLeaflet: asLeaflet };\n})(globalThis);\n"
        "const lib = globalThis.TeslifeNaver.asLeaflet(naver);\n"
        "function mapLib() { return lib; }\n"
    )


def _snap() -> str:
    return (
        "function snap() {\n"
        "  const svgs = fakeMap.pane.children;\n"
        "  const svg = svgs[0];\n"
        "  return { svgs: svgs.length, display: svg ? svg.style.display : null,\n"
        "    pointer: svg ? svg.style.pointerEvents : null,\n"
        "    box: svg ? [svg.style.left, svg.style.top, svg.style.width, svg.style.height, svg.attrs.viewBox] : null,\n"
        "    paths: svg ? svg.children.map(p => ({ d: p.attrs.d || '', stroke: p.attrs.stroke, width: p.attrs['stroke-width'],\n"
        "      opacity: p.attrs['stroke-opacity'], join: p.attrs['stroke-linejoin'], cap: p.attrs['stroke-linecap'],\n"
        "      fill: p.attrs.fill, pointer: p.style.pointerEvents })) : [],\n"
        "    listeners: listeners.length };\n"
        "}\n"
    )


# The Naver SVG overlay checks moved to tests/test_v1232.py (v1.23.2 draws one Naver Polygon per level).


@unittest.skipUnless(shutil.which("node"), "node not installed")
class LeafletRoadTests(unittest.TestCase):
    def test_one_multi_line_per_level(self) -> None:
        draw = _script(HTML, "    function drawRoadLevels(")
        src = STUB + (
            "const made = [];\n"
            "const leaf = { polyline(latlngs, style) { const o = { latlngs, style, addTo(l) { l.items.push(o); return o; } }; made.push(o); return o; } };\n"
            "function mapLib() { return leaf; }\n"
            "let tripsRoadView = null;\n"
        ) + draw + (
            "const layer = { items: [], cleared: 0, clearLayers() { this.cleared += 1; this.items = []; } };\n"
            "drawRoadLevels({}, layer, roadData());\n"
            "process.stdout.write(JSON.stringify({ n: layer.items.length,\n"
            "  rings: layer.items.map(o => o.latlngs.length), colors: layer.items.map(o => o.style.color),\n"
            "  weights: layer.items.map(o => o.style.weight), inter: layer.items.map(o => o.style.interactive),\n"
            "  op: layer.items.map(o => o.style.opacity), view: tripsRoadView }));\n"
        )
        out = subprocess.run(["node", "-e", src], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr[-1200:])
        r = json.loads(out.stdout)
        self.assertEqual(r["n"], 3)                     # empty level skipped
        self.assertEqual(r["rings"], [2, 1, 1])         # one-point line dropped
        self.assertEqual(r["colors"], ["#7fb8ec", "#3f8ad6", "#0b2f6b"])
        self.assertEqual(r["weights"], [2.5, 3.5, 5.5])
        self.assertEqual(r["inter"], [False, False, False])
        self.assertEqual(r["op"], [0.9, 0.9, 0.9])
        self.assertIsNone(r["view"])


class SourceTests(unittest.TestCase):
    def test_versions(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.10"', HTML)
        self.assertIn('{ version: "1.23.1", features: [], fixes: [', HTML)  # note kept
        self.assertIn('{ version: "1.23.0"', HTML)
        self.assertIn("현재 버전은 v1.24.10입니다.", README)
        self.assertIn("화면의 제품 버전은 `v1.24.10`", DESIGN)
        self.assertIn("\n## v1.23.1\n", CHANGELOG)
        self.assertIn("\n## v1.23.0\n", CHANGELOG)

    def test_wrapper_and_cache_bust(self) -> None:
        self.assertIn("      roadLevels: roadLevels,\n", NAVER)


    def test_draw_and_tabs(self) -> None:
        fn = _script(HTML, "    function drawRoadLevels(")
        self.assertIn("if (lib.roadLevels) {", fn)
        self.assertNotIn("lv.lines.forEach(", fn)
        self.assertIn('      if (tripsRoadView) tripsRoadView.setVisible(name === "trips");\n', HTML)
        routes = _script(HTML, "    function drawTripRoutes(")
        self.assertIn("tripsLayer.clearLayers();\n      tripsRoadView = null;", routes)

    def test_docs(self) -> None:
        self.assertIn("`roadLevels`가", DESIGN)
        v1231 = CHANGELOG.split("\n## v1.23.1\n")[1].split("\n## ")[0]
        self.assertIn("버벅이던 문제를 고쳤어요", v1231)

if __name__ == "__main__":
    unittest.main()
