#!/usr/bin/env python3
"""Bakåttest av sidans modeller på säsongens spelade matcher.

Målmodellen (1X2 och mål) är lagstyrkemodellen i ratings.py, byggd på flera säsonger.
Hörnor och kort använder sidans enklare säsongsmodell.

För varje match används bara matcher som spelades före den (som om modellen
kördes samma dag). Jämförs mot spelbolagens stängningsodds och mot utfallet.
Resultatet sparas i docs/data/backtest.json och visas på sidan.
"""
import collections
import datetime as dt
import json
import math
import os

import numpy as np

import ratings as RT

D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "data")
K_GOALS, K_CORNERS = 4, 40  # samma krympning som sidan använder


DERBIES = {frozenset(p) for p in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "derbies.json"), encoding="utf-8"))}


def mean(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else None


def add(a, b):
    return None if a is None or b is None else a + b


def bl(g, x):  # sidans standard: snitt av mål och xG när xG finns
    return g if x is None else (g + x) / 2


def st(vals, mu, k):
    v = [x for x in vals if x is not None]
    return ((sum(v) + k * mu) / (len(v) + k)) / mu if mu else 1.0


def pmf(l, n=12):
    p = [math.exp(-l)]
    for i in range(1, n + 1):
        p.append(p[-1] * l / i)
    return p


def over(l, line):
    return 1 - sum(pmf(l, 60)[: int(line) + 1])


def predict(prev, H, A):
    mu = {"hg": mean([bl(m["hg"], m["hx"]) for m in prev]), "ag": mean([bl(m["ag"], m["ax"]) for m in prev]),
          "hc": mean([m["hc"] for m in prev]), "ac": mean([m["ac"] for m in prev]),
          "hk": mean([add(m["hy"], m["hr"]) for m in prev]), "ak": mean([add(m["ay"], m["ar"]) for m in prev])}
    hm = [m for m in prev if m["h"] == H]
    am = [m for m in prev if m["a"] == A]
    if len(hm) < 2 or len(am) < 2:
        return None
    lh = mu["hg"] * st([bl(m["hg"], m["hx"]) for m in hm], mu["hg"], K_GOALS) * st([bl(m["hg"], m["hx"]) for m in am], mu["hg"], K_GOALS)
    la = mu["ag"] * st([bl(m["ag"], m["ax"]) for m in am], mu["ag"], K_GOALS) * st([bl(m["ag"], m["ax"]) for m in hm], mu["ag"], K_GOALS)
    a, b = pmf(lh), pmf(la)
    p = [0, 0, 0]
    o25 = 0
    for i in range(13):
        for j in range(13):
            q = a[i] * b[j]
            p[0 if i > j else 1 if i == j else 2] += q
            if i + j > 2.5:
                o25 += q
    s = sum(p)
    out = {"p": [x / s for x in p], "o25": o25}
    if mu["hc"]:
        c = (mu["hc"] * st([m["hc"] for m in hm], mu["hc"], K_CORNERS) * st([m["hc"] for m in am], mu["hc"], K_CORNERS)
             + mu["ac"] * st([m["ac"] for m in am], mu["ac"], K_CORNERS) * st([m["ac"] for m in hm], mu["ac"], K_CORNERS))
        out["c95"] = over(c, 9.5)
        out["c95base"] = mean([None if m["hc"] is None else int(m["hc"] + m["ac"] > 9.5) for m in prev])
    if mu["hk"]:
        k = (mu["hk"] * st([add(m["hy"], m["hr"]) for m in hm], mu["hk"], K_CORNERS) * st([add(m["hy"], m["hr"]) for m in am], mu["hk"], K_CORNERS)
             + mu["ak"] * st([add(m["ay"], m["ar"]) for m in am], mu["ak"], K_CORNERS) * st([add(m["ay"], m["ar"]) for m in hm], mu["ak"], K_CORNERS))
        out["k35"] = over(k, 3.5)
        out["k35base"] = mean([None if m["hy"] is None else int(add(m["hy"], m["hr"]) + add(m["ay"], m["ar"]) > 3.5) for m in prev])
    return out


def power(odds):
    lo, hi = 0.5, 2.0
    for _ in range(60):
        k = (lo + hi) / 2
        if sum((1 / o) ** k for o in odds) > 1:
            lo = k
        else:
            hi = k
    q = [(1 / o) ** k for o in odds]
    t = sum(q)
    return [x / t for x in q]


def goal_model(codes):
    """Veckovis framåttest: modellen tränas på allt före veckan och förutspår veckans matcher."""
    res = {}
    for code in codes:
        M = RT.load(code)
        if not M:
            continue
        L = RT.League(M, code=code)
        s = L.seasons[-1]
        idx = np.where(L.season == s)[0]
        wk = (L.day[idx] - 3) // 7
        for w in np.unique(wk):
            start = int(w * 7 + 3)
            x = L.fit(start, s)
            for k in idx[wk == w]:
                m = M[k]
                lh, la = L.lam(x, L.hi[k], L.ai[k])
                mk = RT.markets(RT.matrix(lh, la, L.p["rho"]))
                res[(code, m["d"], m["h"], m["a"])] = {"p": [mk["1"], mk["X"], mk["2"]], "o25": mk["O25"]}
    return res


def nb_over(mu, line, disp):
    """Chans för över linan med negativ binomial (varians = disp × medel)."""
    if disp <= 1:
        return over(mu, line)
    r = mu / (disp - 1)
    q = r / (r + mu)
    p = q ** r
    s = 0.0
    for k in range(int(line) + 1):
        s += p
        p *= (k + r) / (k + 1) * (1 - q)
    return 1 - s


def side_model(codes):
    """Samma veckovisa framåttest för hörnor och kort med lagstyrkemodellen."""
    res = {}
    for code in codes:
        M = RT.load(code)
        for kind, par in RT.SIDE.items():
            S = RT.side_matches(M, kind)
            if len(S) < 300:
                continue
            L = RT.League(S, {k: v for k, v in par.items() if k != "disp"}, code=code)
            s = L.seasons[-1]
            idx = np.where(L.season == s)[0]
            wk = (L.day[idx] - 3) // 7
            for w in np.unique(wk):
                x = L.fit(int(w * 7 + 3), s)
                for k in idx[wk == w]:
                    m = S[k]
                    lh, la = L.lam(x, L.hi[k], L.ai[k])
                    res.setdefault((code, m["d"], m["h"], m["a"]), {})[kind] = (lh + la, par["disp"])
    return res


def main():
    idx = json.load(open(os.path.join(D, "index.json"), encoding="utf-8"))
    G = goal_model([x["code"] for x in idx["leagues"]])
    SD = side_model([x["code"] for x in idx["leagues"]])
    rows = []
    for x in idx["leagues"]:
        j = json.load(open(os.path.join(D, x["code"] + ".json"), encoding="utf-8"))
        M = sorted((dict(zip(j["cols"], r)) for r in j["matches"]), key=lambda m: m["d"])
        for i, m in enumerate(M):
            prev = [p for p in M[:i] if p["d"] < m["d"]]
            if len(prev) < 30 or None in (m["oh"], m["od"], m["oa"]):
                continue
            pr = predict(prev, m["h"], m["a"])
            g = G.get((x["code"], m["d"], m["h"], m["a"]))
            if not pr or not g:
                continue
            pr.update(g)
            sd = SD.get((x["code"], m["d"], m["h"], m["a"]), {})
            if "corners" in sd and "c95" in pr:
                pr["c95"] = nb_over(sd["corners"][0], 9.5, sd["corners"][1])
            if "cards" in sd and "k35" in pr:
                mu = sd["cards"][0] * (RT.DERBY_CARDS if frozenset((m["h"], m["a"])) in DERBIES else 1)
                pr["k35"] = nb_over(mu, 3.5, sd["cards"][1])
            rows.append({"pr": pr, "mk": power([m["oh"], m["od"], m["oa"]]),
                         "odds": [m["oh"], m["od"], m["oa"]], "res": 0 if m["hg"] > m["ag"] else 1 if m["hg"] == m["ag"] else 2,
                         "goals": m["hg"] + m["ag"], "oo": m["oo"], "ou": m["ou"],
                         "corn": add(m["hc"], m["ac"]), "cards": add(add(m["hy"], m["hr"]), add(m["ay"], m["ar"]))})
    if not rows:
        return
    n = len(rows)
    ll = lambda f: sum(-math.log(max(f(r)[r["res"]], 1e-9)) for r in rows) / n
    out = {"updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "matches": n,
           "ll_uniform": round(math.log(3), 4), "ll_market": round(ll(lambda r: r["mk"]), 4),
           "ll_model": round(ll(lambda r: r["pr"]["p"]), 4)}
    hits = lambda f: sum(max(range(3), key=lambda i: f(r)[i]) == r["res"] for r in rows) / n
    out["hit_market"], out["hit_model"] = round(hits(lambda r: r["mk"]), 3), round(hits(lambda r: r["pr"]["p"]), 3)
    # Spel på modellens värde till stängningsodds.
    for thr in (0.05, 0.10):
        bets = [(r["odds"][i], r["res"] == i) for r in rows for i in range(3) if r["pr"]["p"][i] * r["odds"][i] - 1 > thr]
        out[f"roi_model_{int(thr * 100)}"] = {"bets": len(bets), "roi": round(sum((o - 1) if w else -1 for o, w in bets) / max(len(bets), 1), 3)}
    allb = [(r["odds"][i], r["res"] == i) for r in rows for i in range(3)]
    out["roi_all"] = round(sum((o - 1) if w else -1 for o, w in allb) / len(allb), 3)
    # Kalibrering av modellens 1X2.
    B = collections.defaultdict(lambda: [0, 0.0, 0])
    for r in rows:
        for i in range(3):
            b = min(int(r["pr"]["p"][i] * 10), 9)
            B[b][0] += 1
            B[b][1] += r["pr"]["p"][i]
            B[b][2] += r["res"] == i
    out["calibration"] = [{"bin": b / 10, "n": v[0], "pred": round(v[1] / v[0], 3), "actual": round(v[2] / v[0], 3)} for b, v in sorted(B.items()) if v[0] >= 20]
    o = [r for r in rows if r["oo"] and r["ou"]]
    if o:
        l2 = lambda p, y: -math.log(max(p if y else 1 - p, 1e-9))
        mk = lambda r: power([r["oo"], r["ou"]])[0]
        out["o25"] = {"n": len(o), "ll_model": round(sum(l2(r["pr"]["o25"], r["goals"] > 2.5) for r in o) / len(o), 4),
                      "ll_market": round(sum(l2(mk(r), r["goals"] > 2.5) for r in o) / len(o), 4)}
    br = lambda p, y: (p - y) ** 2
    for key, col, line in (("corners95", "corn", 9.5), ("cards35", "cards", 3.5)):
        pk, bk = ("c95", "c95base") if key == "corners95" else ("k35", "k35base")
        c = [r for r in rows if pk in r["pr"] and r["pr"][bk] is not None and r[col] is not None]
        if c:
            out[key] = {"n": len(c), "brier_model": round(sum(br(r["pr"][pk], r[col] > line) for r in c) / len(c), 4),
                        "brier_base": round(sum(br(r["pr"][bk], r[col] > line) for r in c) / len(c), 4),
                        "actual": round(sum(r[col] > line for r in c) / len(c), 3)}
    with open(os.path.join(D, "backtest.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in out.items() if k != "calibration"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
