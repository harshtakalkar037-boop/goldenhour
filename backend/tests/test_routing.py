"""Road import and the built-in routing engine, on small hand-made networks."""
import math
from pathlib import Path

import numpy as np
import pytest

from app.routing.engine import BuiltinRouter, straight_line_km
from app.routing.osm_import import _split_segments, _Way, build_graph, oneway_direction, parse_maxspeed


def write_osm(path: Path, nodes: dict, ways: list) -> Path:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<osm version="0.6">']
    for i, (lat, lon) in nodes.items():
        lines.append(f'<node id="{i}" version="1" lat="{lat}" lon="{lon}"/>')
    for wid, refs, tags in ways:
        lines.append(f'<way id="{wid}" version="1">')
        lines += [f'<nd ref="{r}"/>' for r in refs]
        lines += [f'<tag k="{k}" v="{v}"/>' for k, v in tags.items()]
        lines.append("</way>")
    lines.append("</osm>")
    path.write_text("\n".join(lines))
    return path


@pytest.fixture
def square(tmp_path):
    """A 4-corner loop ~11 km a side. Top edge A->B is one-way, so B->A must go round the loop."""
    nodes = {1: (10.0, 70.0), 2: (10.0, 70.1), 3: (9.9, 70.1), 4: (9.9, 70.0), 5: (10.0, 70.05)}
    ways = [
        (10, [1, 5, 2], {"highway": "trunk", "oneway": "yes", "ref": "T1"}),
        (11, [2, 3], {"highway": "trunk", "ref": "T2"}),
        (12, [3, 4], {"highway": "trunk", "ref": "T3"}),
        (13, [4, 1], {"highway": "trunk", "ref": "T4"}),
        (14, [1, 4], {"highway": "footway"}),  # not routable, must be ignored
    ]
    osm = write_osm(tmp_path / "square.osm", nodes, ways)
    res = build_graph(osm, tmp_path / "g.npz", coverage_classes=("trunk",))
    return BuiltinRouter(res.path), res


def test_parsers():
    assert parse_maxspeed("60") == 60
    assert parse_maxspeed("50 km/h") == 50
    assert round(parse_maxspeed("30 mph"), 1) == 48.3
    assert parse_maxspeed("signals") is None
    assert oneway_direction({"oneway": "yes"}) == 1
    assert oneway_direction({"oneway": "-1"}) == -1
    assert oneway_direction({"highway": "motorway"}) == 1
    assert oneway_direction({"highway": "motorway", "oneway": "no"}) == 0
    assert oneway_direction({"junction": "roundabout"}) == 1
    assert oneway_direction({"highway": "trunk"}) == 0


def test_build_graph_keeps_only_junctions(square):
    router, res = square
    assert res.nodes == 4  # node 5 is a mid-way vertex, not a junction; the footway is ignored
    assert res.edges == 7  # one one-way piece + three two-way pieces
    assert res.main_component_nodes == 4
    assert res.meta["segments"] == len(res.segments) > 0


def test_segments_cover_way_length():
    lats = [10.0, 10.0, 10.0]
    lons = [70.0, 70.03, 70.1]
    way = _Way(1, "trunk", "X", None, 0, 65, [1, 2, 3], lats, lons)
    segs = _split_segments(way, 1000)
    total = straight_line_km((10.0, 70.0), (10.0, 70.1))
    assert abs(sum(s["length_km"] for s in segs) - total) < 0.01
    assert all(0.8 < s["length_km"] < 1.2 for s in segs)
    assert segs[0]["coords"][0] == [10.0, 70.0] and segs[-1]["coords"][-1] == [10.0, 70.1]
    assert [s["seq"] for s in segs] == list(range(len(segs)))


def test_oneway_is_respected(square):
    router, _ = square
    a, b = (10.0, 70.0), (10.0, 70.1)
    ab = router.travel_from(a, [b]).times_s[0]
    ba = router.travel_from(b, [a]).times_s[0]
    side = straight_line_km(a, b)
    assert ab == pytest.approx(side / 65 * 3600, rel=0.02)          # straight along the top edge
    assert ba == pytest.approx(3 * side / 65 * 3600, rel=0.05)      # forced round the other three sides


def test_same_piece_direct_and_route_geometry(square):
    router, _ = square
    a, b = (10.0, 70.01), (10.0, 70.04)
    tr = router.travel_from(a, [b])
    # along-road time plus two short (<100 m) access hops at 20 km/h
    assert tr.times_s[0] == pytest.approx(straight_line_km(a, b) / 65 * 3600 + 2 * 0.1 / 20 * 3600, rel=0.15)
    coords, km = tr.route_to(0)
    assert coords[0] == [10.0, 70.01] and coords[-1] == [10.0, 70.04]
    assert km == pytest.approx(straight_line_km(a, b), rel=0.2)


def test_route_is_continuous(square):
    router, _ = square
    tr = router.travel_from((10.0, 70.1), [(10.0, 70.0)])
    coords, km = tr.route_to(0)
    jumps = [straight_line_km(tuple(p), tuple(q)) for p, q in zip(coords[:-1], coords[1:])]
    assert max(jumps) < 12  # no teleporting: longest step is one side of the square
    assert km == pytest.approx(3 * straight_line_km((10.0, 70.0), (10.0, 70.1)), rel=0.05)


def test_route_geometry_separates_off_road_access_from_road(square):
    router, _ = square
    origin = (10.001, 70.01)  # about 111 m north of the mapped road
    target = (10.001, 70.04)
    travel = router.travel_from(origin, [target])
    geometry = travel.route_geometry_to(0)
    assert geometry is not None
    assert geometry.road[0] != [origin[0], origin[1]]
    assert geometry.road[-1] != [target[0], target[1]]
    assert len(geometry.access) == 2
    assert geometry.access[0][0] == [origin[0], origin[1]]
    assert geometry.access[1][-1] == [target[0], target[1]]
    assert all(abs(point[0] - 10.0) < 0.00001 for point in geometry.road)
    road_only, distance = travel.route_to(0)
    assert road_only == geometry.road
    assert distance == pytest.approx(geometry.distance_km)


def test_far_points_do_not_snap(square):
    router, _ = square
    tr = router.travel_from((12.0, 72.0), [(10.0, 70.0)])
    assert not tr.origin_snapped and tr.times_s == [None]
    assert router.nearest_target([(12.0, 72.0)], [(10.0, 70.0)]) == [(None, None)]


def test_nearest_target_matches_point_to_point(square):
    router, _ = square
    points = [(10.0, 70.02), (9.95, 70.1), (9.9, 70.05)]
    targets = [(10.0, 70.1), (9.9, 70.0)]
    nearest = router.nearest_target(points, targets)
    for p, (ti, t) in zip(points, nearest):
        times = router.travel_from(p, targets).times_s
        assert ti == int(np.nanargmin([math.inf if x is None else x for x in times]))
        assert t == pytest.approx(min(x for x in times if x is not None), rel=1e-4)


def test_demo_graph_excludes_isolated_fragment(demo_files, tmp_path):
    res = build_graph(demo_files["osm"], tmp_path / "demo.npz")
    assert res.main_component_nodes < res.nodes
    router = BuiltinRouter(res.path)
    main = np.load(res.path)["node_main"]
    # A point right on the isolated track must not snap to it; the main network is ~100 km away, so no snap.
    assert router.snap((17.62, 69.63)) is None
    # Every snappable vertex belongs to a piece on the main network.
    assert main[router.p_start[router.v_piece[router._snap_idx]]].all()


def test_missing_file_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        build_graph(tmp_path / "nope.osm", tmp_path / "g.npz")
