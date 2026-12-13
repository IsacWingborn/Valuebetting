#!/usr/bin/env python3
"""Lagstyrkemodell (Dixon-Coles med tidsvikt) byggd på flera säsonger.

Varje lag får en anfalls- och en försvarsstyrka. De skattas med viktad Poisson-
likelihood där nyare matcher väger mer (halveringstid HALF dagar). Målmåttet
blandar riktiga mål med skott på mål (BETA), eftersom skott på mål säger mer om
lagets nivå än enstaka mål. Uppflyttade lag börjar under ligasnittet.
"""
import glob
import json
import math
import os

import numpy as np
from scipy.optimize import minimize

HIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "data", "hist")
P = {"half": 240.0, "beta": 0.5, "ridge": 2.0, "prom": 0.12, "rho": -0.06, "years": 3.0}


# Ligapyramider: (liga ovanför, liga nedanför). Används för att se om ett nytt lag
# kommer uppifrån (nedflyttat, starkare än snittet) eller nedifrån (uppflyttat, svagare).
LADDER = [["E0", "E1", "E2", "E3", "EC"], ["SC0", "SC1", "SC2", "SC3"], ["D1", "D2"], ["I1", "I2"],
          ["SP1", "SP2"], ["F1", "F2"]]


def neighbours(code):
    for lad in LADDER:
        if code in lad:
            i = lad.index(code)
            return (lad[i - 1] if i > 0 else None), (lad[i + 1] if i + 1 < len(lad) else None)
    return None, None


def teams_in(code, season):
    f = os.path.join(HIST, f"{code}_{season}.json")
    if not code or not os.path.exists(f):
        return set()
    j = json.load(open(f, encoding="utf-8"))
    return {r[1] for r in j["matches"]} | {r[2] for r in j["matches"]}


def load(code):
    out = []
    for f in sorted(glob.glob(os.path.join(HIST, f"{code}_*.json"))):
        s = os.path.basename(f)[len(code) + 1:-5]
        j = json.load(open(f, encoding="utf-8"))
        for r in j["matches"]:
            m = dict(zip(j["cols"], r))
            m["season"] = s
            out.append(m)
    out.sort(key=lambda m: m["d"])
    return out


def days(d):
    y, mo, da = map(int, d.split("-"))
    return (np.datetime64(f"{y:04d}-{mo:02d}-{da:02d}") - np.datetime64("2000-01-01")).astype(int)


class League:
    def __init__(self, matches, p=None, code=None):
        self.code = code
        self.p = dict(P, **(p or {}))
        self.M = matches
        self.teams = sorted({m["h"] for m in matches} | {m["a"] for m in matches})
        self.ix = {t: i for i, t in enumerate(self.teams)}
        self.n = len(self.teams)
        self.day = np.array([days(m["d"]) for m in matches])
        self.hi = np.array([self.ix[m["h"]] for m in matches])
        self.ai = np.array([self.ix[m["a"]] for m in matches])
        self.hg = np.array([m["hg"] for m in matches], float)
        self.ag = np.array([m["ag"] for m in matches], float)
        hs = np.array([np.nan if m.get("hst") is None else m["hst"] for m in matches], float)
        as_ = np.array([np.nan if m.get("ast") is None else m["ast"] for m in matches], float)
        ok = ~np.isnan(hs) & ~np.isnan(as_)
        conv = (self.hg[ok].sum() + self.ag[ok].sum()) / max(hs[ok].sum() + as_[ok].sum(), 1)
        b = self.p["beta"]
        self.yh = np.where(ok, (1 - b) * self.hg + b * conv * np.nan_to_num(hs), self.hg)
        self.ya = np.where(ok, (1 - b) * self.ag + b * conv * np.nan_to_num(as_), self.ag)
        self.season = np.array([m["season"] for m in matches])
        self.seasons = sorted(set(self.season))
        self.x0 = None

    def newcomers(self, season):
        """Lag som inte spelade i ligan säsongen före (uppflyttade)."""
        i = self.seasons.index(season)
        if i == 0:
            return set()
        prev = set(self.hi[self.season == self.seasons[i - 1]]) | set(self.ai[self.season == self.seasons[i - 1]])
        now = set(self.hi[self.season == season]) | set(self.ai[self.season == season])
        return now - prev

    def fit(self, upto_day, season):
        p = self.p
        sel = (self.day < upto_day) & (self.day >= upto_day - 365 * p["years"])
        hi, ai, yh, ya = self.hi[sel], self.ai[sel], self.yh[sel], self.ya[sel]
        w = 0.5 ** ((upto_day - self.day[sel]) / p["half"])
        n = self.n
        pa = np.zeros(n)
        pd = np.zeros(n)
        up, down = neighbours(self.code)
        i = self.seasons.index(season)
        prev = self.seasons[i - 1] if i else None
        above, below = (teams_in(up, prev), teams_in(down, prev)) if prev else (set(), set())
        for t in self.newcomers(season):
            name = self.teams[t]
            sign = 1 if name in above else -1 if name in below else -0.5
            pa[t] = sign * p["prom"]
            pd[t] = -sign * p["prom"]
        r = p["ridge"]

        def f(x):
            c, h, A, D = x[0], x[1], x[2:2 + n], x[2 + n:]
            eh = c + h + A[hi] + D[ai]
            ea = c + A[ai] + D[hi]
            lh, la = np.exp(eh), np.exp(ea)
            L = np.sum(w * (lh - yh * eh)) + np.sum(w * (la - ya * ea)) + r * (np.sum((A - pa) ** 2) + np.sum((D - pd) ** 2))
            rh, ra = w * (lh - yh), w * (la - ya)
            g = np.empty_like(x)
            g[0] = rh.sum() + ra.sum()
            g[1] = rh.sum()
            g[2:2 + n] = np.bincount(hi, rh, n) + np.bincount(ai, ra, n) + 2 * r * (A - pa)
            g[2 + n:] = np.bincount(ai, rh, n) + np.bincount(hi, ra, n) + 2 * r * (D - pd)
            return L, g

        x0 = self.x0 if self.x0 is not None else np.concatenate([[0.3, 0.2], pa, pd])
        res = minimize(f, x0, jac=True, method="L-BFGS-B")
        self.x0 = res.x
        return res.x

    def lam(self, x, h, a):
        n = self.n
        c, hv, A, D = x[0], x[1], x[2:2 + n], x[2 + n:]
        return math.exp(c + hv + A[h] + D[a]), math.exp(c + A[a] + D[h])


def matrix(lh, la, rho, n=10):
    i = np.arange(n + 1)
    fac = np.array([math.factorial(k) for k in i], float)
    ph = np.exp(-lh) * lh ** i / fac
    pa = np.exp(-la) * la ** i / fac
    M = np.outer(ph, pa)
    M[0, 0] *= 1 - lh * la * rho
    M[0, 1] *= 1 + lh * rho
    M[1, 0] *= 1 + la * rho
    M[1, 1] *= 1 - rho
    return M / M.sum()


def markets(M):
    s = M.sum()
    i, j = np.indices(M.shape)
    return {"1": M[i > j].sum() / s, "X": M[i == j].sum() / s, "2": M[i < j].sum() / s,
            "O15": M[i + j > 1.5].sum() / s, "O25": M[i + j > 2.5].sum() / s, "O35": M[i + j > 3.5].sum() / s,
            "BT": M[(i > 0) & (j > 0)].sum() / s}


# Hörnor blandas med skott (lagets skott säger mer om hörnor än hörnorna själva).
# Kort skattas som lagets kortbenägenhet och motståndarens förmåga att dra på sig kort.
# Parametrarna valdes i bakåttest på 2024/25 och kontrollerades på 2025/26 och 2026/27.
SIDE = {"corners": {"half": 240.0, "beta": 0.5, "ridge": 4.0, "prom": 0.0, "rho": 0.0, "disp": 1.2},
        "cards": {"half": 240.0, "beta": 0.0, "ridge": 15.0, "prom": 0.0, "rho": 0.0, "disp": 1.05}}
# Kortnivån skiftar mellan säsonger (nya domardirektiv). Den här säsongens faktiska kort jämförs med
# modellens väntade, krympt som om det fanns 120 extra matcher på modellens nivå. Domarjustering
# testades men gjorde modellen sämre (för få matcher per domare och säsong) och används inte.
SEASON_K = 120
DERBY_CARDS = 1.18  # derbyn gav cirka 20 % fler kort än väntat i bakåttestet (233 matcher)


def side_matches(M, kind):
    out = []
    for m in M:
        if kind == "corners":
            if m.get("hc") is None or m.get("ac") is None:
                continue
            out.append(dict(m, hg=m["hc"], ag=m["ac"], hst=m.get("hs"), ast=m.get("as")))
        else:
            if m.get("hy") is None or m.get("ay") is None:
                continue
            out.append(dict(m, hg=m["hy"] + (m.get("hr") or 0), ag=m["ay"] + (m.get("ar") or 0), hst=None, ast=None))
    return out


def fit_latest(M, code, p=None):
    L = League(M, p, code=code)
    today = days(max(m["d"] for m in M)) + 1
    x = L.fit(today, L.seasons[-1])
    n = L.n
    cur = set(L.hi[L.season == L.seasons[-1]]) | set(L.ai[L.season == L.seasons[-1]])
    t = {L.teams[i]: [round(float(x[2 + i]), 4), round(float(x[2 + n + i]), 4)] for i in sorted(cur)}
    return {"c": round(float(x[0]), 4), "h": round(float(x[1]), 4), "t": t}


def latest(code):
    M = load(code)
    if not M:
        return None
    out = {}
    for kind, p in SIDE.items():
        S = side_matches(M, kind)
        if len(S) >= 300 and sum(1 for m in S if m["season"] == S[-1]["season"]) >= 20:
            r = fit_latest(S, code, {k: v for k, v in p.items() if k != "disp"})
            r["disp"] = p["disp"]
            if kind == "cards":
                cur = [m for m in S if m["season"] == S[-1]["season"]]
                exp = [math.exp(r["c"] + r["h"] + r["t"][m["h"]][0] + r["t"][m["a"]][1]) + math.exp(r["c"] + r["t"][m["a"]][0] + r["t"][m["h"]][1])
                       for m in cur if m["h"] in r["t"] and m["a"] in r["t"]]
                act = [m["hg"] + m["ag"] for m in cur if m["h"] in r["t"] and m["a"] in r["t"]]
                if exp:
                    mb = sum(exp) / len(exp)
                    r["season"] = round((sum(act) + SEASON_K * mb) / (sum(exp) + SEASON_K * mb), 4)
            out[kind] = r
    L = League(M, code=code)
    today = days(max(m["d"] for m in M)) + 1
    x = L.fit(today, L.seasons[-1])
    n = L.n
    cur = set(L.hi[L.season == L.seasons[-1]]) | set(L.ai[L.season == L.seasons[-1]])
    t = {L.teams[i]: [round(float(x[2 + i]), 4), round(float(x[2 + n + i]), 4)] for i in sorted(cur)}
    return dict(out, c=round(float(x[0]), 4), h=round(float(x[1]), 4), rho=L.p["rho"], t=t,
                last=M[-1]["d"], n=int(((L.day < today) & (L.day >= today - 365 * L.p["years"])).sum()))


def card_situation():
    """Lagets gula kort relativt ligasnittet per hemma/borta och egen vinstchans minus motståndarens
    (i tiondelar), från alla avslutade säsonger. Underdogs och bortalag får fler kort, ojämna matcher färre."""
    import collections
    T, lg, H = collections.defaultdict(list), collections.defaultdict(list), []
    cur = max((os.path.basename(f)[:-5].split("_")[1] for f in glob.glob(os.path.join(HIST, "*_*.json")) if "-" not in f), default="")
    for f in glob.glob(os.path.join(HIST, "*_*.json")):
        name = os.path.basename(f)[:-5]
        if name.endswith(cur) or name == "index":
            continue
        j = json.load(open(f, encoding="utf-8"))
        L = name.split("_")[0]
        for r in j["matches"]:
            m = dict(zip(j["cols"], r))
            oh, od, oa = m.get("ch") or m.get("ah"), m.get("cd") or m.get("ad"), m.get("ca") or m.get("aa")
            if None in (m.get("hy"), m.get("ay"), oh, od, oa):
                continue
            t = 1 / oh + 1 / od + 1 / oa
            ph, pa = 1 / oh / t, 1 / oa / t
            H += [(L, "h", ph - pa, m["hy"]), (L, "a", pa - ph, m["ay"])]
            lg[L] += [m["hy"], m["ay"]]
    lgm = {k: sum(v) / len(v) for k, v in lg.items() if v}
    for L, v, d, y in H:
        if lgm.get(L):
            T[f"{v}{max(-8, min(8, round(d * 10)))}"].append(y / lgm[L])
    return {k: round(sum(v) / len(v), 3) for k, v in T.items() if len(v) > 200}


def main():
    from fetch_data import EXTRA, MAIN
    out = {"params": P, "side": SIDE, "derby_cards": DERBY_CARDS, "card_situation": card_situation(), "leagues": {}}
    for code in list(MAIN) + list(EXTRA):
        try:
            r = latest(code)
            if r:
                out["leagues"][code] = r
        except Exception as e:  # en trasig liga ska inte stoppa resten
            print("Varning:", code, e)
    import datetime as dt
    out["updated"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = os.path.join(HIST, "..", "ratings.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("Lagstyrka:", len(out["leagues"]), "ligor")


if __name__ == "__main__":
    main()
