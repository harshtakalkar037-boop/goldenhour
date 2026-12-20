"""Routing engines.

Both engines answer the same three questions:
  * travel_from(): travel time from one point to many targets (dispatch),
  * route for a chosen target (geometry + distance),
  * nearest_target(): for many points, the fastest target and its time (coverage).

Times returned are raw (uncalibrated) seconds; the speed factor is applied by the services.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
import numpy as np
from scipy.sparse import coo_matrix, csr_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree

from ..config import get_settings
from .osm_import import haversine_m, project_km

LatLon = tuple[float, float]


class RoutingUnavailable(RuntimeError):
    """The road network is not loaded or the routing service failed."""


class TravelResult(Protocol):
    times_s: list[float | None]
    origin_snapped: bool
    origin_access_km: float

    def route_to(self, i: int) -> tuple[list[list[float]], float | None]: ...


class Router(Protocol):
    kind: str

    def info(self) -> dict: ...
    def travel_from(self, origin: LatLon, targets: list[LatLon], max_s: float | None = None) -> TravelResult: ...
    def nearest_target(self, points: list[LatLon], targets: list[LatLon]) -> list[tuple[int | None, float | None]]: ...


# --------------------------------------------------------------------------- built-in engine

@dataclass
class Snap:
    """A point snapped onto the road: nearest vertex `gi` of road piece `piece`."""
    piece: int
    gi: int
    off_m: float       # distance along the piece from its start node
    access_km: float   # straight-line hop from the original point to the road


@dataclass
class RouteGeometry:
    """Mapped road route with separately represented estimated access connectors."""
    road: list[list[float]]
    access: list[list[list[float]]]
    distance_km: float

    def as_dict(self) -> dict:
        return {"road": self.road, "access": self.access, "distance_km": round(self.distance_km, 2)}


def _dedupe_consecutive(points: list[list[float]]) -> list[list[float]]:
    result: list[list[float]] = []
    for point in points:
        point = [round(float(point[0]), 6), round(float(point[1]), 6)]
        if not result or point != result[-1]:
            result.append(point)
    return result


class _BuiltinTravel:
    def __init__(self, router: "BuiltinRouter", origin: LatLon, osnap: Snap | None, targets: list[LatLon],
                 tsnaps: list[Snap | None], dist: np.ndarray | None, pred: np.ndarray | None):
        self.r, self.origin, self.osnap, self.targets, self.tsnaps = router, origin, osnap, targets, tsnaps
        self.dist, self.pred = dist, pred
        self.origin_snapped = osnap is not None
        self.origin_access_km = osnap.access_km if osnap else float("nan")
        self.times_s: list[float | None] = []
        self._how: list[tuple | None] = []  # how each target is reached, for drawing the route
        for ts in tsnaps:
            best = None
            if osnap is not None and ts is not None and dist is not None:
                for node, t_in, side in router._arrive(ts):
                    if np.isfinite(dist[node]) and (best is None or dist[node] + t_in < best[0]):
                        best = (float(dist[node] + t_in), "graph", node, side)
                direct = router._along(osnap, ts)
                if direct is not None and (best is None or direct < best[0]):
                    best = (direct, "direct", None, None)
            if best is None:
                self.times_s.append(None); self._how.append(None)
            else:
                self.times_s.append(best[0] + router.access_s(osnap.access_km) + router.access_s(ts.access_km))
                self._how.append(best)

    def route_geometry_to(self, i: int) -> RouteGeometry | None:
        """Return mapped road geometry separately from estimated off-road access hops."""
        how, ts = self._how[i], self.tsnaps[i]
        if how is None or self.osnap is None or ts is None:
            return None
        r = self.r
        if how[1] == "direct":
            road = r._vertices_between(self.osnap.gi, ts.gi)
            road_distance_km = abs(ts.off_m - self.osnap.off_m) / 1000.0
        else:
            nodes = [how[2]]
            while True:
                previous = int(self.pred[nodes[-1]])
                if previous < 0 or previous == r.n:
                    break
                nodes.append(previous)
            nodes.reverse()
            first = nodes[0]
            lead = r._vertices_to_node(self.osnap, first)
            middle, middle_distance_m = r.path_geometry(nodes)
            tail = r._vertices_to_node(ts, nodes[-1])[::-1]
            road = lead + middle[1:] + tail[1:]
            road_distance_km = (
                r._dist_to_node(self.osnap, first) + middle_distance_m
                + r._dist_to_node(ts, nodes[-1])
            ) / 1000.0

        road = _dedupe_consecutive(road)
        origin_snap = [float(r.geom_lat[self.osnap.gi]), float(r.geom_lon[self.osnap.gi])]
        target_snap = [float(r.geom_lat[ts.gi]), float(r.geom_lon[ts.gi])]
        access = []
        if self.osnap.access_km > 0.005:
            access.append([[self.origin[0], self.origin[1]], origin_snap])
        if ts.access_km > 0.005:
            access.append([target_snap, [self.targets[i][0], self.targets[i][1]]])
        return RouteGeometry(
            road=road,
            access=access,
            distance_km=road_distance_km + self.osnap.access_km + ts.access_km,
        )

    def route_to(self, i: int) -> tuple[list[list[float]], float | None]:
        """Compatibility wrapper; route coordinates now contain actual road geometry only."""
        geometry = self.route_geometry_to(i)
        if geometry is None:
            return [], None
        return geometry.road, geometry.distance_km


class BuiltinRouter:
    kind = "builtin"

    def __init__(self, graph_path: Path):
        s = get_settings()
        if not graph_path.exists():
            raise RoutingUnavailable("Road network not imported yet. Run: python -m app.cli import-roads ...")
        d = np.load(graph_path, allow_pickle=False)
        self.meta = json.loads(str(d["meta"]))
        self.lat = d["node_lat"]; self.lon = d["node_lon"]
        n = self.n = len(self.lat)
        u, v, t = d["edge_u"], d["edge_v"], d["edge_time"]
        self.edge_len = d["edge_len"]; self.edge_piece = d["edge_piece"]; self.edge_rev = d["edge_rev"]
        self.piece_offsets = d["piece_offsets"]
        self.geom_lat = d["geom_lat"].astype(np.float64); self.geom_lon = d["geom_lon"].astype(np.float64)

        # keep the fastest edge for each (u, v) pair
        order = np.lexsort((t, v, u))
        u_s, v_s = u[order], v[order]
        first = np.ones(len(order), dtype=bool)
        first[1:] = (u_s[1:] != u_s[:-1]) | (v_s[1:] != v_s[:-1])
        keep = order[first]
        self.G = csr_matrix((t[keep], (u[keep], v[keep])), shape=(n, n))
        self.edge_id = csr_matrix((keep + 1, (u[keep], v[keep])), shape=(n, n))
        gt = self.G.T.tocoo()
        self._gt = (gt.row, gt.col, gt.data)
        g = self.G.tocoo()
        self._g = (g.row, g.col, g.data)

        # per-piece attributes: start/end junction, allowed directions, length and travel time
        P = len(self.piece_offsets) - 1
        self.p_start = np.full(P, -1, dtype=np.int64); self.p_end = np.full(P, -1, dtype=np.int64)
        self.p_fwd = np.zeros(P, dtype=bool); self.p_bwd = np.zeros(P, dtype=bool)
        self.p_len = np.zeros(P); self.p_time = np.zeros(P)
        fw = ~self.edge_rev
        pf, pb = self.edge_piece[fw], self.edge_piece[~fw]
        self.p_start[pf] = u[fw]; self.p_end[pf] = v[fw]; self.p_fwd[pf] = True
        self.p_start[pb] = v[~fw]; self.p_end[pb] = u[~fw]; self.p_bwd[pb] = True
        self.p_len[self.edge_piece] = self.edge_len; self.p_time[self.edge_piece] = t

        # vertex -> piece, and distance of each vertex from its piece start
        counts = np.diff(self.piece_offsets)
        self.v_piece = np.repeat(np.arange(P), counts)
        step = np.zeros(len(self.geom_lat))
        step[1:] = haversine_m(self.geom_lat[:-1], self.geom_lon[:-1], self.geom_lat[1:], self.geom_lon[1:])
        step[self.piece_offsets[:-1][counts > 0]] = 0.0
        cum = np.cumsum(step)
        self.v_off = cum - cum[self.piece_offsets[:-1]][self.v_piece]

        main = d["node_main"]
        usable = (self.p_start >= 0) & main[np.clip(self.p_start, 0, None)]
        self._snap_idx = np.nonzero(usable[self.v_piece])[0]
        self.lat0 = float(np.mean(self.geom_lat)) if len(self.geom_lat) else 0.0
        self._tree = cKDTree(project_km(self.geom_lat[self._snap_idx], self.geom_lon[self._snap_idx], self.lat0))
        self.snap_max_km = s.snap_max_km
        self.access_speed = s.access_speed_kmh
        self.mtime = graph_path.stat().st_mtime

    # -- snapping and partial-piece helpers
    def access_s(self, km: float) -> float:
        return km / self.access_speed * 3600.0

    def snap_many(self, pts: list[LatLon]) -> list[Snap | None]:
        if not pts:
            return []
        arr = np.asarray(pts, dtype=np.float64)
        _, j = self._tree.query(project_km(arr[:, 0], arr[:, 1], self.lat0))
        gi = self._snap_idx[np.atleast_1d(j)]
        dist_km = np.atleast_1d(haversine_m(arr[:, 0], arr[:, 1], self.geom_lat[gi], self.geom_lon[gi])) / 1000.0
        return [Snap(piece=int(self.v_piece[g]), gi=int(g), off_m=float(self.v_off[g]), access_km=float(dk))
                if dk <= self.snap_max_km
                else None for g, dk in zip(gi, dist_km)]

    def snap(self, pt: LatLon) -> Snap | None:
        return self.snap_many([pt])[0]

    def _frac_time(self, p: int, metres: float) -> float:
        L = self.p_len[p]
        return float(self.p_time[p] * (metres / L)) if L > 0 else 0.0

    def _leave(self, s: Snap) -> list[tuple[int, float]]:
        """Junctions reachable from the snapped point by driving along its piece: (node, seconds)."""
        p, out = s.piece, []
        if self.p_bwd[p]:
            out.append((int(self.p_start[p]), self._frac_time(p, s.off_m)))
        if self.p_fwd[p]:
            out.append((int(self.p_end[p]), self._frac_time(p, self.p_len[p] - s.off_m)))
        return out

    def _arrive(self, s: Snap) -> list[tuple[int, float, str]]:
        """Junctions from which the snapped point can be reached along its piece: (node, seconds, side)."""
        p, out = s.piece, []
        if self.p_fwd[p]:
            out.append((int(self.p_start[p]), self._frac_time(p, s.off_m), "start"))
        if self.p_bwd[p]:
            out.append((int(self.p_end[p]), self._frac_time(p, self.p_len[p] - s.off_m), "end"))
        return out

    def _along(self, a: Snap, b: Snap) -> float | None:
        """Time from a to b when both lie on the same piece and the direction is allowed."""
        if a.piece != b.piece:
            return None
        p = a.piece
        if b.off_m >= a.off_m and self.p_fwd[p]:
            return self._frac_time(p, b.off_m - a.off_m)
        if b.off_m <= a.off_m and self.p_bwd[p]:
            return self._frac_time(p, a.off_m - b.off_m)
        return None

    def _piece_coords(self, p: int) -> np.ndarray:
        s, e = int(self.piece_offsets[p]), int(self.piece_offsets[p + 1])
        return np.column_stack([self.geom_lat[s:e], self.geom_lon[s:e]])

    def _vertices_between(self, gi_a: int, gi_b: int) -> list[list[float]]:
        step = 1 if gi_b >= gi_a else -1
        idx = np.arange(gi_a, gi_b + step, step)
        return np.column_stack([self.geom_lat[idx], self.geom_lon[idx]]).round(6).tolist()

    def _vertices_to_node(self, s: Snap, node: int) -> list[list[float]]:
        """Geometry from the snapped point to one of its piece's end junctions."""
        p = s.piece
        lo, hi = int(self.piece_offsets[p]), int(self.piece_offsets[p + 1]) - 1
        target = lo if node == self.p_start[p] else hi
        return self._vertices_between(s.gi, target)

    def _dist_to_node(self, s: Snap, node: int) -> float:
        p = s.piece
        return float(s.off_m if node == self.p_start[p] else self.p_len[p] - s.off_m)

    def path_geometry(self, nodes: list[int]) -> tuple[list[list[float]], float]:
        if len(nodes) == 1:
            return [[float(self.lat[nodes[0]]), float(self.lon[nodes[0]])]], 0.0
        coords: list[list[float]] = []
        length = 0.0
        for a, b in zip(nodes[:-1], nodes[1:]):
            eid = int(self.edge_id[a, b]) - 1
            seg = self._piece_coords(int(self.edge_piece[eid]))
            if self.edge_rev[eid]:
                seg = seg[::-1]
            pts = seg.round(6).tolist()
            coords.extend(pts if not coords else pts[1:])
            length += float(self.edge_len[eid])
        return coords, length

    def _with_virtual(self, base: tuple, extra: list[tuple[int, int, float]], k: int):
        rows = np.concatenate([base[0], [e[0] for e in extra]]).astype(np.int64)
        cols = np.concatenate([base[1], [e[1] for e in extra]]).astype(np.int64)
        data = np.concatenate([base[2], [max(e[2], 1e-3) for e in extra]])
        return coo_matrix((data, (rows, cols)), shape=(self.n + k, self.n + k)).tocsr()

    # -- public API
    def info(self) -> dict:
        return {"engine": "builtin", "nodes": int(self.n), "edges": int(self.G.nnz), **{
            k: self.meta.get(k) for k in ("source_file", "built_at", "detail", "segments", "coverage_classes")}}

    def travel_from(self, origin: LatLon, targets: list[LatLon], max_s: float | None = None) -> _BuiltinTravel:
        osnap = self.snap(origin)
        tsnaps = self.snap_many(targets)
        if osnap is None:
            return _BuiltinTravel(self, origin, None, targets, tsnaps, None, None)
        V = self.n  # virtual origin node joined to the junctions reachable from the crash point
        aug = self._with_virtual(self._g, [(V, node, t) for node, t in self._leave(osnap)], 1)
        dist, pred = dijkstra(aug, directed=True, indices=V, return_predecessors=True,
                              limit=np.inf if max_s is None else max_s)
        return _BuiltinTravel(self, origin, osnap, targets, tsnaps, dist, pred)

    def nearest_target(self, points: list[LatLon], targets: list[LatLon]) -> list[tuple[int | None, float | None]]:
        if not points:
            return []
        tsnaps = self.snap_many(targets)
        valid = [(i, s) for i, s in enumerate(tsnaps) if s is not None]
        if not valid:
            return [(None, None)] * len(points)
        k = len(valid)
        # Reverse graph + one virtual node per target, linked to the junctions from which the target can be
        # reached; one multi-source search then gives every junction its fastest target.
        extra = [(self.n + j, node, t + self.access_s(s.access_km))
                 for j, (_, s) in enumerate(valid) for node, t, _ in self._arrive(s)]
        aug = self._with_virtual(self._gt, extra, k)
        dist, _, sources = dijkstra(aug, directed=True, indices=np.arange(self.n, self.n + k),
                                    min_only=True, return_predecessors=True)
        by_piece: dict[int, list[tuple[int, Snap]]] = {}
        for j, (_, s) in enumerate(valid):
            by_piece.setdefault(s.piece, []).append((j, s))
        out: list[tuple[int | None, float | None]] = []
        for ps in self.snap_many(points):
            if ps is None:
                out.append((None, None)); continue
            best: tuple[int, float] | None = None
            for node, t in self._leave(ps):
                if np.isfinite(dist[node]) and sources[node] >= self.n:
                    cand = (int(sources[node]) - self.n, float(dist[node] + t))
                    if best is None or cand[1] < best[1]:
                        best = cand
            for j, ts in by_piece.get(ps.piece, []):
                direct = self._along(ps, ts)
                if direct is not None:
                    direct += self.access_s(ts.access_km)
                    if best is None or direct < best[1]:
                        best = (j, direct)
            if best is None:
                out.append((None, None))
            else:
                out.append((valid[best[0]][0], best[1] + self.access_s(ps.access_km)))
        return out


# --------------------------------------------------------------------------- OSRM engine

class _OSRMTravel:
    def __init__(self, router: "OSRMRouter", origin: LatLon, targets: list[LatLon], times: list[float | None]):
        self.r, self.origin, self.targets = router, origin, targets
        self.times_s = times
        self.origin_snapped = any(t is not None for t in times) or not targets
        self.origin_access_km = 0.0

    def route_geometry_to(self, i: int) -> RouteGeometry:
        road, distance = self.r.route(self.origin, self.targets[i])
        return RouteGeometry(road=road, access=[], distance_km=distance or 0.0)

    def route_to(self, i: int) -> tuple[list[list[float]], float | None]:
        geometry = self.route_geometry_to(i)
        return geometry.road, geometry.distance_km


class OSRMRouter:
    """Client for an OSRM server (osrm-routed). Run it with --max-table-size 1000 or more."""
    kind = "osrm"
    BATCH = 80

    def __init__(self, base_url: str, timeout: float = 30.0, transport: httpx.BaseTransport | None = None):
        self.base = base_url.rstrip("/")
        self.client = httpx.Client(timeout=timeout, transport=transport)

    @staticmethod
    def _coords(pts: list[LatLon]) -> str:
        return ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in pts)

    def _get(self, path: str, params: dict) -> dict:
        try:
            r = self.client.get(f"{self.base}{path}", params=params)
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RoutingUnavailable(f"OSRM request failed: {exc}") from exc
        if data.get("code") != "Ok":
            raise RoutingUnavailable(f"OSRM error: {data.get('code')} {data.get('message', '')}".strip())
        return data

    def info(self) -> dict:
        return {"engine": "osrm", "url": self.base}

    def _table(self, sources: list[LatLon], dests: list[LatLon]) -> list[list[float | None]]:
        pts = sources + dests
        params = {"sources": ";".join(map(str, range(len(sources)))),
                  "destinations": ";".join(map(str, range(len(sources), len(pts)))),
                  "annotations": "duration"}
        data = self._get(f"/table/v1/driving/{self._coords(pts)}", params)
        return [[None if x is None else float(x) for x in row] for row in data["durations"]]

    def travel_from(self, origin: LatLon, targets: list[LatLon], max_s: float | None = None) -> _OSRMTravel:
        times: list[float | None] = []
        for i in range(0, len(targets), self.BATCH):
            times.extend(self._table([origin], targets[i:i + self.BATCH])[0])
        if max_s is not None:
            times = [t if t is not None and t <= max_s else None for t in times]
        return _OSRMTravel(self, origin, targets, times)

    def route(self, a: LatLon, b: LatLon) -> tuple[list[list[float]], float | None]:
        data = self._get(f"/route/v1/driving/{self._coords([a, b])}",
                         {"overview": "full", "geometries": "geojson"})
        r = data["routes"][0]
        return [[c[1], c[0]] for c in r["geometry"]["coordinates"]], r["distance"] / 1000.0

    def nearest_target(self, points: list[LatLon], targets: list[LatLon]) -> list[tuple[int | None, float | None]]:
        best: list[tuple[int | None, float | None]] = [(None, None)] * len(points)
        if not targets:
            return best
        for pi in range(0, len(points), self.BATCH):
            chunk = points[pi:pi + self.BATCH]
            for ti in range(0, len(targets), self.BATCH):
                rows = self._table(chunk, targets[ti:ti + self.BATCH])
                for r, row in enumerate(rows):
                    for c, t in enumerate(row):
                        cur = best[pi + r]
                        if t is not None and (cur[1] is None or t < cur[1]):
                            best[pi + r] = (ti + c, t)
        return best


# --------------------------------------------------------------------------- factory

_lock = threading.Lock()
_cached: BuiltinRouter | OSRMRouter | None = None


def get_router() -> BuiltinRouter | OSRMRouter:
    """Return the configured router, reloading the built-in graph if the file changed."""
    global _cached
    s = get_settings()
    with _lock:
        if s.router == "osrm":
            if not isinstance(_cached, OSRMRouter):
                _cached = OSRMRouter(s.osrm_url, s.osrm_timeout_s)
            return _cached
        path = s.graph_path
        if not path.exists():
            _cached = None
            raise RoutingUnavailable("Road network not imported yet. Run: python -m app.cli import-roads <file>")
        if not isinstance(_cached, BuiltinRouter) or _cached.mtime != path.stat().st_mtime:
            _cached = BuiltinRouter(path)
        return _cached


def reset_router_cache() -> None:
    global _cached
    with _lock:
        _cached = None


def straight_line_km(a: LatLon, b: LatLon) -> float:
    return float(haversine_m(a[0], a[1], b[0], b[1])) / 1000.0


__all__ = ["Router", "BuiltinRouter", "OSRMRouter", "RoutingUnavailable", "RouteGeometry",
           "get_router", "reset_router_cache", "straight_line_km"]
