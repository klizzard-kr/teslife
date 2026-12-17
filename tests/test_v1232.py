"""v1.23.2: the long-period road map uses one Naver Polygon per level, so moving the map never leaves a copy."""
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


# A small DOM and a Naver Maps v3 stand-in that follows the SDK's own rules:
# offset = world px - projectionTopLeft - containerTopLeft; a drag moves the centre and
# containerTopLeft together (the container div is translated); "redraw" and zoom call draw()
# on every attached shape; a Polygon is one <svg><path> whose d is the rings joined by " Z ".
STUB = r"""
function El(tag) { this.tagName = tag; this.attrs = {}; this.style = {}; this.children = []; this.parentNode = null; }
El.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
El.prototype.appendChild = function (c) { if (c.parentNode) c.parentNode.removeChild(c); c.parentNode = this; this.children.push(c); return c; };
El.prototype.removeChild = function (c) { this.children = this.children.filter(x => x !== c); c.parentNode = null; return c; };
El.prototype.all = function (tag) { let out = []; this.children.forEach(c => { if (c.tagName === tag) out.push(c); out = out.concat(c.all(tag)); }); return out; };
const T = 256;
function LatLng(lat, lng) { this._lat = lat; this._lng = lng; }
LatLng.prototype.lat = function () { return this._lat; };
LatLng.prototype.lng = function () { return this._lng; };
function world(c, z) { const s = T * Math.pow(2, z); return { x: (c._lng + 180) / 360 * s, y: (90 - c._lat) / 180 * s }; }
const container = new El("div");
const pane = container.appendChild(new El("div"));
const map = { zoom: 12, centerW: { x: 0, y: 0 }, c: { x: 0, y: 0 }, size: { width: 400, height: 600 }, shapes: [], adds: 0, removes: 0 };
map.projTL = () => ({ x: map.centerW.x - 200, y: map.centerW.y - 300 });
const projection = { fromCoordToOffset(ll) {
  const w = world(ll, map.zoom), tl = map.projTL();
  return { x: w.x - tl.x - map.c.x, y: w.y - tl.y - map.c.y, round() { return { x: Math.round(this.x), y: Math.round(this.y) }; } };
} };
function Polygon(opts) {
  this.opts = opts; this.map = null; this.visible = true;
  this.svg = new El("svg"); this.path = this.svg.appendChild(new El("path"));
}
Polygon.prototype.setMap = function (m) {
  if (this.map) { pane.removeChild(this.svg); map.shapes = map.shapes.filter(s => s !== this); map.removes += 1; }
  this.map = m || null;
  if (m) { pane.appendChild(this.svg); map.shapes.push(this); map.adds += 1; this.draw(); }
};
Polygon.prototype.setVisible = function (on) { this.visible = on; this.svg.style.display = on ? "" : "none"; };
Polygon.prototype.draw = function () {
  this.drawn = this.opts.paths.map(r => r.map(p => projection.fromCoordToOffset(p).round()));
  this.path.setAttribute("d", this.drawn.map(r => "M " + r.map((p, i) => p.x + "," + p.y + (i === 0 ? " L" : "")).join(" ")).join(" Z ") + " Z");
};
const naver = { maps: { LatLng, Polygon, Point: function (x, y) { this.x = x; this.y = y; },
  Event: { addListener() { return {}; }, removeListener() {} } } };
function redraw() { map.shapes.forEach(s => s.draw()); }
function drag(dx, dy) { map.centerW.x -= dx; map.centerW.y -= dy; map.c = { x: map.c.x + dx, y: map.c.y + dy }; }
function resetPane() { map.c = { x: 0, y: 0 }; redraw(); }   // SDK redraw after the pane is reset
function zoomTo(z) { const k = Math.pow(2, z - map.zoom); map.centerW = { x: map.centerW.x * k, y: map.centerW.y * k }; map.zoom = z; redraw(); }
// Made-up lines on a flat grid, not a real place; same line counts as a real long period.
function roadData() {
  const counts = [2553, 482, 40, 12];
  let seed = 7;
  const rnd = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
  return { trips: 41, bounds: [[0, 0], [1, 1]], levels: counts.map((n, li) => ({ min: li, lines: Array.from({ length: n }, (_, j) => {
    const len = 2 + Math.floor(rnd() * 6), lat0 = rnd() * 0.5, lng0 = rnd() * 0.5;
    return Array.from({ length: len }, (_, k) => [lat0 + k * 0.001, lng0 + k * 0.0013]);
  }).concat(li === 0 ? [[[0.2, 0.2]]] : []) })) };
}
const ROAD_LEVELS = [
  { color: "#7fb8ec", weight: 2.5 }, { color: "#3f8ad6", weight: 3.5 },
  { color: "#1d5fae", weight: 4.5 }, { color: "#0b2f6b", weight: 5.5 },
];
function fitTo() {}
let activeTab = "trips";
"""


def _naver_lib() -> str:
    return (
        "(function (root) {\n  function asLeaflet(naver) {\n    var maps = naver.maps;\n"
        + _script(NAVER, "    function ll(")
        + _between(NAVER, "    function Group()", "    function Overlay(")
        + _between(NAVER, "    // Road levels for long periods:", "    function create(")
        + "    return { roadLevels: roadLevels, layerGroup: function () { return new Group(); },\n"
        "      polyline: function () { throw new Error('no per-line polyline on the road map'); } };\n"
        "  }\n  root.TeslifeNaver = { asLeaflet: asLeaflet };\n})(globalThis);\n"
        "const lib = globalThis.TeslifeNaver.asLeaflet(naver);\n"
        "function mapLib() { return lib; }\n"
    )


SNAP = r"""
function check(data) {
  const svgs = pane.all("svg"), paths = pane.all("path");
  const rings = map.shapes.map(s => s.opts.paths.length);
  // points matched to coordinates: every drawn point equals the SDK projection of its LatLng now,
  // and its screen place (offset + containerTopLeft) equals world - projectionTopLeft
  let bad = 0, n = 0;
  map.shapes.forEach(s => s.opts.paths.forEach((ring, i) => ring.forEach((p, k) => {
    const w = world(p, map.zoom), tl = map.projTL(), d = s.drawn[i][k];
    n += 1; if (Math.abs(d.x + map.c.x - (w.x - tl.x)) > 0.5 || Math.abs(d.y + map.c.y - (w.y - tl.y)) > 0.5) bad += 1;
  })));
  // each ring goes out along its line and back: [p0..pn, pn-1..p0]
  let shapeBad = 0;
  map.shapes.forEach((s, li) => {
    const lines = data.levels[s.opts.zIndex].lines.filter(l => l && l.length > 1);
    s.opts.paths.forEach((ring, i) => {
      const line = lines[i], want = line.concat(line.slice(0, -1).reverse());
      if (ring.length !== want.length || ring.some((p, k) => p._lat !== want[k][0] || p._lng !== want[k][1])) shapeBad += 1;
    });
  });
  const zs = paths.map(p => (p.attrs.d.match(/Z/g) || []).length);
  return { svgs: svgs.length, paths: paths.length, rings, zs, bad, points: n, shapeBad,
    colors: map.shapes.map(s => s.opts.strokeColor), weights: map.shapes.map(s => s.opts.strokeWeight),
    z: map.shapes.map(s => s.opts.zIndex), opacity: map.shapes.map(s => s.opts.strokeOpacity),
    fill: map.shapes.map(s => [s.opts.fillColor, s.opts.fillOpacity, s.opts.clickable, s.opts.strokeLineCap, s.opts.strokeLineJoin]),
    shown: map.shapes.map(s => s.visible) };
}
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class NaverRoadShapesTests(unittest.TestCase):
    def _run(self, steps: str) -> dict:
        draw = _script(HTML, "    function drawRoadLevels(")
        src = STUB + _naver_lib() + SNAP + "let tripsRoadView = null;\n" + draw + (
            "const data = roadData();\n"
            "const layer = lib.layerGroup(); layer.map = { _raw: map };\n"
            "map.centerW = world(new LatLng(0.25, 0.25), map.zoom);\n"
        ) + steps
        out = subprocess.run(["node", "-e", src], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr[-1500:])
        return json.loads(out.stdout)

    def test_drags_idle_zoom_leave_one_drawing(self) -> None:
        r = self._run(
            "const snaps = [];\n"
            "drawRoadLevels(map, layer, data); snaps.push(check(data));\n"
            "for (const [dx, dy] of [[-120, 60], [90, -140], [-60, -80], [150, 40], [30, 30]]) {\n"
            "  for (let s = 0; s < 8; s++) drag(dx / 8, dy / 8);\n"
            "  snaps.push(check(data));\n"          # after a drag, before any redraw
            "  redraw(); snaps.push(check(data));\n"  # idle / redraw
            "}\n"
            "resetPane(); snaps.push(check(data));\n"
            "zoomTo(14); snaps.push(check(data)); zoomTo(9); snaps.push(check(data));\n"
            "drag(-40, 25); zoomTo(11); snaps.push(check(data));\n"
            "process.stdout.write(JSON.stringify({ snaps, adds: map.adds, removes: map.removes }));\n"
        )
        for s in r["snaps"]:
            self.assertEqual(s["svgs"], 4)                       # one shape per level, never more
            self.assertEqual(s["paths"], 4)
            self.assertEqual(s["rings"], [2553, 482, 40, 12])    # one ring per drawable road
            self.assertEqual(s["zs"], [2553, 482, 40, 12])
            self.assertEqual(s["bad"], 0)                        # points still on their coordinates
            self.assertEqual(s["shapeBad"], 0)
        self.assertEqual(r["adds"], 4)                           # moving and zooming adds nothing
        self.assertEqual(r["removes"], 0)
        s = r["snaps"][0]
        self.assertEqual(s["colors"], ["#7fb8ec", "#3f8ad6", "#1d5fae", "#0b2f6b"])
        self.assertEqual(s["weights"], [2.5, 3.5, 4.5, 5.5])
        self.assertEqual(s["z"], [0, 1, 2, 3])                   # light level at the bottom
        self.assertEqual(s["opacity"], [0.9, 0.9, 0.9, 0.9])
        for f in s["fill"]:
            self.assertEqual(f, ["none", 0, False, "round", "round"])

    def test_period_change_tab_and_double_draw(self) -> None:
        r = self._run(
            "drawRoadLevels(map, layer, data);\n"
            "drawRoadLevels(map, layer, data);\n"           # period change: replaced, not stacked
            "const again = check(data);\n"
            "const other = lib.layerGroup(); other.map = { _raw: map };\n"
            "lib.roadLevels([{ color: '#000', weight: 3, lines: [[[0, 0], [0.01, 0.01]]] }]).addTo(other);\n"
            "const single = pane.all('svg').length;\n"      # a second drawing on the same map drops the first
            "other.clearLayers();\n"
            "drawRoadLevels(map, layer, data);\n"
            "tripsRoadView.setVisible(false); const hidden = check(data).shown;\n"
            "tripsRoadView.setVisible(true); const shown = check(data).shown;\n"
            "layer.clearLayers(); const cleared = pane.all('svg').length;\n"
            "activeTab = 'home'; drawRoadLevels(map, layer, data); const away = check(data).shown;\n"
            "process.stdout.write(JSON.stringify({ again, single, hidden, shown, cleared, away }));\n"
        )
        self.assertEqual(r["again"]["svgs"], 4)
        self.assertEqual(r["single"], 1)
        self.assertEqual(r["hidden"], [False] * 4)
        self.assertEqual(r["shown"], [True] * 4)
        self.assertEqual(r["cleared"], 0)
        self.assertEqual(r["away"], [False] * 4)


class SourceTests(unittest.TestCase):
    def test_versions(self) -> None:
        self.assertIn('const APP_VERSION = "v1.24.10"', HTML)
        self.assertIn('{ version: "1.23.2", features: [], fixes: [', HTML)
        self.assertIn('{ version: "1.23.1"', HTML)
        self.assertIn("현재 버전은 v1.24.10입니다.", README)
        self.assertIn("화면의 제품 버전은 `v1.24.10`", DESIGN)
        self.assertIn("\n## v1.23.2\n", CHANGELOG)

    def test_sdk_shapes_only(self) -> None:
        self.assertIn('<script src="/static/naver-map.js?v=6"></script>', HTML)
        block = _between(NAVER, "    // Road levels for long periods:", "    function create(")
        self.assertIn("new maps.Polygon({", block)
        self.assertNotIn("OverlayView", block)       # no hand-made overlay any more
        self.assertNotIn("createElementNS", block)
        self.assertNotIn('"idle"', block)
        fn = _script(HTML, "    function drawRoadLevels(")
        self.assertIn("tripsRoadView = lib.roadLevels(levels).addTo(layer);", fn)

    def test_docs(self) -> None:
        self.assertIn("`naver.maps.Polygon` 하나를 만든다", DESIGN)
        self.assertIn("겹쳐 보이던 문제를 고쳤어요", CHANGELOG.split("\n## v1.23.2\n")[1].split("\n## ")[0])


if __name__ == "__main__":
    unittest.main()
