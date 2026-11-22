/* D3 charts for the floating panel. Each function draws into a container and returns nothing. */
const Charts = (() => {
  const C = { plan: "#5ee6ff", added: "#ff9a3c", over: "#ff4d5e", ok: "#3ddc97", green: "#5ccf6b", accent: "#ffd166",
              muted: "#9aa7b4", ink: "#eef2f6", line: "rgba(255,255,255,.14)" };
  const CLASS_COL = { "Mohali plot": C.plan, "Chandigarh marla": C.added, "Chandigarh kanal+": C.accent };

  function frame(el, w = 500, h = 250, m = { t: 14, r: 16, b: 30, l: 44 }) {
    el.innerHTML = "";
    const svg = d3.select(el).append("svg").attr("viewBox", `0 0 ${w} ${h}`);
    const g = svg.append("g").attr("transform", `translate(${m.l},${m.t})`);
    return { svg, g, W: w - m.l - m.r, H: h - m.t - m.b };
  }
  const fmt = d3.format(",.0f");

  function eventStudy(el, a1) {
    const { g, W, H } = frame(el);
    const d = a1.mohali_minus_chandigarh;
    const x = d3.scaleLinear().domain([2016, 2023]).range([0, W]);
    const y = d3.scaleLinear().domain([d3.min(d, v => v.lo) - 0.2, d3.max(d, v => v.hi) + 0.2]).nice().range([H, 0]);
    g.append("g").attr("class", "axis").attr("transform", `translate(0,${H})`).call(d3.axisBottom(x).ticks(8).tickFormat(d3.format("d")));
    g.append("g").attr("class", "axis").call(d3.axisLeft(y).ticks(5).tickFormat(v => `${v > 0 ? "+" : ""}${v.toFixed(1)} m`));
    g.append("line").attr("x1", 0).attr("x2", W).attr("y1", y(0)).attr("y2", y(0)).attr("stroke", C.line);
    // labels on separate rows so they never collide
    const pol = [[2017.56, "Chandigarh relaxes rules (Jul 2017)", C.added, "start", 10], [2021.66, "Punjab relaxes rules, Mohali (Aug 2021)", C.plan, "end", 24]];
    pol.forEach(([t, lab, col, anchor, yy]) => {
      g.append("line").attr("x1", x(t)).attr("x2", x(t)).attr("y1", 0).attr("y2", H).attr("stroke", col).attr("stroke-dasharray", "4 3");
      g.append("text").attr("x", x(t) + (anchor === "end" ? -4 : 4)).attr("y", yy).attr("text-anchor", anchor).attr("fill", col).attr("font-size", 10.5).text(lab);
    });
    g.append("path").datum(d).attr("fill", "rgba(94,230,255,.18)")
      .attr("d", d3.area().x(v => x(v.year)).y0(v => y(v.lo)).y1(v => y(v.hi)));
    const line = g.append("path").datum(d).attr("fill", "none").attr("stroke", C.plan).attr("stroke-width", 2.5)
      .attr("d", d3.line().x(v => x(v.year)).y(v => y(v.gap)));
    const L = line.node().getTotalLength();
    line.attr("stroke-dasharray", `${L} ${L}`).attr("stroke-dashoffset", L).transition().duration(1800).attr("stroke-dashoffset", 0);
    g.selectAll("circle").data(d).join("circle").attr("cx", v => x(v.year)).attr("cy", v => y(v.gap)).attr("r", 3.5).attr("fill", C.plan);
    g.append("text").attr("x", 2).attr("y", H - 6).attr("fill", C.muted).attr("font-size", 10.5)
      .text("Height gap, Mohali minus Chandigarh, vs 2017 (houses built by 2016)");
  }

  function shareLines(el, a1) {
    const { g, W, H } = frame(el);
    const yrs = a1.years, s = a1.share_added_floor;
    const x = d3.scaleLinear().domain([2016, 2023]).range([0, W]);
    const y = d3.scaleLinear().domain([0, d3.max(Object.values(s).flat()) * 1.1]).range([H, 0]);
    g.append("g").attr("class", "axis").attr("transform", `translate(0,${H})`).call(d3.axisBottom(x).ticks(8).tickFormat(d3.format("d")));
    g.append("g").attr("class", "axis").call(d3.axisLeft(y).ticks(5).tickFormat(d3.format(".0%")));
    Object.entries(s).forEach(([k, v], i) => {
      const p = g.append("path").datum(v).attr("fill", "none").attr("stroke", CLASS_COL[k] || C.ink).attr("stroke-width", 2.5)
        .attr("d", d3.line().x((_, j) => x(yrs[j])).y(w => y(w)));
      const L = p.node().getTotalLength();
      p.attr("stroke-dasharray", `${L} ${L}`).attr("stroke-dashoffset", L).transition().delay(i * 250).duration(1400).attr("stroke-dashoffset", 0);
      g.append("text").attr("x", W - 2).attr("y", y(v[v.length - 1]) - 6).attr("text-anchor", "end").attr("fill", CLASS_COL[k]).attr("font-size", 11)
        .text(`${k} ${d3.format(".0%")(v[v.length - 1])}`);
    });
  }

  function valueBars(el, a2) {
    const top = a2.sectors.filter(d => d.value_inr > 0).sort((a, b) => b.value_inr - a.value_inr).slice(0, 12);
    const { g, W, H } = frame(el, 500, 270, { t: 8, r: 150, b: 22, l: 92 });
    const y = d3.scaleBand().domain(top.map(d => `${d.city === "mohali" ? "Mohali" : "Chd"} ${d.sector}`)).range([0, H]).padding(0.25);
    const x = d3.scaleLinear().domain([0, d3.max(top, d => d.value_inr / 1e7)]).range([0, W]);
    g.append("g").attr("class", "axis").call(d3.axisLeft(y).tickSize(0)).select(".domain").remove();
    g.selectAll("rect").data(top).join("rect").attr("y", d => y(`${d.city === "mohali" ? "Mohali" : "Chd"} ${d.sector}`)).attr("height", y.bandwidth())
      .attr("x", 0).attr("width", 0).attr("rx", 3).attr("fill", C.accent).transition().duration(900).attr("width", d => x(d.value_inr / 1e7));
    g.selectAll("text.v").data(top).join("text").attr("class", "v").attr("x", d => x(d.value_inr / 1e7) + 5)
      .attr("y", d => y(`${d.city === "mohali" ? "Mohali" : "Chd"} ${d.sector}`) + y.bandwidth() / 2 + 4).attr("fill", C.ink).attr("font-size", 11)
      .text(d => `₹${fmt(d.value_inr / 1e7)} cr · ${d.used_pct.toFixed(0)}% used`);
  }

  function placebo(el, a3) {
    const { g, W, H } = frame(el);
    const b = a3.placebo_betas;
    const lo = Math.min(d3.min(b), a3.beta) - 0.2, hi = Math.max(d3.max(b), a3.beta) + 0.2;
    const x = d3.scaleLinear().domain([lo, hi]).range([0, W]);
    const bins = d3.bin().domain(x.domain()).thresholds(30)(b);
    const y = d3.scaleLinear().domain([0, d3.max(bins, d => d.length)]).range([H, 0]);
    g.append("g").attr("class", "axis").attr("transform", `translate(0,${H})`).call(d3.axisBottom(x).ticks(6));
    g.selectAll("rect").data(bins).join("rect").attr("x", d => x(d.x0) + 1).attr("width", d => Math.max(0, x(d.x1) - x(d.x0) - 2))
      .attr("y", H).attr("height", 0).attr("fill", "rgba(154,167,180,.55)").transition().duration(800).attr("y", d => y(d.length)).attr("height", d => H - y(d.length));
    g.append("line").attr("x1", x(a3.beta)).attr("x2", x(a3.beta)).attr("y1", 0).attr("y2", H).attr("stroke", C.added).attr("stroke-width", 3);
    g.append("text").attr("x", x(a3.beta) - 6).attr("y", 12).attr("text-anchor", "end").attr("fill", C.added).attr("font-size", 11).text("real neighbours");
    g.append("text").attr("x", 4).attr("y", 12).attr("fill", C.muted).attr("font-size", 11).text("neighbours shuffled within the sector ×200");
  }

  function coefBars(el, a4) {
    const d = Object.entries(a4.coefficients).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
    const { g, W, H } = frame(el, 500, 280, { t: 8, r: 16, b: 22, l: 190 });
    const y = d3.scaleBand().domain(d.map(v => v[0])).range([0, H]).padding(0.25);
    const m = d3.max(d, v => Math.abs(v[1]));
    const x = d3.scaleLinear().domain([-m, m]).range([0, W]);
    g.append("g").attr("class", "axis").call(d3.axisLeft(y).tickSize(0)).select(".domain").remove();
    g.append("line").attr("x1", x(0)).attr("x2", x(0)).attr("y1", 0).attr("y2", H).attr("stroke", C.line);
    g.selectAll("rect").data(d).join("rect").attr("y", v => y(v[0])).attr("height", y.bandwidth()).attr("x", x(0)).attr("width", 0)
      .attr("fill", v => v[1] > 0 ? C.over : C.ok).attr("rx", 3)
      .transition().duration(800).attr("x", v => x(Math.min(0, v[1]))).attr("width", v => Math.abs(x(v[1]) - x(0)));
    g.append("text").attr("x", W).attr("y", H + 18).attr("text-anchor", "end").attr("fill", C.muted).attr("font-size", 10.5).text("← lowers risk · raises risk →");
  }

  function density(el, a5) {
    const top = a5.sectors.filter(d => d.plots >= 40).sort((a, b) => b.now_per_ha - a.now_per_ha).slice(0, 14);
    const { g, W, H } = frame(el, 500, 290, { t: 8, r: 20, b: 28, l: 84 });
    const lab = d => { const t = `${d.city === "mohali" ? "Mohali" : "Chd"} ${d.sector}`; return t.length > 14 ? t.slice(0, 13) + "…" : t; };
    const y = d3.scaleBand().domain(top.map(lab)).range([0, H]).padding(0.5);
    const x = d3.scaleLinear().domain([0, d3.max(top, d => d.now_per_ha) * 1.05]).range([0, W]);
    g.append("g").attr("class", "axis").attr("transform", `translate(0,${H})`).call(d3.axisBottom(x).ticks(5)).append("text")
      .attr("x", W).attr("y", 24).attr("text-anchor", "end").attr("fill", C.muted).text("dwellings per hectare of plots");
    g.append("g").attr("class", "axis").call(d3.axisLeft(y).tickSize(0)).select(".domain").remove();
    const row = g.selectAll("g.r").data(top).join("g").attr("class", "r").attr("transform", d => `translate(0,${y(lab(d)) + y.bandwidth() / 2})`);
    row.append("line").attr("x1", d => x(d.planned_per_ha)).attr("x2", d => x(d.planned_per_ha)).attr("stroke", C.line).attr("stroke-width", 3)
      .transition().duration(1200).attr("x2", d => x(d.now_per_ha));
    row.append("circle").attr("cx", d => x(d.planned_per_ha)).attr("r", 5).attr("fill", C.muted);
    row.append("circle").attr("cx", d => x(d.planned_per_ha)).attr("r", 6).attr("fill", C.added).transition().duration(1200).attr("cx", d => x(d.now_per_ha));
  }

  function heat(el, a6) {
    const d = Object.entries(a6.by_class);
    const { g, W, H } = frame(el, 500, 220, { t: 10, r: 16, b: 26, l: 130 });
    const y = d3.scaleBand().domain(d.map(v => v[0])).range([0, H]).padding(0.3);
    const lo = d3.min(d, v => v[1].lst) - 1.5, hi = d3.max(d, v => v[1].lst) + 0.5;
    const x = d3.scaleLinear().domain([lo, hi]).range([0, W]);
    g.append("g").attr("class", "axis").attr("transform", `translate(0,${H})`).call(d3.axisBottom(x).ticks(5).tickFormat(v => `${v.toFixed(0)}°C`));
    g.append("g").attr("class", "axis").call(d3.axisLeft(y).tickSize(0)).select(".domain").remove();
    g.selectAll("rect").data(d).join("rect").attr("y", v => y(v[0])).attr("height", y.bandwidth()).attr("x", 0).attr("width", 0).attr("rx", 3)
      .attr("fill", v => CLASS_COL[v[0]] || C.ink).transition().duration(900).attr("width", v => x(v[1].lst));
    g.selectAll("text.v").data(d).join("text").attr("class", "v").attr("x", v => x(v[1].lst) + 5).attr("y", v => y(v[0]) + y.bandwidth() / 2 + 4)
      .attr("fill", C.ink).attr("font-size", 11).text(v => `${v[1].lst.toFixed(1)}°C · NDVI ${v[1].ndvi.toFixed(2)}`);
  }

  function lorenzGrid(el, a7, onPick) {
    el.innerHTML = "";
    const list = [...a7].sort((a, b) => b.gini_floor - a.gini_floor).slice(0, 15);
    const wrap = d3.select(el).append("div").style("display", "grid").style("grid-template-columns", "repeat(5, 1fr)").style("gap", "6px");
    list.forEach(s => {
      const cell = wrap.append("div").style("cursor", "pointer").attr("title", `Click to fly to ${s.sector}`).on("click", () => onPick && onPick(s));
      const svg = cell.append("svg").attr("viewBox", "0 0 90 90");
      const x = d3.scaleLinear().range([6, 84]), y = d3.scaleLinear().range([84, 6]);
      svg.append("rect").attr("x", 6).attr("y", 6).attr("width", 78).attr("height", 78).attr("fill", "rgba(255,255,255,.03)").attr("stroke", C.line);
      svg.append("line").attr("x1", 6).attr("y1", 84).attr("x2", 84).attr("y2", 6).attr("stroke", C.line);
      const ln = d3.line().x(p => x(p[0])).y(p => y(p[1]));
      svg.append("path").attr("d", ln(s.lorenz_plot)).attr("fill", "none").attr("stroke", C.muted).attr("stroke-width", 1.5);
      svg.append("path").attr("d", ln(s.lorenz_floor)).attr("fill", "none").attr("stroke", C.added).attr("stroke-width", 2);
      cell.append("div").style("font-size", "10.5px").style("color", C.ink).style("text-align", "center")
        .html(`${s.city === "mohali" ? "Moh" : "Chd"} ${s.sector}<br><span style="color:${C.added}">${s.gini_floor.toFixed(2)}</span>`);
    });
  }

  return { eventStudy, shareLines, valueBars, placebo, coefBars, density, heat, lorenzGrid, CLASS_COL, C };
})();
