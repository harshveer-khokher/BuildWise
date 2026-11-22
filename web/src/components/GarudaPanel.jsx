const SQM_TO_SQYD = 1.196;

const fmt = (v, d = 1) => (v === null || v === undefined ? "—" : Number(v).toFixed(d));

const STATUS_TEXT = {
  no_address: "The drawing's title block gave no plot number and sector, so the authority's layout plan could not be consulted.",
  not_found: "This plot is not among the layout plans Garuda could trace yet.",
  unavailable: "Garuda (the layout-plan service) is not running or not reachable.",
  out_of_coverage: "Garuda covers GMADA Mohali and Chandigarh sectors only.",
};

/** Height of the existing building on this plot, 2016-2023, from satellite (Open Buildings 2.5D Temporal).
 * Display only: the numbers come straight from Garuda; nothing is computed here. */
function HistorySpark({ history }) {
  if (!history || history.length < 2) return null;
  const W = 220, H = 56, pad = 6;
  const hs = history.map((h) => h.height_m || 0);
  const max = Math.max(...hs, 3);
  const x = (i) => pad + (i * (W - 2 * pad)) / (history.length - 1);
  const y = (v) => H - pad - (v / max) * (H - 2 * pad);
  const pts = hs.map((v, i) => `${x(i)},${y(v)}`).join(" ");
  return (
    <figure className="garuda__spark">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Height of the existing building, 2016 to 2023">
        <polyline points={pts} fill="none" stroke="currentColor" strokeWidth="2" />
        {hs.map((v, i) => <circle key={i} cx={x(i)} cy={y(v)} r="2.5" fill="currentColor" />)}
      </svg>
      <figcaption>
        Existing building height {history[0].year}–{history[history.length - 1].year}: {fmt(hs[0])} m → {fmt(hs[hs.length - 1])} m
        (satellite estimate, ±1–2 m)
      </figcaption>
    </figure>
  );
}

/** Site context from Garuda: the authority's own layout plan for this plot, and what stands on it today. */
export default function GarudaPanel({ garuda, model }) {
  if (!garuda) return null;
  if (garuda.status !== "found") {
    return (
      <div className="section-block garuda">
        <h3>Layout-plan cross-check (Garuda)</h3>
        <p className="hint">{STATUS_TEXT[garuda.status] || garuda.message}</p>
        {garuda.status === "unavailable" && (
          <p className="hint">Start it with <code>python -m garuda serve</code> in the Garuda project (port 8100).</p>
        )}
      </div>
    );
  }
  const drawn = model?.plot_area_sqm;
  const zone = garuda.buildable_zone;
  return (
    <div className="section-block garuda">
      <h3>Site context — the authority's layout plan + the site today</h3>
      <p className="hint">
        Matched {model?.jurisdiction?.sector} / plot {model?.jurisdiction?.plot_no} to <strong>{garuda.plot_id}</strong>{" "}
        ({garuda.resolved_as}; plan placement: {garuda.placement_quality}).
      </p>
      <table className="garuda__table">
        <tbody>
          <tr>
            <th scope="row">Category on the plan</th>
            <td>{garuda.category || "not stated"}</td>
          </tr>
          <tr>
            <th scope="row">Plot area — layout plan</th>
            <td>{fmt(garuda.official_area_m2)} m² ({fmt(garuda.official_area_m2 * SQM_TO_SQYD, 0)} sq yd)</td>
          </tr>
          <tr>
            <th scope="row">Plot area — this drawing</th>
            <td>{drawn ? `${fmt(drawn)} m² (${fmt(drawn * SQM_TO_SQYD, 0)} sq yd)` : "not on the drawing"}</td>
          </tr>
          {garuda.plot_dims_m && (
            <tr>
              <th scope="row">Plot size (traced)</th>
              <td>{fmt(garuda.plot_dims_m.width)} m × {fmt(garuda.plot_dims_m.depth)} m</td>
            </tr>
          )}
          <tr>
            <th scope="row">Marked buildable zone</th>
            <td>{zone ? `${fmt(zone.area_m2)} m² (${fmt(zone.width)} × ${fmt(zone.depth)} m)` : "not marked on this plan"}</td>
          </tr>
          <tr>
            <th scope="row">Built on site today</th>
            <td>
              {garuda.covered_area_m2
                ? `${fmt(garuda.covered_area_m2, 0)} m² footprint, ~${garuda.estimated_storeys ?? "?"} ${garuda.estimated_storeys === 1 ? "storey" : "storeys"}`
                : "no building detected"}
            </td>
          </tr>
        </tbody>
      </table>
      <HistorySpark history={garuda.history} />
      <p className="garuda__links">
        {garuda.plan_url && <a href={garuda.plan_url} target="_blank" rel="noopener noreferrer">Official plan PDF ↗</a>}
        {garuda.atlas_url && <a href={garuda.atlas_url} target="_blank" rel="noopener noreferrer">Open in Garuda Atlas ↗</a>}
        {garuda.street_view_url && <a href={garuda.street_view_url} target="_blank" rel="noopener noreferrer">Street View ↗</a>}
      </p>
      <p className="hint">
        Comparisons with the layout plan appear in the findings as <em>ambiguities to resolve</em>, never as violations:
        Garuda traces and places plans automatically, so a mismatch needs a human to confirm which is right.
      </p>
    </div>
  );
}
