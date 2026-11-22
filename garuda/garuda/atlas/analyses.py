"""The seven atlas analyses (planned city vs lived city). Every function returns plain dicts/frames that
export_web.py turns into the JSON the web app reads. All numbers come from deterministic code.

Sample: plots whose plan placement is good or fair (see CLAUDE.md, georeferencing). Heights come from the
Open Buildings 2.5D Temporal layers (4 m effective resolution, ~1-2 m height error), so per-plot yearly heights
are noisy; every analysis works on plot groups / regressions, never on a single plot-year value.
"""
from __future__ import annotations

import json
import logging

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from shapely.ops import unary_union

from .. import analysis as A
from .. import config as C
from .ee_data import ENV_PARQUET, TEMPORAL_PARQUET, YEARS
from .rates import rate_per_m2, rate_per_sqyd
from ..plans.model import MARLA_M2

log = logging.getLogger(__name__)
STOREY = C.STOREY_HEIGHT_M
PANEL_PARQUET = C.PROCESSED / "plot_year_panel.parquet"
PRESENT = 0.25         # building_presence threshold: at 0.5 only 56 % of 2023 footprints count as present; 0.25 -> ~76 %
FLOOR_STEP_M = 2.5     # sustained height gain that counts as "added a floor"
KANAL = 20 * MARLA_M2


# =========================================================================== base tables
def load_plots(sample_only: bool = True) -> gpd.GeoDataFrame:
    p = gpd.read_parquet(C.PLOT_METRICS_PARQUET).reset_index(drop=True)
    p["in_sample"] = p.georef_quality.isin(["good", "fair", "manual"]) & (p.use == "residential")
    p["size_class"] = np.select(
        [p.city.eq("mohali"), p.prescribed_area_m2 < 0.9 * KANAL],
        ["Mohali plot", "Chandigarh marla"], "Chandigarh kanal+")
    p["sector_num"] = p.sector.str.extract(r"(\d+)").astype(float)
    return p[p.in_sample].reset_index(drop=True) if sample_only else p


def build_panel(force: bool = False) -> pd.DataFrame:
    """Plot x year: built area (buildings present that year), area-weighted mean height, storeys."""
    if PANEL_PARQUET.exists() and not force:
        return pd.read_parquet(PANEL_PARQUET)
    plots = load_plots(sample_only=False)
    blds = gpd.read_parquet(C.BUILDINGS_PARQUET, columns=["bld_id", "geometry"])
    hull = plots.geometry.buffer(20).union_all()
    blds = blds[blds.intersects(hull)].reset_index(drop=True)
    pieces, _ = A.join(plots, blds)
    pieces = pieces[pieces.piece_m2 >= 2.0]
    pieces["bld_id"] = blds.bld_id.values[pieces.bi.values]
    yr = pd.read_parquet(TEMPORAL_PARQUET).set_index("bld_id")
    pz = pieces[["pi", "bld_id", "piece_m2"]].join(yr, on="bld_id")
    rows = []
    for y in YEARS:
        pres = (pz[f"p_{y}"].fillna(0) >= PRESENT).astype(float)
        w = pz.piece_m2 * pres
        g = pd.DataFrame({"pi": pz.pi, "w": w, "wh": w * pz[f"h_{y}"].fillna(0)}).groupby("pi").sum()
        g["year"] = y
        rows.append(g)
    panel = pd.concat(rows).reset_index()
    full = pd.MultiIndex.from_product([np.arange(len(plots)), YEARS], names=["pi", "year"])
    panel = panel.set_index(["pi", "year"]).reindex(full, fill_value=0).reset_index()
    panel["built_m2"] = panel.w
    panel["height_m"] = np.where(panel.w > 0, panel.wh / panel.w.replace(0, np.nan), 0.0)
    panel["storeys"] = np.where(panel.w > 0, np.maximum(1, np.round(panel.height_m / STOREY)), 0)
    panel["plot_id"] = plots.plot_id.values[panel.pi.values]
    area = plots.prescribed_area_m2.values[panel.pi.values]
    panel["built_frac"] = panel.built_m2 / area
    panel = panel[["plot_id", "year", "built_m2", "built_frac", "height_m", "storeys"]]
    panel.to_parquet(PANEL_PARQUET)
    log.info("panel: %d plot-years", len(panel))
    return panel


def plot_events(panel: pd.DataFrame) -> pd.DataFrame:
    """Per plot: built in 2016?, year it added a floor (sustained +2.5 m vs 2016), new-build year."""
    w = panel.pivot(index="plot_id", columns="year", values="height_m")
    f = panel.pivot(index="plot_id", columns="year", values="built_frac")
    base = w[2016]
    ev = pd.Series(np.nan, index=w.index)
    for y in YEARS[1:]:
        later = w.loc[:, [c for c in YEARS if c >= y]]
        hit = (w[y] - base >= FLOOR_STEP_M) & (later.min(axis=1) - base >= FLOOR_STEP_M - 1.0) & ev.isna()
        ev[hit] = y
    newb = pd.Series(np.nan, index=w.index)
    for y in YEARS[1:]:
        hit = (f[2016] < 0.1) & (f[y] >= 0.3) & newb.isna()
        newb[hit] = y
    return pd.DataFrame({"built_2016": f[2016] >= 0.2, "floor_added_year": ev, "new_build_year": newb,
                         "h_2016": base, "h_2023": w[2023], "frac_2023": f[2023]})


# =========================================================================== A1 rule change (event study)
def a1_rule_change(plots, panel, ev) -> dict:
    """Two rule changes, two cities. CBR (Urban) 2017 (25-07-2017) let Chandigarh houses go to three storeys /
    70 % (marla); the Punjab rules of 31-08-2021 allowed independent floors up to four storeys in Mohali.
    Event study on houses already built in 2016: plot + year fixed effects, year x Chandigarh interactions
    (2017 = reference: the 2017 layer is mid-2017, before notification), SE clustered by sector; plus a pooled
    DiD for each policy (Chandigarh 2018-21 vs 2016-17; Mohali 2022-23 vs 2018-21)."""
    import statsmodels.api as sm
    keep = ev.index[ev.built_2016 & ev.new_build_year.isna()]
    d = panel[panel.plot_id.isin(keep)].merge(plots[["plot_id", "city", "sector", "size_class"]], on="plot_id")
    d["chd"] = (d.city == "chandigarh").astype(float)
    # two-way within transformation (balanced panel)
    y = d.height_m
    X = pd.DataFrame({f"chd_x_{t}": d.chd * (d.year == t) for t in YEARS if t != 2017})

    def demean(s):
        return s - s.groupby(d.plot_id).transform("mean") - s.groupby(d.year).transform("mean") + s.mean()
    yd = demean(y)
    Xd = X.apply(demean)
    m = sm.OLS(yd, Xd).fit(cov_type="cluster", cov_kwds={"groups": pd.factorize(d.sector)[0]})
    coefs = [{"year": t, "beta": 0.0, "lo": 0.0, "hi": 0.0} if t == 2017 else
             {"year": t, "beta": float(m.params[f"chd_x_{t}"]), "lo": float(m.conf_int().loc[f"chd_x_{t}", 0]),
              "hi": float(m.conf_int().loc[f"chd_x_{t}", 1])} for t in YEARS]
    # pooled DiD (2018-2021, before Punjab's Sept-2021 rules could affect Mohali)
    dd = d[d.year <= 2021].copy()
    dd["post"] = (dd.year >= 2018).astype(float)
    yd2 = dd.height_m - dd.groupby("plot_id").height_m.transform("mean") - dd.groupby("year").height_m.transform("mean") + dd.height_m.mean()
    x = dd.chd * dd.post
    xd = x - x.groupby(dd.plot_id).transform("mean") - x.groupby(dd.year).transform("mean") + x.mean()
    m2 = sm.OLS(yd2, xd.to_frame("did")).fit(cov_type="cluster", cov_kwds={"groups": pd.factorize(dd.sector)[0]})
    # pooled DiD 2: Punjab Building Rules 2021 (notified 31-08-2021; independent floors up to four storeys) in Mohali,
    # Chandigarh as control; pre = 2018-2021, post = 2022-2023. Both cities sit in the same S2 processing cell ('39')
    # with identical inference runs every year, so dataset-version shifts are common to both and absorbed by year FE.
    d3 = d[d.year >= 2018].copy()
    d3["moh"] = 1.0 - d3.chd
    x3 = d3.moh * (d3.year >= 2022)
    y3 = d3.height_m - d3.groupby("plot_id").height_m.transform("mean") - d3.groupby("year").height_m.transform("mean") + d3.height_m.mean()
    x3d = x3 - x3.groupby(d3.plot_id).transform("mean") - x3.groupby(d3.year).transform("mean") + x3.mean()
    m3 = sm.OLS(y3, x3d.to_frame("did")).fit(cov_type="cluster", cov_kwds={"groups": pd.factorize(d3.sector)[0]})
    # raw trajectories and share of houses that added a floor, by group
    traj = d.groupby(["size_class", "year"]).height_m.mean().unstack(0)
    e = ev.loc[keep].join(plots.set_index("plot_id")[["size_class"]])
    share = {g: [float(((grp.floor_added_year <= t)).mean()) for t in YEARS] for g, grp in e.groupby("size_class")}
    return {
        "n_plots": int(len(keep)), "n_sectors": int(d.sector.nunique()),
        "event_study": coefs,
        "did_m": float(m2.params["did"]), "did_lo": float(m2.conf_int().loc["did", 0]), "did_hi": float(m2.conf_int().loc["did", 1]),
        "did_p": float(m2.pvalues["did"]),
        "did2_m": float(m3.params["did"]), "did2_lo": float(m3.conf_int().loc["did", 0]), "did2_hi": float(m3.conf_int().loc["did", 1]),
        "did2_p": float(m3.pvalues["did"]),
        "mohali_minus_chandigarh": [{"year": c["year"], "gap": -c["beta"], "lo": -c["hi"], "hi": -c["lo"]} for c in coefs],
        "policies": [{"date": "2017-07-25", "city": "chandigarh", "label": "Chandigarh Building Rules (Urban) 2017: 3 storeys, 70 % on marla plots"},
                     {"date": "2021-08-31", "city": "mohali", "label": "Punjab UPD Building Rules 2021: independent floors up to 4 storeys"}],
        "trajectories": {g: [round(float(v), 2) for v in traj[g].values] for g in traj.columns},
        "share_added_floor": {g: [round(v, 4) for v in s] for g, s in share.items()},
        "years": YEARS,
        "note": "2.5D heights are 4 m-resolution estimates; effects are group averages, not per-house facts.",
    }


# =========================================================================== A2 capacity / headroom
FAR = {"Chandigarh marla": 2.0, "Chandigarh kanal+": 1.5, "Mohali plot": 2.1}
MAX_H = {"Chandigarh marla": 10.06, "Chandigarh kanal+": 10.67, "Mohali plot": 11.0}


def a2_capacity(plots, panel) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    """Permitted floor area (FAR x plot) minus built floor area (footprint x storeys, 2023).
    Rupee value = headroom x land rate / FAR (the land-equivalent value of the unused right)."""
    p23 = panel[panel.year == 2023].set_index("plot_id")
    d = plots.set_index("plot_id").join(p23[["built_m2", "storeys", "height_m"]])
    d["far"] = d.size_class.map(FAR)
    d["permitted_fa"] = d.far * d.prescribed_area_m2
    d["built_fa"] = d.built_m2.fillna(0) * d.storeys.fillna(0)
    d["headroom_m2"] = d.permitted_fa - d.built_fa
    d["rate_m2"] = [rate_per_m2(c, s) for c, s in zip(d.city, d.sector)]
    d["headroom_value_inr"] = d.headroom_m2.clip(lower=0) * d.rate_m2 / d.far
    d["over_far"] = d.headroom_m2 < -0.05 * d.permitted_fa
    sec = d.groupby(["city", "sector"]).agg(plots=("far", "size"), permitted_fa=("permitted_fa", "sum"), built_fa=("built_fa", "sum"),
                                             headroom_m2=("headroom_m2", lambda s: s.clip(lower=0).sum()),
                                             value_inr=("headroom_value_inr", "sum"), over_far=("over_far", "mean")).reset_index()
    sec["used_pct"] = 100 * sec.built_fa / sec.permitted_fa
    out = {
        "total_headroom_m2": float(d.headroom_m2.clip(lower=0).sum()),
        "total_value_inr": float(d.headroom_value_inr.sum()),
        "plots_over_far_pct": float(100 * d.over_far.mean()),
        "used_pct": float(100 * d.built_fa.sum() / d.permitted_fa.sum()),
        "by_class": {k: {"used_pct": float(100 * g.built_fa.sum() / g.permitted_fa.sum()), "over_far_pct": float(100 * g.over_far.mean()),
                         "plots": int(len(g))} for k, g in d.groupby("size_class")},
        "rates": {"chandigarh": "UT collector rates w.e.f. 01-04-2025", "mohali": "Tehsil Mohali collector rates 2025-26"},
        "method": "headroom = FAR x plot area - footprint x storeys (2023); value = headroom x land rate / FAR",
    }
    return out, d.reset_index(), sec


# =========================================================================== A3 contagion
def neighbours(plots: gpd.GeoDataFrame) -> list[np.ndarray]:
    g = plots.geometry.values
    a, b = shapely.STRtree(g).query(shapely.buffer(g, 0.8), predicate="intersects")
    same = (plots.plan_id.values[a] == plots.plan_id.values[b]) & (a != b)
    nb = [[] for _ in range(len(plots))]
    for i, j in zip(a[same], b[same]):
        nb[i].append(j)
    return [np.array(sorted(set(x)), int) for x in nb]


def a3_contagion(plots, ev, n_perm: int = 200) -> dict:
    """Discrete-time hazard: does a house add a floor in year t more often when its neighbours already did?
    Logit with year fixed effects, plot-size class, log plot area; SE clustered by sector. A placebo shuffles
    neighbours' timelines within the same sector."""
    import statsmodels.api as sm
    p = plots.set_index("plot_id").join(ev, how="inner").reset_index()
    p = p[p.built_2016 & p.new_build_year.isna()].reset_index(drop=True)
    nb = neighbours(p)
    ev_year = p.floor_added_year.values

    def design(ev_y):
        rows = []
        for t in YEARS[2:]:
            at_risk = np.isnan(ev_y) | (ev_y >= t)
            prior = np.array([np.mean(ev_y[n] < t) if len(n) else np.nan for n in nb])
            m = at_risk & ~np.isnan(prior)
            rows.append(pd.DataFrame({"y": (ev_y[m] == t).astype(float), "nb_share": prior[m], "year": t,
                                      "size_class": p.size_class.values[m], "log_area": np.log(p.prescribed_area_m2.values[m]),
                                      "sector": p.sector.values[m]}))
        return pd.concat(rows, ignore_index=True)

    def fit(df):
        X = pd.get_dummies(df[["nb_share", "log_area", "year", "size_class"]].astype({"year": str}), drop_first=True, dtype=float)
        X = sm.add_constant(X)
        return sm.Logit(df.y, X).fit(disp=False, cov_type="cluster", cov_kwds={"groups": pd.factorize(df.sector)[0]})

    df = design(ev_year)
    m = fit(df)
    beta = float(m.params["nb_share"])
    rng = np.random.default_rng(0)
    perm = []
    sec = p.sector.values
    for _ in range(n_perm):
        sh = ev_year.copy()
        for s in np.unique(sec):
            idx = np.nonzero(sec == s)[0]
            sh[idx] = sh[rng.permutation(idx)]
        # keep each plot's own timeline, shuffle only what its neighbours look like
        dfp = design_with_neighbours(ev_year, sh, nb, p)
        try:
            perm.append(float(fit(dfp).params["nb_share"]))
        except Exception:  # noqa: BLE001
            pass
    perm = np.array(perm)
    return {
        "n_plots": int(len(p)), "n_obs": int(len(df)), "beta": beta,
        "odds_ratio_all_neighbours": float(np.exp(beta)), "odds_ratio_half": float(np.exp(beta * 0.5)),
        "ci": [float(np.exp(m.conf_int().loc["nb_share", 0])), float(np.exp(m.conf_int().loc["nb_share", 1]))],
        "p_cluster": float(m.pvalues["nb_share"]),
        "placebo_betas": [round(float(v), 4) for v in perm], "p_placebo": float(np.mean(np.abs(perm) >= abs(beta))) if len(perm) else None,
        "base_rate": float(df.y.mean()),
    }


def design_with_neighbours(own, shuffled, nb, p):
    rows = []
    for t in YEARS[2:]:
        at_risk = np.isnan(own) | (own >= t)
        prior = np.array([np.mean(shuffled[n] < t) if len(n) else np.nan for n in nb])
        m = at_risk & ~np.isnan(prior)
        rows.append(pd.DataFrame({"y": (own[m] == t).astype(float), "nb_share": prior[m], "year": t,
                                  "size_class": p.size_class.values[m], "log_area": np.log(p.prescribed_area_m2.values[m]),
                                  "sector": p.sector.values[m]}))
    return pd.concat(rows, ignore_index=True)


# =========================================================================== A4 risk model
RISK_FEATURES = ["log_area", "is_marla", "is_kanal", "is_mohali", "n_neighbours", "road_dist_m", "major_road_dist_m",
                 "nb_built_frac", "h_2016", "height_gain", "built_2016_frac", "sector_age"]


def risk_features(plots, panel, ev) -> pd.DataFrame:
    roads = gpd.read_file(C.OSM_DIR / "roads.gpkg")
    hw = roads.highway.fillna("")
    minor = roads[~hw.isin(["service", "track", "path"])].geometry.values
    major = roads[hw.isin(["trunk", "primary", "secondary", "tertiary"])].geometry.values
    cen = plots.geometry.representative_point().values
    t1, t2 = shapely.STRtree(minor), shapely.STRtree(major)
    d1 = [shapely.distance(c, minor[t1.nearest(c)]) for c in cen]
    d2 = [shapely.distance(c, major[t2.nearest(c)]) for c in cen]
    nb = neighbours(plots)
    p23 = panel[panel.year == 2023].set_index("plot_id").built_frac
    f23 = p23.reindex(plots.plot_id).values
    e = ev.reindex(plots.plot_id)
    return pd.DataFrame({
        "plot_id": plots.plot_id.values,
        "log_area": np.log(plots.prescribed_area_m2.values),
        "is_marla": (plots.size_class == "Chandigarh marla").astype(float).values,
        "is_kanal": (plots.size_class == "Chandigarh kanal+").astype(float).values,
        "is_mohali": (plots.size_class == "Mohali plot").astype(float).values,
        "n_neighbours": [len(n) for n in nb],
        "road_dist_m": d1, "major_road_dist_m": d2,
        "nb_built_frac": [np.nanmean(f23[n]) if len(n) else np.nan for n in nb],
        "h_2016": e.h_2016.values, "height_gain": (e.h_2023 - e.h_2016).values,
        "built_2016_frac": panel[panel.year == 2016].set_index("plot_id").built_frac.reindex(plots.plot_id).values,
        # Chandigarh Phase I (sectors < 31, 1950s-60s) is older than Phase II/III; Mohali sectors are newer still
        "sector_age": np.where(plots.city == "chandigarh", np.where(plots.sector_num < 31, 3, 2), 1).astype(float),
    })


def a4_risk(plots, panel, ev) -> tuple[dict, pd.DataFrame]:
    """Plot-level violation risk. Target: any 'high' flag (coverage, encroachment or buildable zone).
    Transparent logistic model (per-plot 'why' = coefficient x standardised deviation) and, for comparison,
    gradient boosting; both scored with sector-grouped cross-validation (no leakage between sectors)."""
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    from sklearn.model_selection import GroupKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    F = risk_features(plots, panel, ev)
    y = plots[["flag_coverage", "flag_encroachment", "flag_setbacks"]].eq("high").any(axis=1).astype(int).values
    has_bld = plots.covered_area_m2.fillna(0).values > 0
    X = F[RISK_FEATURES].values[has_bld]
    yy, groups = y[has_bld], plots.sector.values[has_bld]
    lr = make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(max_iter=2000, C=0.5))
    gb = HistGradientBoostingClassifier(max_depth=4, learning_rate=0.06, max_iter=300)
    oof_lr, oof_gb = np.zeros(len(yy)), np.zeros(len(yy))
    for tr, te in GroupKFold(n_splits=5).split(X, yy, groups):
        oof_lr[te] = lr.fit(X[tr], yy[tr]).predict_proba(X[te])[:, 1]
        oof_gb[te] = gb.fit(X[tr], yy[tr]).predict_proba(X[te])[:, 1]
    auc_lr, auc_gb = roc_auc_score(yy, oof_lr), roc_auc_score(yy, oof_gb)
    lr.fit(X, yy)
    imp, sc, clf = lr.steps[0][1], lr.steps[1][1], lr.steps[2][1]
    Z = sc.transform(imp.transform(X))
    contrib = Z * clf.coef_[0]
    risk = lr.predict_proba(X)[:, 1]
    out = F[has_bld].copy()
    out["risk"] = risk
    out["observed_high"] = yy
    for k, f in enumerate(RISK_FEATURES):
        out[f"why_{f}"] = contrib[:, k]
    labels = {"log_area": "plot size", "is_marla": "marla house", "is_kanal": "kanal house", "is_mohali": "Mohali plot",
              "n_neighbours": "number of adjoining plots", "road_dist_m": "distance to nearest road",
              "major_road_dist_m": "distance to a sector road", "nb_built_frac": "how built-up the neighbours are",
              "h_2016": "height in 2016", "height_gain": "height added 2016-23", "built_2016_frac": "plot cover in 2016",
              "sector_age": "sector age"}
    return {
        "n_plots": int(len(yy)), "positive_rate": float(yy.mean()),
        "auc_logistic": float(auc_lr), "auc_boosting": float(auc_gb),
        "coefficients": {labels[f]: float(c) for f, c in zip(RISK_FEATURES, clf.coef_[0])},
        "labels": labels, "cv": "5-fold GroupKFold by sector",
        "target": "any 'high' flag on coverage, encroachment or buildable zone",
    }, out


# =========================================================================== A5 density
def a5_density(plots, panel) -> tuple[dict, pd.DataFrame]:
    """Plotted housing was planned as one family per plot. Today each storey is commonly a separate dwelling
    (independent floors), so estimated dwellings = storeys (2023). Per sector: planned vs estimated dwellings
    per hectare of plotted land."""
    p23 = panel[panel.year == 2023].set_index("plot_id")
    d = plots.set_index("plot_id").join(p23[["storeys"]])
    d["du_planned"] = 1
    d["du_now"] = d.storeys.fillna(0).clip(lower=0)
    sec = d.groupby(["city", "sector"]).agg(plots=("du_planned", "size"), du_planned=("du_planned", "sum"), du_now=("du_now", "sum"),
                                             area_m2=("prescribed_area_m2", "sum")).reset_index()
    sec["planned_per_ha"] = sec.du_planned / (sec.area_m2 / 1e4)
    sec["now_per_ha"] = sec.du_now / (sec.area_m2 / 1e4)
    sec["ratio"] = sec.du_now / sec.du_planned
    return {
        "planned_units": int(d.du_planned.sum()), "estimated_units": int(d.du_now.sum()),
        "ratio": float(d.du_now.sum() / d.du_planned.sum()),
        "assumption": "one dwelling per storey; vacant plots count 0; plans assumed one family per plot",
    }, sec


# =========================================================================== A6 green & heat
def a6_green_heat(plots, panel) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    import statsmodels.formula.api as smf
    env = pd.read_parquet(ENV_PARQUET)
    feats = gpd.read_parquet(C.FEATURES_PARQUET)
    parks = feats[feats.ftype.isin(["park", "green_belt"])]
    d = plots.merge(env, on="plot_id", how="left")
    d = d.merge(panel[panel.year == 2023][["plot_id", "built_frac"]], on="plot_id", how="left")
    # explicit columns: in this module `C` is the config module, which would shadow patsy's C() in a formula
    d["log_area"] = np.log(d.prescribed_area_m2)
    d["is_mohali"] = (d.city == "mohali").astype(float)
    dm = d.dropna(subset=["lst_mean_c", "ndvi_mean", "built_frac"])
    m = smf.ols("lst_mean_c ~ built_frac + ndvi_mean + log_area + is_mohali", data=dm).fit(
        cov_type="cluster", cov_kwds={"groups": pd.factorize(dm.sector)[0]})
    by_class = d.groupby("size_class").agg(lst=("lst_mean_c", "mean"), ndvi=("ndvi_mean", "mean"), plots=("plot_id", "size"))
    park_area = parks.groupby("plan_id").geometry.apply(lambda g: g.area.sum())
    sec = d.groupby(["city", "sector", "plan_id"]).agg(lst=("lst_mean_c", "mean"), ndvi=("ndvi_mean", "mean"), plots=("plot_id", "size"),
                                                       mean_plot_m2=("prescribed_area_m2", "mean")).reset_index()
    sec["park_m2_per_plot"] = sec.plan_id.map(park_area).fillna(0) / sec.plots
    # bivariate class per plot: heat tercile x plot-size tercile
    q_l = d.lst_mean_c.quantile([1 / 3, 2 / 3]).values
    q_a = d.prescribed_area_m2.quantile([1 / 3, 2 / 3]).values
    d["heat_t"] = np.digitize(d.lst_mean_c, q_l)
    d["size_t"] = np.digitize(d.prescribed_area_m2, q_a)
    return {
        "lst_per_10pct_cover": float(m.params["built_frac"] * 0.1), "lst_per_0_1_ndvi": float(m.params["ndvi_mean"] * 0.1),
        "ci_cover": [float(v * 0.1) for v in m.conf_int().loc["built_frac"]],
        "by_class": {k: {"lst": float(v.lst), "ndvi": float(v.ndvi), "plots": int(v.plots)} for k, v in by_class.iterrows()},
        "sources": "Sentinel-2 SR 2023 median NDVI; Landsat 8/9 C2 L2 surface temperature, Apr-Jun 2022-23 median",
    }, d[["plot_id", "lst_mean_c", "ndvi_mean", "heat_t", "size_t"]], sec


# =========================================================================== A7 inequality
def gini(x) -> float:
    x = np.sort(np.asarray(x, float))
    x = x[x >= 0]
    if len(x) == 0 or x.sum() == 0:
        return float("nan")
    n = len(x)
    return float((2 * np.arange(1, n + 1) - n - 1).dot(x) / (n * x.sum()))


def lorenz(x, k: int = 21) -> list[list[float]]:
    x = np.sort(np.asarray(x, float))
    c = np.concatenate([[0], np.cumsum(x)]) / max(x.sum(), 1e-9)
    q = np.linspace(0, 1, k)
    return [[float(a), float(np.interp(a, np.linspace(0, 1, len(c)), c))] for a in q]


def a7_inequality(plots, panel) -> list[dict]:
    p23 = panel[panel.year == 2023].set_index("plot_id")
    d = plots.set_index("plot_id").join(p23[["built_m2", "storeys"]])
    d["floor_area"] = d.built_m2.fillna(0) * d.storeys.fillna(0)
    out = []
    for (city, sector), g in d.groupby(["city", "sector"]):
        if len(g) < 25:
            continue
        mix = g.category.fillna("other").value_counts(normalize=True)
        out.append({"city": city, "sector": sector, "plots": int(len(g)),
                    "gini_plot": gini(g.prescribed_area_m2), "gini_floor": gini(g.floor_area),
                    "lorenz_plot": lorenz(g.prescribed_area_m2), "lorenz_floor": lorenz(g.floor_area),
                    "mix": {k: round(float(v), 3) for k, v in mix.head(6).items()},
                    "mix_entropy": float(-(mix * np.log(mix)).sum()),
                    "median_plot_m2": float(g.prescribed_area_m2.median())})
    return out
