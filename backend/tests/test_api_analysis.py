"""Coverage runs, gaps, what-if, configuration and dispatch."""
import httpx
import pytest

from app.models import CoverageRun
from app.routing.engine import OSRMRouter, RoutingUnavailable


def _new_run(client, auth) -> dict:
    r = client.post("/api/coverage/runs", headers=auth("admin"))
    assert r.status_code == 202, r.text
    # TestClient runs background tasks before returning, so the run is finished here.
    run = client.get(f"/api/coverage/runs/{r.json()['id']}", headers=auth("admin")).json()
    assert run["status"] == "completed", run
    return run


def test_network_status(client, auth):
    s = client.get("/api/network/status", headers=auth("planner")).json()
    assert s["ready"] and s["is_demo"] and s["segments"] > 600 and s["engine"] == "builtin"


def test_coverage_run_and_summary(client, auth):
    run = _new_run(client, auth)
    o = run["summary"]["overall"]
    assert o["total_km"] == pytest.approx(o["green_km"] + o["amber_km"] + o["red_km"] + o["unreachable_km"], abs=0.05)
    assert 0 < o["coverage_pct"] < 100 and o["unreachable_km"] == 0
    names = {d["name"] for d in run["summary"]["by_district"]}
    assert names == {"Demo North", "Demo Central", "Demo South"}
    pcts = [d["coverage_pct"] for d in run["summary"]["by_district"]]
    assert pcts == sorted(pcts)  # worst district first
    assert run["summary"]["qualifying_hospitals"] == 4
    assert client.get("/api/coverage/latest", headers=auth("dispatcher")).json()["id"] == run["id"]


def test_segments_geojson(client, auth):
    fc = client.get("/api/coverage/segments", headers=auth("planner")).json()
    assert fc["type"] == "FeatureCollection" and len(fc["features"]) > 600
    f = fc["features"][0]
    assert f["geometry"]["type"] == "LineString" and len(f["geometry"]["coordinates"]) >= 2
    lon, lat = f["geometry"]["coordinates"][0]
    assert 69 < lon < 72 and 17 < lat < 20  # GeoJSON order is [lon, lat]
    assert {"band", "minutes", "district", "road", "hospital"} <= f["properties"].keys()
    green = [x for x in fc["features"] if x["properties"]["band"] == "green"]
    assert all(x["properties"]["minutes"] <= 30 for x in green)


def test_gaps_are_ranked_red_stretches(client, auth):
    g = client.get("/api/coverage/gaps?limit=5", headers=auth("planner")).json()["gaps"]
    assert 0 < len(g) <= 5 and [x["rank"] for x in g] == list(range(1, len(g) + 1))
    worst = [x["worst_minutes"] for x in g]
    assert worst == sorted(worst, reverse=True) and all(w > 60 for w in worst)
    assert all(x["length_km"] > 0 and len(x["coords"]) >= 2 for x in g)


def test_config_change_affects_next_run(client, auth):
    h = auth("admin")
    cfg = client.get("/api/config", headers=h).json()
    base = client.get("/api/coverage/latest", headers=h).json()["summary"]["overall"]["coverage_pct"]
    new = {k: cfg[k] for k in cfg if k != "updated_at"}
    r = client.put("/api/config", json={**new, "golden_hour_min": 120}, headers=h)
    assert r.status_code == 200
    try:
        widened = _new_run(client, auth)["summary"]["overall"]["coverage_pct"]
        assert widened > base
    finally:
        client.put("/api/config", json=new, headers=h)
    assert client.put("/api/config", json={**new, "green_max_min": 90}, headers=h).status_code == 422
    assert client.put("/api/config", json={**new, "speed_factor": 9}, headers=h).status_code == 422


def test_run_conflict_when_busy(client, auth, db):
    db.add(CoverageRun(status="running", params={}))
    db.commit()
    try:
        assert client.post("/api/coverage/runs", headers=auth("admin")).status_code == 409
    finally:
        db.query(CoverageRun).filter(CoverageRun.status == "running").delete()
        db.commit()


def test_what_if_improves_coverage(client, auth):
    worst = client.get("/api/coverage/gaps?limit=1", headers=auth("planner")).json()["gaps"][0]
    lat, lon = worst["worst_point"]
    r = client.post("/api/coverage/what-if", json={"sites": [{"lat": lat, "lon": lon, "name": "New centre"}]},
                    headers=auth("planner"))
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["proposed"]["overall"]["coverage_pct"] > res["baseline_overall"]["coverage_pct"]
    assert res["improved_km"] > 0 and res["improved_segments"]
    assert res["unusable_sites"] == []
    off = client.post("/api/coverage/what-if", json={"sites": [{"lat": 25.0, "lon": 60.0, "name": "Sea"}]},
                      headers=auth("planner")).json()
    assert off["unusable_sites"] == ["Proposed: Sea"] and off["improved_km"] == 0
    assert client.post("/api/coverage/what-if", json={"sites": []}, headers=auth("planner")).status_code == 422


def test_dispatch_critical_recommends_l1_with_route(client, auth):
    r = client.post("/api/dispatch", json={"lat": 18.55, "lon": 70.10, "severity": "critical"},
                    headers=auth("dispatcher"))
    assert r.status_code == 200, r.text
    d = r.json()
    recs = d["recommendations"]
    assert 1 <= len(recs) <= 3 and all(x["hospital"]["level"] == "L1" for x in recs)
    assert [x["score"] for x in recs] == sorted(x["score"] for x in recs)
    top = recs[0]
    assert top["hospital"]["name"] == "Demo City Trauma Centre"
    assert top["distance_km"] > 30
    geometry = top["route_geometry"]
    assert geometry and len(geometry["road"]) >= 2
    assert isinstance(geometry["access"], list)
    assert top["route"] == geometry["road"]
    # the closest facility is a lower-level hospital, so it is not the recommendation
    assert d["nearest_any"]["hospital"]["name"] == "Arvali Sub-District Hospital"
    assert d["nearest_is_recommended"] is False and d["time_cost_vs_nearest_min"] > 0
    # private hospital is slightly closer but carries the non-designated penalty
    priv = next(x for x in recs if x["hospital"]["name"] == "Demo City Private Hospital")
    assert priv["penalties"] == {"not_scheme_designated": 15.0}
    assert priv["score"] == pytest.approx(priv["eta_min"] + 15.0)


def test_dispatch_gap_offers_stabilise_first(client, auth):
    d = client.post("/api/dispatch", json={"lat": 17.76, "lon": 70.55, "severity": "critical"},
                    headers=auth("admin")).json()
    assert d["golden_hour_gap"] is True
    assert d["recommendations"][0]["eta_min"] > 60
    assert d["stabilise_first"]["hospital"]["name"] == "Fulgaon Health Centre"
    assert d["stabilise_first"]["within_golden_hour"] and d["stabilise_first"]["route"]


def test_dispatch_minor_allows_l3(client, auth):
    d = client.post("/api/dispatch", json={"lat": 19.25, "lon": 70.46, "severity": "minor"},
                    headers=auth("dispatcher")).json()
    assert d["nearest_is_recommended"] and d["recommendations"][0]["hospital"]["level"] == "L3"


def test_dispatch_errors_and_history(client, auth):
    h = auth("dispatcher")
    off = client.post("/api/dispatch", json={"lat": 25.0, "lon": 60.0, "severity": "critical"}, headers=h)
    assert off.status_code == 422 and "too far" in off.json()["detail"]
    assert client.post("/api/dispatch", json={"lat": 18.5, "lon": 70.5, "severity": "urgent"},
                       headers=h).status_code == 422
    hist = client.get("/api/dispatch/history?limit=3", headers=h).json()
    assert len(hist) == 3 and hist[0]["id"] > hist[1]["id"]
    assert "route" not in hist[0]["result"]["recommendations"][0]


# ------------------------------------------------------------------ OSRM client (mocked server)

def _mock_osrm(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.startswith("/table/"):
        n_src = len(request.url.params["sources"].split(";"))
        n_dst = len(request.url.params["destinations"].split(";"))
        return httpx.Response(200, json={"code": "Ok", "durations": [[60.0 * (i + j + 1) if j != 1 else None
                                                                      for j in range(n_dst)] for i in range(n_src)]})
    if path.startswith("/route/"):
        return httpx.Response(200, json={"code": "Ok", "routes": [{"distance": 12345.0, "geometry": {
            "coordinates": [[70.0, 18.0], [70.1, 18.1]]}}]})
    return httpx.Response(404)


def test_osrm_router_parsing():
    r = OSRMRouter("http://osrm.test", transport=httpx.MockTransport(_mock_osrm))
    tr = r.travel_from((18.0, 70.0), [(18.1, 70.1), (18.2, 70.2), (18.3, 70.3)])
    assert tr.times_s == [60.0, None, 180.0]
    coords, km = tr.route_to(0)
    assert coords == [[18.0, 70.0], [18.1, 70.1]] and km == pytest.approx(12.345)
    best = r.nearest_target([(18.0, 70.0), (18.5, 70.5)], [(18.1, 70.1), (18.2, 70.2)])
    assert best == [(0, 60.0), (0, 120.0)]


def test_osrm_errors_raise_routing_unavailable():
    bad = OSRMRouter("http://osrm.test", transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"code": "NoSegment", "message": "Could not find a matching segment"})))
    with pytest.raises(RoutingUnavailable, match="NoSegment"):
        bad.travel_from((0, 0), [(1, 1)])
    down = OSRMRouter("http://osrm.test", transport=httpx.MockTransport(lambda req: httpx.Response(502)))
    with pytest.raises(RoutingUnavailable):
        down.route((0, 0), (1, 1))
