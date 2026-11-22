/* Garuda Atlas: scrollytelling over MapLibre + deck.gl. Each step declares camera, layers, chart, legend. */
(() => {
  const YEARS = [2016, 2017, 2018, 2019, 2020, 2021, 2022, 2023];
  const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}";
  const COL = { plan: [94, 230, 255], added: [255, 154, 60], over: [255, 77, 94], ok: [61, 220, 151], green: [92, 207, 107],
                accent: [255, 209, 102], grey: [154, 167, 180], white: [238, 242, 246] };
  const FLAG = { "high": COL.over, "possible": COL.added, "within limits": COL.ok, "no data": COL.grey };
  const QUAL = { g: COL.ok, f: COL.accent, p: [120, 130, 140], m: COL.plan };
  const cache = {};
  const load = n => (cache[n] ??= fetch(`data/${n}`).then(r => { if (!r.ok) throw new Error(n); return r.json(); }));
  const $ = s => document.querySelector(s);
  const fmt = d3.format(",.0f"), pct = d3.format(".0%"), f1 = d3.format(".1f");
  const crore = v => `₹${fmt(v / 1e7)} crore`;
  const params = new URLSearchParams(location.search);

  // ------------------------------------------------------------------ map + deck
  const map = new maplibregl.Map({
    container: "map", center: [76.75, 30.715], zoom: 11.3, pitch: 0, bearing: 0, antialias: true, attributionControl: false,
    style: { version: 8, sources: { esri: { type: "raster", tiles: [ESRI], tileSize: 256, maxzoom: 19 } },
             layers: [{ id: "esri", type: "raster", source: "esri", paint: { "raster-brightness-max": 0.82, "raster-saturation": -0.3 } }] },
  });
  const overlay = new deck.MapboxOverlay({ interleaved: false, layers: [] });
  map.addControl(overlay);
  map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "top-right");
  let token = 0;               // invalidates running animations when the step changes
  let current = null;
  const setLayers = layers => overlay.setProps({ layers });
  const fly = (o, dur = 3500) => map.flyTo({ duration: dur, essential: true, ...o });

  // ------------------------------------------------------------------ UI helpers
  function chart(title, draw, note = "") {
    const el = $("#chart");
    if (!draw) { el.hidden = true; return; }
    el.hidden = false; $("#chart-title").textContent = title; $("#chart-note").textContent = note;
    draw($("#chart-body"));
  }
  function legend(items) {
    const el = $("#legend");
    if (!items) { el.hidden = true; return; }
    el.hidden = false;
    el.innerHTML = items.map(([c, t]) => `<span><i style="background:rgb(${c.join(",")})"></i>${t}</span>`).join("");
  }
  function card(html) { const el = $("#card"); if (!html) { el.hidden = true; return; } el.hidden = false; el.innerHTML = `<button class="close" aria-label="Close">×</button>${html}`;
    el.querySelector(".close").onclick = () => (el.hidden = true); }
  const yearUI = (show, i = 0) => { $("#year-badge").hidden = !show; $("#year-slider").value = i; $("#year-label").textContent = YEARS[i]; };
  const sleep = ms => new Promise(r => setTimeout(r, ms));

  function animateYears(t, onYear, perYear = 950) {
    let i = 0;
    yearUI(true, 0); onYear(0);
    const tick = async () => {
      while (t === token && i < YEARS.length - 1) {
        await sleep(perYear);
        if (t !== token || userScrubbed) return;
        i += 1; yearUI(true, i); onYear(i);
      }
    };
    tick();
  }
  let userScrubbed = false, scrubHandler = null;
  $("#year-slider").addEventListener("input", e => { userScrubbed = true; const i = +e.target.value; $("#year-label").textContent = YEARS[i]; scrubHandler && scrubHandler(i); });

  // ------------------------------------------------------------------ layer builders
  const plotLayer = (id, data, getColor, opts = {}) => new deck.PolygonLayer({
    id, data, getPolygon: d => d.p, filled: true, stroked: true, getFillColor: d => [...getColor(d), opts.fillA ?? 70],
    getLineColor: d => [...getColor(d), opts.lineA ?? 220], lineWidthMinPixels: opts.lw ?? 1, pickable: !!opts.pickable,
    updateTriggers: opts.triggers || {}, transitions: opts.transitions || {} });

  function buildingsLayer(id, data, yi, { color } = {}) {
    return new deck.SolidPolygonLayer({
      id, data, extruded: true, getPolygon: d => d.p,
      getElevation: d => d.hs[yi], material: { ambient: 0.45, diffuse: 0.6, shininess: 20 },
      getFillColor: d => color ? color(d, yi) : (d.hs[yi] - d.hs[0] >= 2.5 ? COL.added : [225, 230, 236]),
      updateTriggers: { getElevation: yi, getFillColor: yi }, transitions: { getElevation: 600 } });
  }
  // display-only smoothing: heights are noisy year to year; show the running maximum once a building exists
  const prepBuildings = bs => bs.map(b => { let m = 0; const hs = b.h.map(h => (m = h > 0 ? Math.max(m, h) : m)); return { p: b.p, hs }; });

  // ------------------------------------------------------------------ steps
  const steps = [];
  const S = (chapter, o) => steps.push({ chapter, ...o });

  S("Plans", { kicker: "The plans", title: "Every plot started on paper",
    text: "This is the official zoning plan of Mohali's Sector 65. It has no coordinates, so Garuda places it on the map by matching its roads to OpenStreetMap.", dur: 11000,
    async enter(t) {
      const snaps = await load("snap.json"); const ex = await load("explore.json");
      await snapPlan(t, snaps[0], ex);
    } });
  S("Plans", { kicker: "The plans", title: "The same, for Chandigarh",
    text: "Sub-sector 33-A. Each numbered box on the sheet becomes a plot outline on the ground.", dur: 11000,
    async enter(t) { const snaps = await load("snap.json"); const ex = await load("explore.json"); await snapPlan(t, snaps[1] || snaps[0], ex); } });
  S("Plans", { kicker: "The plans", title: "33,411 plots, traced",
    textFn: m => `From 109 published plan sheets. ${fmt(m.sample_plots)} of them are placed well enough to analyse, across ${m.sample_sectors} sectors.`,
    dur: 9000,
    async enter() {
      const ex = await load("explore.json");
      fly({ center: [76.74, 30.71], zoom: 11.6, pitch: 0, bearing: 0 });
      setLayers([plotLayer("all", ex, d => QUAL[d.q] || COL.grey, { fillA: 90, lineA: 160, lw: 0.5 })]);
      legend([[COL.ok, "placed well"], [COL.accent, "placed fairly"], [[120, 130, 140], "placed poorly (not analysed)"]]);
    } });

  // ---- chapter 1: two rule changes
  async function timeMachine(t, city, headline) {
    const [show, a1] = await Promise.all([load(`show_${city}.json`), load("a1.json")]);
    const bs = prepBuildings(show.buildings);
    fly({ center: show.center, zoom: 16.3, pitch: 58, bearing: city === "mohali" ? -28 : 25 }, 4000);
    const outline = plotLayer("plots", show.plots, () => COL.plan, { fillA: 0, lineA: 120, lw: 0.6 });
    const draw = i => setLayers([outline, buildingsLayer("b", bs, i)]);
    scrubHandler = draw; userScrubbed = false;
    legend([[[225, 230, 236], "building"], [COL.added, "added a floor since 2016"]]);
    await sleep(3200); if (t !== token) return;
    animateYears(t, draw);
  }
  S("Two rule changes", { kicker: "Chapter 1 · Two rule changes", title: "Mohali grew up",
    text: "Each building rises to its satellite-measured height, year by year. Orange: gained a floor since 2016.", dur: 13000,
    enter: t => timeMachine(t, "mohali") });
  S("Two rule changes", { kicker: "Chapter 1 · Two rule changes", title: "Chandigarh, much less",
    text: "The same eight years in Chandigarh.", dur: 13000,
    enter: t => timeMachine(t, "chandigarh") });
  S("Two rule changes", { kicker: "Chapter 1 · Two rule changes", title: "Two cities relaxed their rules. One responded.",
    textFn: (m, a1) => `Chandigarh allowed taller houses in July 2017: no measurable change (+${f1(a1.did_m)} m, not significant). Punjab allowed independent floors in Aug 2021: Mohali's houses grew <b>${f1(a1.did2_m)} m</b> more than Chandigarh's (95% CI ${f1(a1.did2_lo)}–${f1(a1.did2_hi)} m).`,
    dur: 12000,
    async enter() {
      const a1 = await load("a1.json");
      fly({ center: [76.74, 30.71], zoom: 11.4, pitch: 0, bearing: 0 });
      const sec = await load("sectors.json");
      setLayers([plotLayer("sec", sec.map(s => ({ ...s, p: s.poly })), s => s.city === "mohali" ? COL.plan : COL.added, { fillA: 40, lineA: 200, lw: 1 })]);
      legend([[COL.plan, "Mohali sectors"], [COL.added, "Chandigarh sectors"]]);
      chart("Did a rule change make houses taller?", el => Charts.eventStudy(el, a1),
        `${fmt(a1.n_plots)} houses that existed in 2016, ${a1.n_sectors} sectors; plot and year fixed effects, 95% CI clustered by sector. Both cities share one satellite processing tile, so dataset changes cancel out. Caveat: 2016 already sits above zero, so the pre-period is not perfectly flat; read the 2022-23 rise against that.`);
    } });
  S("Two rule changes", { kicker: "Chapter 1 · Two rule changes", title: "The 2022 jump",
    text: "Share of houses that had added a floor since 2016. Mohali's line bends upward right after the 2021 rules.", dur: 10000,
    async enter() { const a1 = await load("a1.json"); chart("Houses that added a floor (cumulative)", el => Charts.shareLines(el, a1), "Floor added = sustained height gain of ≥2.5 m over the 2016 level."); } });

  // ---- chapter 2: capacity
  async function ghosts(t, city) {
    const [show, env, a2] = await Promise.all([load(`show_${city}.json`), load("a2_envelope.json"), load("a2.json")]);
    const bs = prepBuildings(show.buildings);
    const e = env.filter(d => d.city === city);
    fly({ center: show.center, zoom: 16.6, pitch: 60, bearing: city === "mohali" ? 35 : -35 }, 4000);
    setLayers([
      buildingsLayer("b", bs, 7, { color: () => [225, 230, 236] }),
      new deck.PolygonLayer({ id: "env", data: e, getPolygon: d => d.p, extruded: true, wireframe: true, getElevation: d => d.hmax,
        getFillColor: d => d.over ? [...COL.over, 90] : [...COL.plan, 28], getLineColor: d => d.over ? [...COL.over, 200] : [...COL.plan, 110],
        material: false }),
    ]);
    legend([[COL.plan, "what the rules still allow"], [COL.over, "already over the limit"], [[225, 230, 236], "what is built (2023)"]]);
  }
  S("Untapped capacity", { kicker: "Chapter 2 · Untapped capacity", title: "The ghost city",
    text: "Translucent boxes show the height each plot may legally reach. Most houses stop well short of them.", dur: 11000, enter: t => ghosts(t, "chandigarh") });
  S("Untapped capacity", { kicker: "Chapter 2 · Untapped capacity", title: "…and some go past it",
    text: "Red plots already carry more floor area than their permitted FAR.", dur: 11000, enter: t => ghosts(t, "mohali") });
  S("Untapped capacity", { kicker: "Chapter 2 · Untapped capacity", title: "Unused building rights",
    textFn: (m, a1, a2) => `Across the analysed plots, houses use <b>${f1(a2.used_pct)}%</b> of the floor area the rules allow. The unused rights are worth about <span class="big">${crore(a2.total_value_inr)}</span> at official collector rates. ${f1(a2.plots_over_far_pct)}% of plots are already over.`,
    dur: 12000,
    async enter() {
      const [a2, sec] = await Promise.all([load("a2.json"), load("sectors.json")]);
      const used = Object.fromEntries(a2.sectors.map(s => [`${s.city}|${s.sector}`, s.used_pct]));
      const ramp = d3.scaleSequential(d3.interpolateYlOrRd).domain([30, 100]);
      fly({ center: [76.74, 30.71], zoom: 11.6, pitch: 0, bearing: 0 });
      setLayers([plotLayer("sec", sec.map(s => ({ ...s, p: s.poly, u: used[`${s.city}|${s.sector}`] })),
        s => s.u == null ? COL.grey : d3.color(ramp(s.u)).rgb().toString().match(/\d+/g).slice(0, 3).map(Number), { fillA: 150, lineA: 230 })]);
      legend([[[255, 255, 178], "≈30% of permitted floor area used"], [[240, 59, 32], "≈100% used"]]);
      chart("Where the unused rights are (top sectors)", el => Charts.valueBars(el, a2), `Value = unused floor area × land collector rate ÷ FAR. ${a2.rates.chandigarh}; ${a2.rates.mohali}.`);
    } });

  // ---- chapter 3: contagion
  S("Neighbours", { kicker: "Chapter 3 · Neighbours", title: "Building up is contagious",
    text: "Watch one block: each plot lights up in the year its house added a floor.", dur: 13000,
    async enter(t) {
      const show = await load("show_mohali.json");
      const blk = show.plots.filter(p => p.b === show.block);
      const all = show.plots;
      const pts = (blk.length ? blk : all).flatMap(b => b.p);
      fly({ center: [d3.mean(pts, p => p[0]), d3.mean(pts, p => p[1])], zoom: 17.2, pitch: 40, bearing: -15 }, 3500);
      const draw = i => setLayers([plotLayer("pl", all, d => d.fy && d.fy <= YEARS[i] ? COL.added : COL.plan,
        { fillA: 120, lineA: 220, lw: 1, triggers: { getFillColor: i, getLineColor: i } })]);
      scrubHandler = draw; userScrubbed = false;
      legend([[COL.added, "house has added a floor"], [COL.plan, "not yet"]]);
      await sleep(3000); if (t !== token) return;
      animateYears(t, draw, 1100);
    } });
  S("Neighbours", { kicker: "Chapter 3 · Neighbours", title: "Not a coincidence",
    textFn: (m, a1, a2, a3) => `A house is <b>${f1(a3.odds_ratio_half)}×</b> as likely to add a floor in a given year when half its adjoining neighbours already have (all neighbours: ${f1(a3.odds_ratio_all_neighbours)}×). Shuffling who the neighbours are makes the effect vanish.`,
    dur: 11000,
    async enter() { const a3 = await load("a3.json"); chart("Neighbour effect vs 200 shuffled neighbourhoods", el => Charts.placebo(el, a3),
      `Discrete-time logit, year effects, plot size; ${fmt(a3.n_plots)} houses, SE clustered by sector; placebo p ${a3.p_placebo === 0 ? `< ${(1 / a3.placebo_betas.length).toFixed(3)} (no shuffle came close)` : `= ${a3.p_placebo}`}.`); } });

  // ---- chapter 4: risk
  async function riskPoints(withQueue) {
    const [pts, a4] = await Promise.all([load("a4_points.json"), load("a4.json")]);
    const ramp = d3.scaleSequential(d3.interpolateInferno).domain([0, d3.quantile(pts.map(p => p.r).sort(d3.ascending), 0.98)]);
    const layers = [new deck.ScatterplotLayer({ id: "risk", data: pts, getPosition: d => d.c, radiusUnits: "meters", getRadius: 9, radiusMinPixels: 1.5,
      getFillColor: d => d3.color(ramp(d.r)).rgb().toString().match(/\d+/g).slice(0, 3).map(Number), pickable: true,
      onClick: ({ object }) => object && whyCard(object, a4) })];
    if (withQueue) layers.push(plotLayer("queue", a4.queue, () => COL.plan, { fillA: 0, lineA: 255, lw: 3, pickable: true }));
    setLayers(layers);
    return { pts, a4 };
  }
  function whyCard(o, a4) {
    const m = d3.max(o.why, w => Math.abs(w[1])) || 1;
    card(`<h4>Plot ${o.n || "–"}, ${o.s}</h4><div class="meta">${o.id}</div>
      <table><tr><td>Modelled risk</td><td>${pct(o.r)}</td></tr><tr><td>Flagged today</td><td>${o.o ? "yes" : "no"}</td></tr></table>
      <p class="meta" style="margin-top:10px">Why the model says so <span style="color:#ff4d5e">↑ raises</span> · <span style="color:#3ddc97">↓ lowers</span> risk</p>
      <div class="bars">${o.why.map(w => `<div><i style="width:${Math.round(70 * Math.abs(w[1]) / m)}px;background:${w[1] > 0 ? "#ff4d5e" : "#3ddc97"}"></i>${w[0]} ${w[1] > 0 ? "↑" : "↓"}</div>`).join("")}</div>
      <p class="meta">A risk score to prioritise inspection, not a finding. Check the drawing in BuildWise before any action.</p>`);
  }
  S("Risk", { kicker: "Chapter 4 · Risk", title: "Where to look first",
    textFn: (m, a1, a2, a3, a4) => `A transparent model learns which plots tend to carry violations from plot size, age, roads and how fast they grew. Tested on sectors it never saw, it ranks plots with an AUC of <b>${a4.auc_logistic.toFixed(2)}</b> (boosted trees: ${a4.auc_boosting.toFixed(2)}; 0.5 = coin toss).`,
    dur: 11000,
    async enter() { const { a4 } = await riskPoints(false); fly({ center: [76.73, 30.705], zoom: 12.4, pitch: 0, bearing: 0 });
      legend([[[0, 0, 4], "low risk"], [[252, 255, 164], "high risk"]]);
      chart("What raises or lowers violation risk", el => Charts.coefBars(el, a4), `Logistic regression on standardised features, 5-fold cross-validation grouped by sector. Target: ${a4.target}.`); } });
  S("Risk", { kicker: "Chapter 4 · Risk", title: "An inspection queue",
    text: "The 50 highest-risk plots, outlined. Click any dot to see why the model ranks it where it does.", dur: 10000,
    async enter() { const { pts, a4 } = await riskPoints(true); const q = a4.queue[0];
      fly({ center: q.c, zoom: 16.5, pitch: 30, bearing: 0 });
      const o = pts.find(p => p.id === q.id); if (o) whyCard(o, a4); chart(null); } });

  // ---- chapter 5: density
  S("Density", { kicker: "Chapter 5 · Density", title: "Planned for one family per plot",
    text: "Each dot is a plot, as the plans imagined it: one household.", dur: 7000,
    async enter(t) { const dots = await load("a5_dots.json"); fly({ center: [76.735, 30.71], zoom: 12.8, pitch: 0, bearing: 0 });
      setLayers([dotsLayer(dots, false)]); legend([[COL.grey, "one planned dwelling"]]); chart(null); } });
  function dotsLayer(dots, now) {
    return new deck.ScatterplotLayer({ id: "dots", data: dots, getPosition: d => [d[0], d[1]], radiusUnits: "meters",
      getRadius: d => now ? 4 + 4 * Math.sqrt(Math.max(d[2], 0)) : 4, getFillColor: d => now ? (d[2] >= 3 ? COL.over : d[2] === 2 ? COL.added : COL.accent) : COL.grey,
      radiusMinPixels: 1, updateTriggers: { getRadius: now, getFillColor: now }, transitions: { getRadius: { duration: 1800 }, getFillColor: 1800 } });
  }
  S("Density", { kicker: "Chapter 5 · Density", title: "Lived at twice that",
    textFn: (m, a1, a2, a3, a4, a5) => `Counting each storey as a dwelling, the same plots now hold about <span class="big">${f1(a5.ratio)}×</span> the households they were planned for. Water, sewers and parking were sized for one.`,
    dur: 11000,
    async enter() { const [dots, a5] = await Promise.all([load("a5_dots.json"), load("a5.json")]);
      setLayers([dotsLayer(dots, false)]); await sleep(400); setLayers([dotsLayer(dots, true)]);
      legend([[COL.accent, "1 dwelling"], [COL.added, "2"], [COL.over, "3+"]]);
      chart("Dwellings per hectare: planned → today", el => Charts.density(el, a5), a5.assumption); } });

  // ---- chapter 6: green & heat (swipe)
  let swipeX = 0.6;
  async function swipeLayers() {
    const [r, parks] = await Promise.all([load("rasters/rasters.json"), load("a6_parks.json").catch(() => [])]);
    const b = r.lst.bounds;
    const w = map.getContainer().clientWidth, h = map.getContainer().clientHeight;
    const lng = map.unproject([swipeX * w, h / 2]).lng;
    const ext = [new deck.ClipExtension()];
    return [
      new deck.BitmapLayer({ id: "lst", image: "data/rasters/lst.png", bounds: b, opacity: 0.75, extensions: ext, clipBounds: [-180, -90, lng, 90] }),
      new deck.BitmapLayer({ id: "ndvi", image: "data/rasters/ndvi.png", bounds: r.ndvi.bounds, opacity: 0.8, extensions: ext, clipBounds: [lng, -90, 180, 90] }),
      new deck.PolygonLayer({ id: "parks", data: parks, getPolygon: d => d, filled: false, stroked: true, getLineColor: [...COL.green, 255], lineWidthMinPixels: 1.5 }),
    ];
  }
  function bindSwipe(t) {
    const el = $("#swipe"), handle = el.querySelector(".handle");
    el.hidden = false; el.style.left = `${swipeX * 100}%`;
    const redraw = async () => { if (t === token) setLayers(await swipeLayers()); };
    let drag = false;
    handle.onpointerdown = e => { drag = true; handle.setPointerCapture(e.pointerId); };
    handle.onpointermove = e => { if (!drag) return; swipeX = Math.min(0.95, Math.max(0.05, e.clientX / window.innerWidth)); el.style.left = `${swipeX * 100}%`; redraw(); };
    handle.onpointerup = () => (drag = false);
    map.on("move", redraw);
    return () => { map.off("move", redraw); el.hidden = true; };
  }
  let unbindSwipe = null;
  S("Green & heat", { kicker: "Chapter 6 · Green & heat", title: "Planned green, measured heat",
    text: "Left of the line: summer surface temperature. Right: tree cover. Green outlines are parks as drawn on the plans. Drag the line.", dur: 12000,
    async enter(t) {
      fly({ center: [76.745, 30.715], zoom: 12.2, pitch: 0, bearing: 0 });
      setLayers(await swipeLayers()); unbindSwipe = bindSwipe(t);
      legend([[[44, 123, 182], "30°C"], [[215, 25, 28], "46°C"], [[0, 68, 27], "dense trees"], [COL.green, "planned parks (outline)"]]);
      chart(null);
      if (params.has("autoplay")) { for (const x of [0.75, 0.35, 0.6]) { await sleep(2500); if (t !== token) return; swipeX = x; $("#swipe").style.left = `${x * 100}%`; setLayers(await swipeLayers()); } }
    },
    exit() { unbindSwipe && unbindSwipe(); unbindSwipe = null; } });
  S("Green & heat", { kicker: "Chapter 6 · Green & heat", title: "Heat follows the trees",
    textFn: (m, a1, a2, a3, a4, a5, a6) => { const k = a6.by_class["Chandigarh kanal+"], mo = a6.by_class["Mohali plot"];
      return `Mohali's plots run <b>${f1(mo.lst - k.lst)}°C</b> hotter in summer than Chandigarh's kanal houses, and have about half the tree cover. Holding everything else equal, each 0.1 more greenery means <b>${f1(-a6.lst_per_0_1_ndvi)}°C</b> cooler; how much of the plot is built over barely matters (${a6.lst_per_10pct_cover.toFixed(2)}°C per 10%).`; },
    dur: 11000,
    async enter() {
      const [pts, a6] = await Promise.all([load("a6_points.json"), load("a6.json")]);
      const bi = [[[232, 232, 232], [172, 228, 228], [90, 200, 200]], [[223, 176, 214], [165, 173, 211], [86, 152, 185]], [[190, 100, 172], [140, 98, 170], [59, 73, 148]]];
      setLayers([new deck.ScatterplotLayer({ id: "bi", data: pts, getPosition: d => [d[0], d[1]], radiusUnits: "meters", getRadius: 8, radiusMinPixels: 1.5,
        getFillColor: d => bi[d[2]][2 - d[3]] })]);
      legend([[[190, 100, 172], "hot, small plot"], [[90, 200, 200], "cool, large plot"], [[59, 73, 148], "hot, large"], [[232, 232, 232], "cool, small"]]);
      chart("Summer surface temperature by plot type", el => Charts.heat(el, a6), a6.sources);
    } });

  // ---- chapter 7: inequality
  S("Inequality", { kicker: "Chapter 7 · Inequality", title: "How unequal is each sector?",
    text: "Each square is a sector's Lorenz curve: grey for plot sizes as planned, orange for floor area as built. The further from the diagonal, the more unequal. Click one to fly there.",
    dur: 12000,
    async enter() {
      const [a7, sec] = await Promise.all([load("a7.json"), load("sectors.json")]);
      const gi = Object.fromEntries(a7.map(s => [`${s.city}|${s.sector}`, s.gini_floor]));
      const ramp = d3.scaleSequential(d3.interpolatePuRd).domain([0.2, 0.7]);
      fly({ center: [76.74, 30.71], zoom: 11.6, pitch: 0, bearing: 0 });
      setLayers([plotLayer("gini", sec.map(s => ({ ...s, p: s.poly, g: gi[`${s.city}|${s.sector}`] })),
        s => s.g == null ? COL.grey : d3.color(ramp(s.g)).rgb().toString().match(/\d+/g).slice(0, 3).map(Number), { fillA: 160, lineA: 230 })]);
      legend([[[241, 238, 246], "more equal"], [[145, 0, 63], "less equal"]]);
      chart("Floor-area inequality by sector (most unequal first)", el => Charts.lorenzGrid(el, a7, s => {
        const hit = sec.find(x => x.city === s.city && x.sector === s.sector); if (hit) fly({ center: hit.c, zoom: 15, pitch: 30 }, 2500); }),
        "Gini of built floor area per plot (orange). Grey: plot sizes as planned.");
    } });

  // ---- explore
  S("Explore", { kicker: "Your turn", title: "Drop a pin",
    html: `<p>Click any plot to see its official size, what is built on it, and every rule it is checked against. Or type a location.</p>
      <div class="explore-box"><input id="ll" placeholder="lat, lon  e.g. 30.7046, 76.7179"></div>
      <a class="btn" href="http://localhost:5173" target="_blank" rel="noopener">Check a drawing in BuildWise ↗</a>`,
    dur: 8000,
    async enter() {
      const ex = await load("explore.json");
      fly({ center: [76.73, 30.705], zoom: 13.2, pitch: 0, bearing: 0 });
      setLayers([plotLayer("flags", ex, d => FLAG[d.f] || COL.grey, { fillA: 90, lineA: 200, lw: 0.5, pickable: true })]);
      legend([[COL.over, "high"], [COL.added, "possible"], [COL.ok, "within limits"], [COL.grey, "no building"]]);
      chart(null);
      const inp = $("#ll");
      if (inp) inp.onkeydown = e => { if (e.key !== "Enter") return; const m = e.target.value.split(/[ ,]+/).map(Number);
        if (m.length >= 2 && !m.some(isNaN)) { fly({ center: [m[1], m[0]], zoom: 18, pitch: 45 }, 2500); lookup(m[0], m[1]); } };
    } });

  async function lookup(lat, lon) {
    try {
      const r = await fetch(`/lookup?lat=${lat}&lon=${lon}`);
      const j = await r.json();
      if (!r.ok) { card(`<h4>No traced plot here</h4><p class="meta">${j.detail || ""}</p>`); return; }
      const lv = l => ({ "high": "lv-high", "possible": "lv-possible", "within limits": "lv-within" }[l] || "lv-nodata");
      card(`<h4>Plot ${j.plot_no || "–"}, ${j.city === "mohali" ? "Mohali" : "Chandigarh"} ${j.sector}</h4>
        <div class="meta">${j.category || "category unknown"} · placement ${j.plan.placement_quality} · ${j.match}</div>
        <table>
          <tr><td>Prescribed plot area</td><td>${fmt(j.prescribed_plot_area_m2)} m²</td></tr>
          <tr><td>Built footprint</td><td>${fmt(j.detected_covered_area_m2)} m² (${j.coverage_pct ?? "–"}%)</td></tr>
          <tr><td>Allowed footprint</td><td>${fmt(j.max_permitted_covered_m2)} m² (${j.permitted_coverage_pct ?? "–"}%)</td></tr>
          <tr><td>Storeys (est.)</td><td>${j.estimated_storeys ?? "–"} / ${j.permitted_storeys ?? "–"} allowed</td></tr>
          <tr><td>Outside plot line</td><td>${j.built_outside_plot_m2 ?? 0} m²</td></tr>
        </table>
        <p style="margin:10px 0 4px">${j.flags.map(f => `<span class="flag ${lv(f.level)}">${f.check}: ${f.level}</span>`).join(" ")}</p>
        <p class="meta">Rule ${j.applicable_rules?.rule_id || "–"} · ${j.applicable_rules?.clause || ""}</p>
        <a href="${j.location.street_view}" target="_blank" rel="noopener">Open Street View ↗</a>`);
    } catch (e) { card(`<h4>Lookup unavailable</h4><p class="meta">Start the API with <code>python -m garuda serve</code>.</p>`); }
  }
  map.on("click", e => { if (current && current.chapter === "Explore") lookup(e.lngLat.lat, e.lngLat.lng); });

  // ------------------------------------------------------------------ opening snap animation
  async function snapPlan(t, snap, ex) {
    const C = snap.corners;
    const cx = d3.mean(C, p => p[0]), cy = d3.mean(C, p => p[1]);
    fly({ center: [cx, cy], zoom: 14.6, pitch: 0, bearing: 0 }, 2500);
    const ang = 28 * Math.PI / 180, k = 1.8, dx = 0.004, dy = 0.002;
    const start = C.map(([x, y]) => { const ux = (x - cx) * k, uy = (y - cy) * k;
      return [cx + dx + ux * Math.cos(ang) - uy * Math.sin(ang), cy + dy + ux * Math.sin(ang) + uy * Math.cos(ang)]; });
    const suffix = snap.plan_id.slice(-6);
    const plots = ex.filter(d => d.id.includes(`-${suffix}`));
    const img = new deck.BitmapLayer({ id: "sheet0", image: snap.image, bounds: start, opacity: 0.95 });
    setLayers([img]); legend([[COL.plan, `${snap.label}: official plan`]]); chart(null);
    await sleep(2600); if (t !== token) return;
    const T0 = performance.now(), D = 2600;
    await new Promise(res => {
      const frame = now => {
        if (t !== token) return res();
        const u = Math.min(1, (now - T0) / D), e = d3.easeCubicInOut(u);
        const b = start.map((p, i) => [p[0] + (C[i][0] - p[0]) * e, p[1] + (C[i][1] - p[1]) * e]);
        setLayers([new deck.BitmapLayer({ id: "sheet", image: snap.image, bounds: b, opacity: 0.95 - 0.35 * e })]);
        u < 1 ? requestAnimationFrame(frame) : res();
      };
      requestAnimationFrame(frame);
    });
    if (t !== token) return;
    let a = 0;
    const T1 = performance.now();
    const fade = now => {
      if (t !== token) return;
      a = Math.min(1, (now - T1) / 1500);
      setLayers([new deck.BitmapLayer({ id: "sheet", image: snap.image, bounds: C, opacity: 0.6 - 0.45 * a }),
                 plotLayer("traced", plots, () => COL.plan, { fillA: Math.round(60 * a), lineA: Math.round(255 * a), lw: 1.2, triggers: { getFillColor: a, getLineColor: a } })]);
      if (a < 1) requestAnimationFrame(fade);
    };
    requestAnimationFrame(fade);
    legend([[COL.plan, `${fmt(plots.length)} plots traced from this sheet`]]);
  }

  // ------------------------------------------------------------------ build DOM + scrollama
  const story = $("#story"), nav = $("#chapters");
  const chapters = [...new Set(steps.map(s => s.chapter))];
  nav.innerHTML = chapters.map(c => `<a href="#ch-${c.replace(/\W+/g, "")}" data-ch="${c}">${c}</a>`).join("");
  steps.forEach((s, i) => {
    const sec = document.createElement("section");
    sec.className = "step"; sec.dataset.i = i;
    if (!steps.slice(0, i).some(x => x.chapter === s.chapter)) sec.id = `ch-${s.chapter.replace(/\W+/g, "")}`;
    sec.innerHTML = `<div class="box"><p class="kicker">${s.kicker}</p><h2>${s.title}</h2><p class="txt">${s.text || ""}</p>${s.html || ""}</div>`;
    story.appendChild(sec);
  });

  let datasets = {};
  async function fillText() {
    try {
      const names = ["meta.json", "a1.json", "a2.json", "a3.json", "a4.json", "a5.json", "a6.json"];
      const got = await Promise.all(names.map(n => load(n).catch(() => null)));
      datasets = Object.fromEntries(names.map((n, i) => [n, got[i]]));
      const [m, a1, a2, a3, a4, a5, a6] = got;
      steps.forEach((s, i) => { if (s.textFn) { try { story.querySelector(`[data-i="${i}"] .txt`).innerHTML = s.textFn(m, a1, a2, a3, a4, a5, a6); } catch (e) {} } });
      if (m) $("#hero-stats").innerHTML = [[fmt(m.buildings), "buildings"], [fmt(m.all_plots), "plots traced from official plans"],
        [fmt(m.sample_plots), "plots analysed"], ["8 years", "of satellite heights, 2016–2023"]].map(([b, s]) => `<div class="stat"><b>${b}</b><span>${s}</span></div>`).join("");
    } catch (e) { console.warn(e); }
  }

  async function activate(i) {
    const s = steps[i];
    if (current === s) return;
    if (current && current.exit) current.exit();
    current = s; token += 1; const t = token;
    scrubHandler = null; userScrubbed = false; yearUI(false); card(null); chart(null); legend(null);
    document.querySelectorAll(".step").forEach(el => el.classList.toggle("is-active", +el.dataset.i === i));
    nav.querySelectorAll("a").forEach(a => a.classList.toggle("active", a.dataset.ch === s.chapter));
    try { await s.enter(t); } catch (e) { console.error("step failed", s.title, e); }
  }
  function intro() {
    current = null; token += 1; card(null); chart(null); yearUI(false);
    load("sectors.json").then(sec => setLayers([plotLayer("sec0", sec.map(s => ({ ...s, p: s.poly })), () => COL.plan, { fillA: 18, lineA: 140, lw: 1 })])).catch(() => {});
    legend(null);
    fly({ center: [76.75, 30.715], zoom: 11.3, pitch: 0, bearing: 0 }, 2000);
    nav.querySelectorAll("a").forEach(a => a.classList.remove("active"));
  }

  map.on("load", () => {
    fillText(); intro();
    const sc = scrollama();
    sc.setup({ step: ".step", offset: 0.6 }).onStepEnter(({ element }) => {
      if (element.id === "hero") intro(); else activate(+element.dataset.i);
    });
    window.addEventListener("resize", sc.resize);
    if (params.has("autoplay")) startAutoplay();
    if (params.has("plot")) openPlot(params.get("plot"));   // deep link, e.g. from a BuildWise report
  });

  async function openPlot(id) {
    const ex = await load("explore.json");
    const hit = ex.find(d => d.id === id);
    const i = steps.findIndex(s => s.chapter === "Explore");
    story.querySelector(`[data-i="${i}"]`).scrollIntoView({ block: "center" });
    await activate(i);
    if (!hit) { card(`<h4>Plot not found</h4><p class="meta">${id}</p>`); return; }
    const lon = d3.mean(hit.p, p => p[0]), lat = d3.mean(hit.p, p => p[1]);
    fly({ center: [lon, lat], zoom: 18.2, pitch: 45 }, 3000);
    setLayers([plotLayer("flags", ex, d => FLAG[d.f] || COL.grey, { fillA: 90, lineA: 200, lw: 0.5, pickable: true }),
               plotLayer("focus", [hit], () => COL.plan, { fillA: 40, lineA: 255, lw: 4 })]);
    lookup(lat, lon);
  }

  // ------------------------------------------------------------------ autoplay (for live demos / screen recording)
  let playing = false;
  async function startAutoplay() {
    playing = true; $("#autoplay").classList.add("on"); $("#autoplay").textContent = "■ Stop";
    document.getElementById("hero").scrollIntoView({ behavior: "smooth" });
    await sleep(4000);
    for (let i = 0; i < steps.length && playing; i++) {
      story.querySelector(`[data-i="${i}"]`).scrollIntoView({ behavior: "smooth", block: "center" });
      await sleep(steps[i].dur || 9000);
    }
    stopAutoplay();
  }
  function stopAutoplay() { playing = false; $("#autoplay").classList.remove("on"); $("#autoplay").textContent = "▶ Autoplay"; }
  $("#autoplay").onclick = () => (playing ? stopAutoplay() : startAutoplay());
})();
