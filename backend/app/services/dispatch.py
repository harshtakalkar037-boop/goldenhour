"""Dispatch Assistant: rank hospitals for a crash location and severity."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import DispatchLog, Hospital, ScoringConfig
from ..routing.engine import get_router
from .levels import SEVERITY_LEVEL, hospital_level, meets

MAX_SEARCH_S = 4 * 3600  # ignore hospitals more than 4 hours away (raw time)


class DispatchError(ValueError):
    pass


def hospital_brief(h: Hospital) -> dict:
    return {"id": h.id, "name": h.name, "level": hospital_level(h), "district": h.district, "phone": h.phone,
            "address": h.address, "lat": h.lat, "lon": h.lon, "scheme_designated": h.scheme_designated,
            "data_confidence": h.data_confidence}


def score(eta_min: float, h: Hospital, cfg: ScoringConfig) -> tuple[float, dict]:
    pen = {}
    if h.scheme_designated != "yes":
        pen["not_scheme_designated"] = cfg.non_designated_penalty_min
    if h.data_confidence == "low":
        pen["low_data_confidence"] = cfg.low_confidence_penalty_min
    return round(eta_min + sum(pen.values()), 2), pen


def run_dispatch(db: Session, cfg: ScoringConfig, lat: float, lon: float, severity: str,
                 user_id: int | None) -> dict:
    if severity not in SEVERITY_LEVEL:
        raise DispatchError("severity must be critical, serious or minor")
    required = SEVERITY_LEVEL[severity]
    hospitals = [h for h in db.scalars(select(Hospital).where(Hospital.is_active.is_(True)))
                 if hospital_level(h) is not None]
    if not hospitals:
        raise DispatchError("No active hospitals with emergency care in the database")

    router = get_router()
    travel = router.travel_from((lat, lon), [(h.lat, h.lon) for h in hospitals], max_s=MAX_SEARCH_S)
    if not travel.origin_snapped:
        raise DispatchError("The crash location is too far from any road in the imported network")

    options = []
    for i, (h, t) in enumerate(zip(hospitals, travel.times_s)):
        if t is None:
            continue
        eta = round(t / 60.0 * cfg.speed_factor, 1)
        sc, pen = score(eta, h, cfg)
        options.append({"i": i, "h": h, "eta_min": eta, "score": sc, "penalties": pen,
                        "capable": meets(hospital_level(h), required)})
    if not options:
        raise DispatchError("No hospital can be reached by road from this location")

    def card(o: dict, with_route: bool) -> dict:
        out = {"hospital": hospital_brief(o["h"]), "eta_min": o["eta_min"], "score": o["score"],
               "penalties": o["penalties"], "meets_severity": o["capable"],
               "within_golden_hour": o["eta_min"] <= cfg.golden_hour_min}
        if with_route:
            geometry = travel.route_geometry_to(o["i"])
            out["route_geometry"] = geometry.as_dict() if geometry else None
            # Keep the legacy route key road-only; never draw access hops as road.
            out["route"] = geometry.road if geometry else []
            out["distance_km"] = None if geometry is None else round(geometry.distance_km, 1)
        return out

    capable = sorted((o for o in options if o["capable"]), key=lambda o: (o["score"], o["eta_min"]))
    top = [card(o, True) for o in capable[:3]]
    nearest = min(options, key=lambda o: o["eta_min"])
    best = capable[0] if capable else None
    gap = best is None or best["eta_min"] > cfg.golden_hour_min

    stabilise = None
    if gap and nearest["eta_min"] <= cfg.golden_hour_min and (best is None or nearest["h"].id != best["h"].id):
        stabilise = card(nearest, True)

    result = {
        "crash": {"lat": lat, "lon": lon, "access_km": round(travel.origin_access_km, 2)
                  if travel.origin_access_km == travel.origin_access_km else None},
        "severity": severity, "required_level": required,
        "recommendations": top,
        "nearest_any": card(nearest, False),
        "nearest_is_recommended": best is not None and nearest["h"].id == best["h"].id,
        "golden_hour_gap": gap,
        "stabilise_first": stabilise,
        "time_cost_vs_nearest_min": round(best["eta_min"] - nearest["eta_min"], 1) if best else None,
        "params": {"speed_factor": cfg.speed_factor, "golden_hour_min": cfg.golden_hour_min,
                   "non_designated_penalty_min": cfg.non_designated_penalty_min,
                   "low_confidence_penalty_min": cfg.low_confidence_penalty_min},
        "router": router.kind,
    }
    logged = {k: v for k, v in result.items()}
    logged["recommendations"] = [{k: v for k, v in r.items() if k not in {"route", "route_geometry"}} for r in top]
    if stabilise:
        logged["stabilise_first"] = {k: v for k, v in stabilise.items() if k not in {"route", "route_geometry"}}
    entry = DispatchLog(user_id=user_id, lat=lat, lon=lon, severity=severity,
                        recommended_hospital_id=best["h"].id if best else None,
                        eta_min=best["eta_min"] if best else None, golden_hour_gap=gap, result=logged)
    db.add(entry)
    db.commit()
    result["log_id"] = entry.id
    return result
