import { useMemo, useState, type FormEvent } from "react";
import { GeoJSON, Marker, Polyline, Popup } from "react-leaflet";
import { api } from "../api/client";
import type { DispatchCard, DispatchResult, Severity } from "../api/types";
import { boundsOf, ClickHandler, FitBounds, ICONS, MapBase } from "../components/MapBase";
import { ConfidenceBadge, DesignationBadge, ErrorBox, LevelBadge, Notice, PageHeader } from "../components/ui";
import { useAsync } from "../hooks/useAsync";
import { fmtDate, fmtKm, fmtMin, PENALTY_LABEL } from "../format";

const SEVERITIES: { value: Severity; title: string; desc: string }[] = [
  { value: "critical", title: "Critical", desc: "Head injury, major bleeding, unconscious → needs L1 trauma" },
  { value: "serious", title: "Serious", desc: "Fractures, moderate bleeding, conscious → L2 or better" },
  { value: "minor", title: "Minor", desc: "Cuts and bruises, needs checking → any emergency care" },
];

export function DispatchPage() {
  const [lat, setLat] = useState("");
  const [lon, setLon] = useState("");
  const [severity, setSeverity] = useState<Severity>("critical");
  const [result, setResult] = useState<DispatchResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [active, setActive] = useState(0);
  const history = useAsync(() => api.dispatchHistory(10), []);
  const network = useAsync(() => api.segments().catch(() => null), []);

  const point = lat && lon && !isNaN(+lat) && !isNaN(+lon) ? ([+lat, +lon] as [number, number]) : null;

  const initialBounds = useMemo(() => {
    const f = network.data?.features;
    return f?.length ? boundsOf(f.flatMap((x) => x.geometry.coordinates.map(([a, b]) => [b, a] as [number, number]))) : null;
  }, [network.data]);

  const resultBounds = useMemo(() => {
    if (!result) return null;
    const pts: [number, number][] = [[result.crash.lat, result.crash.lon]];
    result.recommendations.forEach((r) => {
      pts.push(...(r.route_geometry?.road ?? r.route ?? []));
      r.route_geometry?.access.forEach((connector) => pts.push(...connector));
    });
    if (result.stabilise_first?.route_geometry) {
      pts.push(...result.stabilise_first.route_geometry.road);
      result.stabilise_first.route_geometry.access.forEach((connector) => pts.push(...connector));
    } else if (result.stabilise_first?.route) {
      pts.push(...result.stabilise_first.route);
    }
    return boundsOf(pts);
  }, [result]);

  async function submit(e?: FormEvent) {
    e?.preventDefault();
    if (!point) return setError("Click the map or enter the crash latitude and longitude.");
    setBusy(true);
    setError(null);
    try {
      const r = await api.dispatch(point[0], point[1], severity);
      setResult(r);
      setActive(0);
      void history.reload();
    } catch (err) {
      setError((err as Error).message);
      setResult(null);
    } finally {
      setBusy(false);
    }
  }

  function pick(la: number, lo: number) {
    setLat(String(la));
    setLon(String(lo));
    setResult(null);
  }

  const top = result?.recommendations[0];

  return (
    <>
      <PageHeader title="Dispatch assistant" subtitle="Find the best hospital for a crash victim: travel time, trauma capability and cashless-scheme designation." />
      <div className="split">
        <div className="map-card">
          <MapBase className="map-tall" crosshair>
            <FitBounds bounds={resultBounds ?? initialBounds} />
            <ClickHandler onClick={pick} />
            {network.data && (
              <GeoJSON data={network.data as unknown as GeoJSON.FeatureCollection} interactive={false}
                style={() => ({ color: "#94a3b8", weight: 3, opacity: 0.6 })} />
            )}
            {result?.recommendations.map((r, i) => i !== active && (r.route_geometry?.road ?? r.route) && (
              <Polyline key={`r${i}`} positions={r.route_geometry?.road ?? r.route!}
                pathOptions={{ color: "#64748b", weight: 4, dashArray: "6 8", opacity: 0.8 }} />
            ))}
            {result?.stabilise_first && (result.stabilise_first.route_geometry?.road ?? result.stabilise_first.route) && (
              <Polyline positions={result.stabilise_first.route_geometry?.road ?? result.stabilise_first.route!}
                pathOptions={{ color: "#0f766e", weight: 5, dashArray: "2 8" }} />
            )}
            {result?.recommendations[active] && (result.recommendations[active].route_geometry?.road ?? result.recommendations[active].route) && (
              <Polyline positions={result.recommendations[active].route_geometry?.road ?? result.recommendations[active].route!}
                pathOptions={{ color: "#b3261e", weight: 6 }} />
            )}
            {/* Dashed lines are approximate access connectors, not mapped roads. */}
            {result?.recommendations.map((r, i) => (r.route_geometry?.access ?? []).map((connector, j) => (
              <Polyline key={`access-${i}-${j}`} positions={connector}
                pathOptions={{ color: i === active ? "#b3261e" : "#64748b", weight: 2, dashArray: "3 7", opacity: 0.65 }} />
            )))}
            {result?.stabilise_first?.route_geometry?.access.map((connector, i) => (
              <Polyline key={`stabilise-access-${i}`} positions={connector}
                pathOptions={{ color: "#0f766e", weight: 2, dashArray: "3 7", opacity: 0.65 }} />
            ))}
            {point && <Marker position={point} icon={ICONS.crash}><Popup>Crash location</Popup></Marker>}
            {result?.recommendations.map((r, i) => (
              <Marker key={r.hospital.id} position={[r.hospital.lat, r.hospital.lon]} icon={ICONS.rank(i + 1)}
                eventHandlers={{ click: () => setActive(i) }}>
                <Popup>{r.hospital.name}<br />{fmtMin(r.eta_min)}</Popup>
              </Marker>
            ))}
          </MapBase>
        </div>

        <aside className="side-card">
          <form className="form" onSubmit={submit}>
            <div className="row">
              <label>Latitude<input value={lat} onChange={(e) => setLat(e.target.value)} inputMode="decimal" placeholder="Click the map" /></label>
              <label>Longitude<input value={lon} onChange={(e) => setLon(e.target.value)} inputMode="decimal" placeholder="Click the map" /></label>
            </div>
            <fieldset className="severity">
              <legend>Severity</legend>
              {SEVERITIES.map((s) => (
                <label key={s.value} className={`sev-option ${severity === s.value ? "checked" : ""}`}>
                  <input type="radio" name="severity" value={s.value} checked={severity === s.value} onChange={() => setSeverity(s.value)} />
                  <span><b>{s.title}</b><span className="muted small">{s.desc}</span></span>
                </label>
              ))}
            </fieldset>
            <button className="btn btn-primary btn-block" disabled={busy}>{busy ? "Finding hospitals…" : "Find best hospital"}</button>
          </form>
          {error && <ErrorBox message={error} />}

          {result && (
            <div className="results">
              {result.golden_hour_gap ? (
                <Notice kind="warn">
                  <b>Golden-hour gap.</b>{" "}
                  {top ? <>The nearest suitable hospital is {fmtMin(top.eta_min)} away, beyond {result.params.golden_hour_min} min.</> : <>No suitable hospital is reachable by road.</>}
                  {result.stabilise_first && <> Consider stabilising first at <b>{result.stabilise_first.hospital.name}</b> ({fmtMin(result.stabilise_first.eta_min)}, dotted green route), then transfer.</>}
                </Notice>
              ) : !result.nearest_is_recommended && top ? (
                <Notice>
                  The nearest facility, <b>{result.nearest_any.hospital.name}</b> ({fmtMin(result.nearest_any.eta_min)}),{" "}
                  {result.nearest_any.meets_severity ? "scores lower after penalties" : `is not equipped for ${result.severity} injuries`}.
                  The recommendation adds {fmtMin(result.time_cost_vs_nearest_min)} but avoids a second transfer.
                </Notice>
              ) : null}
              {result.recommendations.map((r, i) => (
                <ResultCard key={r.hospital.id} card={r} rank={i + 1} active={i === active} onSelect={() => setActive(i)} />
              ))}
              <p className="muted small">
                <b>Map key:</b> solid lines follow mapped roads; dashed links are estimated access connectors to nearby roads, not drivable road segments.
              </p>
              <p className="muted small">
                Score = travel time × {result.params.speed_factor} (calibration) + {result.params.non_designated_penalty_min} min if not
                scheme-designated + {result.params.low_confidence_penalty_min} min if low data confidence. Lowest score ranks first.
              </p>
            </div>
          )}

          <h3 className="section-title">Recent dispatches</h3>
          {history.error && <ErrorBox message={history.error} />}
          <ul className="history">
            {history.data?.map((h) => (
              <li key={h.id}>
                <button className="link-btn" onClick={() => { pick(h.lat, h.lon); setSeverity(h.severity); }}>
                  {fmtDate(h.created_at)} · {h.severity} · {h.result.recommendations[0]?.hospital.name ?? "no hospital"}
                  {h.eta_min !== null ? ` (${fmtMin(h.eta_min)})` : ""}{h.golden_hour_gap ? " · gap" : ""}
                </button>
              </li>
            ))}
            {history.data?.length === 0 && <li className="muted">None yet.</li>}
          </ul>
        </aside>
      </div>
    </>
  );
}

function ResultCard({ card, rank, active, onSelect }: { card: DispatchCard; rank: number; active: boolean; onSelect: () => void }) {
  const h = card.hospital;
  const pens = Object.entries(card.penalties);
  return (
    <div className={`result-card ${active ? "active" : ""}`} onClick={onSelect} role="button" tabIndex={0}
      onKeyDown={(e) => e.key === "Enter" && onSelect()}>
      <div className="result-head">
        <span className={`rank rank-${rank}`}>{rank}</span>
        <div className="result-title">
          <b>{h.name}</b>
          <div className="badges"><LevelBadge level={h.level} /><DesignationBadge value={h.scheme_designated} /><ConfidenceBadge value={h.data_confidence} /></div>
        </div>
        <div className="eta">
          <div className={`eta-value ${card.within_golden_hour ? "" : "text-error"}`}>{fmtMin(card.eta_min)}</div>
          <div className="muted small">{fmtKm(card.distance_km)}</div>
        </div>
      </div>
      <div className="muted small">
        Score {card.score.toFixed(1)}
        {pens.length > 0 && <> (+{pens.map(([k, v]) => `${v} ${PENALTY_LABEL[k] ?? k}`).join(", +")})</>}
        {h.phone && <> · ☎ <a href={`tel:${h.phone}`} onClick={(e) => e.stopPropagation()}>{h.phone}</a></>}
        {h.district && <> · {h.district}</>}
      </div>
    </div>
  );
}
