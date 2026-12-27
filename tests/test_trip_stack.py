"""Trips overview map: newest route stays on top, including after select/deselect."""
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
    return src[i:src.index(end, i)]


def _script(src: str, marker: str) -> str:
    i = src.index(marker)
    return src[i:src.index("\n    }\n", i) + len("\n    }\n")]


def _node(script: str) -> str:
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise AssertionError((out.stdout or "") + "\n" + (out.stderr or ""))
    return out.stdout


NAVER_STUB = r"""
function LatLng(lat, lng) { this._lat = lat; this._lng = lng; }
LatLng.prototype.lat = function () { return this._lat; };
LatLng.prototype.lng = function () { return this._lng; };
const drawn = [];
function Polyline(opts) {
  this.opts = Object.assign({ zIndex: 0 }, opts || {});
  this.zIndex = this.opts.zIndex;
  drawn.push(this);
}
Polyline.prototype.setOptions = function (next) { Object.assign(this.opts, next || {}); if (next && next.zIndex != null) this.zIndex = next.zIndex; };
Polyline.prototype.setZIndex = function (z) { this.zIndex = z; this.opts.zIndex = z; };
Polyline.prototype.setMap = function () {};
const naver = { maps: { LatLng, Polyline, Event: { addListener() { return {}; } } } };
"""


class SourceTests(unittest.TestCase):
    def test_cache_bust_and_polyline_zindex(self) -> None:
        self.assertIn('<script src="/static/naver-map.js?v=7"></script>', HTML)
        stroke = _between(NAVER, "    function strokeOf(", "    function circleHtml(")
        self.assertIn("if (style.zIndex != null) stroke.zIndex = style.zIndex;", stroke)
        self.assertIn("raw.setOptions(strokeOf(style));", stroke)
        self.assertIn("raw.setZIndex(style.zIndex)", stroke)
        self.assertIn("applyStroke(raw, line._style);", stroke)

    def test_trip_routes_keep_newest_on_top(self) -> None:
        self.assertIn("function tripRouteZ(", HTML)
        self.assertIn("function restackTripRoutes(", HTML)
        style = _script(HTML, "    function routeStyle(")
        self.assertIn("zIndex: zIndex", style)
        paint = _between(HTML, "    function paintSelected(", "    function toggleTrip(")
        self.assertIn("restackTripRoutes();", paint)
        self.assertIn("zIndex: topZ", paint)
        self.assertNotIn("if (on) l.bringToFront();", paint)
        routes = _script(HTML, "    function drawTripRoutes(")
        self.assertIn("for (let i = tripRoutes.length - 1; i >= 0; i--) {  // newest on top", routes)
        self.assertIn("routeStyle(i, pickedTrip)", routes)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class NaverPolylineZIndexTests(unittest.TestCase):
    def test_create_setstyle_and_bring_to_front(self) -> None:
        lib = (
            NAVER_STUB
            + "(function (root) {\n  function asLeaflet(naver) {\n    var maps = naver.maps;\n"
            + _between(NAVER, "    function ll(", "    function circleHtml(")
            + "    return { polyline: polyline };\n"
            "  }\n  root.TeslifeNaver = { asLeaflet: asLeaflet };\n})(globalThis);\n"
            "const api = globalThis.TeslifeNaver.asLeaflet(naver);\n"
            "const plain = api.polyline([[0, 0], [1, 1]], { color: '#111', weight: 4, opacity: 0.9 });\n"
            "const ranked = api.polyline([[0, 0], [1, 0]], { color: '#222', weight: 4, opacity: 0.9, zIndex: 3 });\n"
            "ranked.setStyle({ zIndex: 5, weight: 6 });\n"
            "ranked.bringToFront();\n"
            "const afterFront = ranked._raw.zIndex;\n"
            "ranked.setStyle({ zIndex: 2 });\n"
            "plain.setStyle({ weight: 5 });\n"
            "process.stdout.write(JSON.stringify({\n"
            "  plainHasZ: Object.prototype.hasOwnProperty.call(plain._raw.opts, 'zIndex') && plain._raw.opts.zIndex !== 0,\n"
            "  plainZ: plain._raw.zIndex,\n"
            "  rankedCreated: 3,\n"
            "  afterSet: 5,\n"
            "  afterFront: afterFront,\n"
            "  restored: ranked._raw.zIndex,\n"
            "  rankedWeight: ranked._raw.opts.strokeWeight,\n"
            "  plainWeight: plain._raw.opts.strokeWeight\n"
            "}));\n"
        )
        got = json.loads(_node(lib))
        self.assertFalse(got["plainHasZ"])
        self.assertEqual(got["plainZ"], 0)
        self.assertEqual(got["afterFront"], 1000)
        self.assertEqual(got["restored"], 2)
        self.assertEqual(got["rankedWeight"], 6)
        self.assertEqual(got["plainWeight"], 5)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TripRestackTests(unittest.TestCase):
    def test_select_then_deselect_restores_newest_on_top(self) -> None:
        src = (
            "function routePalette() { return ['#111', '#222', '#333']; }\n"
            "let tripRoutes = [];\n"
            "let pickedTrip = null;\n"
            + _script(HTML, "    function tripRouteZ(")
            + _script(HTML, "    function routeStyle(")
            + _script(HTML, "    function restackTripRoutes(")
            + r"""
function line(id) {
  return {
    id: id, z: 0, order: 0,
    setStyle(next) { if (next && next.zIndex != null) this.z = next.zIndex; },
    bringToFront() { this.order = ++seq; this.z = 1000; }
  };
}
let seq = 0;
function snap() {
  return tripRoutes.map(r => ({ id: r.start_ts, z: r.lines[0].z, order: r.lines[0].order }));
}
tripRoutes = [
  { start_ts: 'newest', lines: [line('newest')] },
  { start_ts: 'middle', lines: [line('middle')] },
  { start_ts: 'oldest', lines: [line('oldest')] },
];
tripRoutes.forEach((r, i) => r.lines.forEach(l => l.setStyle(routeStyle(i, pickedTrip))));
restackTripRoutes();
const initial = snap();
pickedTrip = 'oldest';
tripRoutes.forEach((r, i) => r.lines.forEach(l => l.setStyle(routeStyle(i, pickedTrip))));
restackTripRoutes();
const selected = snap();
pickedTrip = null;
tripRoutes.forEach((r, i) => r.lines.forEach(l => l.setStyle(routeStyle(i, pickedTrip))));
restackTripRoutes();
const cleared = snap();
pickedTrip = 'middle';
tripRoutes.forEach((r, i) => r.lines.forEach(l => l.setStyle(routeStyle(i, pickedTrip))));
restackTripRoutes();
const other = snap();
process.stdout.write(JSON.stringify({ initial, selected, cleared, other }));
"""
        )
        got = json.loads(_node(src))
        self.assertEqual([row["z"] for row in got["initial"]], [3, 2, 1])
        self.assertEqual([row["id"] for row in sorted(got["initial"], key=lambda r: r["order"])],
                         ["oldest", "middle", "newest"])
        self.assertEqual(got["selected"][2]["z"], 4)  # oldest selected sits above the others
        self.assertEqual(max(got["selected"], key=lambda r: r["order"])["id"], "oldest")
        self.assertEqual([row["z"] for row in got["cleared"]], [3, 2, 1])
        self.assertEqual([row["id"] for row in sorted(got["cleared"], key=lambda r: r["order"])],
                         ["oldest", "middle", "newest"])
        self.assertEqual(got["other"][1]["z"], 4)
        self.assertEqual(max(got["other"], key=lambda r: r["order"])["id"], "middle")
        self.assertGreater(got["cleared"][0]["z"], got["cleared"][2]["z"])


if __name__ == "__main__":
    unittest.main()
