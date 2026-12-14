#!/usr/bin/env python3
"""Skuggspel: låtsasspel som visar om modellen och oddsjakten håller på riktigt.

Körs i nattflödet efter att odds och resultat hämtats:
1. Rättar öppna skuggspel mot resultaten (football-data för ligorna, Highlightly för cuperna)
   och sparar stängningsoddset (Highlightlys odds strax före avspark) för att räkna CLV.
2. Lägger nya skuggspel på dagens och morgondagens matcher, ett per match och strategi,
   till bästa odds hos svenska bolag, 100 kr per spel.

Strategier:
- Hörnmodellen: lagstyrkemodellen för hörnor (ratings.json) mot bästa svenska odds, minst 5 %
  värde, bara i de fem stora ligorna där modellen slog spelbolagen i bakåttestet.
- Oddsjakt: bästa svenska odds mot marknadens rättvisa pris (snittet av alla bolag utan marginal,
  power-metoden), minst 3 % värde, minst fem bolag, i alla ligor och cuper.

Resultatet sparas i docs/data/shadow.json och visas på sidan under Värde.
"""
import datetime as dt
import json
import math
import os
import re
import unicodedata

D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "data")
P = os.path.join(D, "players")
TOP = ["E0", "SP1", "I1", "D1", "F1"]
STAKE = 100

ALIAS = {"man": "manchester", "peterboro": "peterborough", "utd": "united", "nott'm": "nottingham", "nottm": "nottingham",
         "wolves": "wolverhampton", "spurs": "tottenham", "weds": "wednesday", "qpr": "queens park rangers", "brom": "bromwich",
         "mk": "milton keynes", "afc": "", "fc": "", "cf": "", "sc": "", "the": "", "and": "", "hotspur": "", "albion": "",
         "town": "", "city": "", "rovers": "", "county": "", "athletic": ""}


def toks(n):
    n = unicodedata.normalize("NFD", str(n or "")).encode("ascii", "ignore").decode().lower().replace("&", " ")
    n = re.sub(r"[^a-z0-9' ]", " ", n)
    out = []
    for t in n.split():
        out += (ALIAS.get(t, t)).split()
    return [t for t in out if t]


def match_team(name, cands):
    """Samma regel som sidans matchTeam: andel gemensamma ord, plus bonus för exakt namn."""
    a, best, bs = set(toks(name)), None, 0
    for c in cands:
        b = set(toks(c))
        sc = len(a & b) / max(1, len(a | b)) + (1 if str(c).lower() == str(name).lower() else 0)
        if sc > bs:
            bs, best = sc, c
    return best if bs >= 0.5 else None


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def devig(odds):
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


def nb_over(mu, line, disp):
    if disp <= 1:
        p, s = math.exp(-mu), 0.0
        for k in range(int(line) + 1):
            s += p
            p *= mu / (k + 1)
        return 1 - s
    r = mu / (disp - 1)
    q = r / (r + mu)
    p, s = q ** r, 0.0
    for k in range(int(line) + 1):
        s += p
        p *= (k + r) / (k + 1) * (1 - q)
    return 1 - s


def results():
    """Spelade matcher per liga/cup: {kod: [(datum, hemma, borta, hg, ag, hörnor eller None)]}."""
    out = {}
    idx = load(os.path.join(D, "index.json"), {})
    codes = [x["code"] for x in idx.get("leagues", [])] + [x["code"] for x in load(os.path.join(D, "cups.json"), {}).get("cups", [])]
    for c in codes:
        j = load(os.path.join(D, f"{c}.json"), None)
        if not j:
            continue
        cols = j["cols"]
        rows = []
        for r in j["matches"]:
            m = dict(zip(cols, r))
            corn = None if m.get("hc") is None or m.get("ac") is None else m["hc"] + m["ac"]
            rows.append((m["d"], m["h"], m["a"], m["hg"], m["ag"], corn))
        out[c] = rows
    return out


def find_result(R, code, d, h, a):
    rows = R.get(code, [])
    day = dt.date.fromisoformat(d)
    near = {(day + dt.timedelta(days=k)).isoformat() for k in (-1, 0, 1)}  # UTC mot lokal tid
    cand = [r for r in rows if r[0] in near]
    for r in cand:
        if match_team(h, [r[1]]) and match_team(a, [r[2]]):
            return r
    return None


def outcome(b, r):
    """True/False för vinst/förlust, None om det inte går att avgöra."""
    hg, ag, corn = r[3], r[4], r[5]
    k, v = b["mk"], b["v"]
    if k == "1X2":
        return {"Home": hg > ag, "Draw": hg == ag, "Away": hg < ag}.get(v)
    if k == "BTTS":
        return (hg > 0 and ag > 0) == (v == "Yes")
    line = float(k[1:])
    tot = (hg + ag) if k[0] == "G" else corn if k[0] == "C" else None
    if tot is None:
        return None
    return tot > line if v == "Over" else tot < line


def side_mu(RT, code, H, A):
    g = (RT.get("leagues", {}).get(code) or {}).get("corners")
    if not g:
        return None, None
    th, ta = g["t"].get(H), g["t"].get(A)
    if not th or not ta:
        return None, None
    return math.exp(g["c"] + g["h"] + th[0] + ta[1]) + math.exp(g["c"] + ta[0] + th[1]), g.get("disp", 1.2)


def main():
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    S = load(os.path.join(D, "shadow.json"), {"bets": []})
    bets = S["bets"]
    R = results()
    RT = load(os.path.join(D, "ratings.json"), {})
    teams_by_league = {c: sorted({r[1] for r in rows} | {r[2] for r in rows}) for c, rows in R.items()}

    # 1. Rätta och spara stängningsodds.
    for b in bets:
        odds_now = (load(os.path.join(P, f"odds-{b['code']}.json"), {}).get(b["mid"]) or {})
        if odds_now.get("t", "") > b["t"] and b.get("close") is None:
            m = odds_now.get("o", {}).get(b["mk"], {})
            keys = list(m)
            if len(keys) >= 2 and b["v"] in m:
                fair = devig([m[x][0] for x in keys])[keys.index(b["v"])]
                b["close"] = {"t": odds_now["t"], "fair": round(fair, 4), "se": m[b["v"]][2]}
                b["clv"] = round(b["odds"] * fair - 1, 4)
        if b["status"] == "open" and b["d"] < today.isoformat():
            r = find_result(R, b["code"], b["d"], b["h"], b["a"])
            if r:
                w = outcome(b, r)
                if w is not None:
                    b["status"] = "won" if w else "lost"
                    b["score"] = f"{r[3]}–{r[4]}" + (f", {r[5]} hörnor" if r[5] is not None and b["mk"][0] == "C" else "")
            elif b["d"] < (today - dt.timedelta(days=7)).isoformat():
                b["status"] = "void"  # hittar inget resultat efter en vecka

    # 2. Nya skuggspel på dagens och morgondagens matcher.
    have = {(b["mid"], b["strat"]) for b in bets}
    up = load(os.path.join(P, "upcoming.json"), {})
    soon = (today + dt.timedelta(days=1)).isoformat()
    for mid, e in up.items():
        if not (today.isoformat() <= e.get("d", "") <= soon):
            continue
        k = e.get("kick")
        if k and dt.datetime.fromisoformat(k.replace("Z", "+00:00")) <= now:
            continue
        code = e["code"]
        cands = {"Oddsjakt": [], "Hörnmodellen": []}
        H = match_team(e["h"], teams_by_league.get(code, [])) or e["h"]
        A = match_team(e["a"], teams_by_league.get(code, [])) or e["a"]
        mu, disp = side_mu(RT, code, H, A) if code in TOP else (None, None)
        for mk, vals in e["o"].items():
            keys = list(vals)
            if len(keys) < 2 or not (mk in ("1X2", "BTTS", "G2.5") or re.fullmatch(r"C\d+\.5", mk)):
                continue
            fair = devig([vals[x][0] for x in keys])
            for i, v in enumerate(keys):
                avg, mx, se, n = vals[v]
                if not se:
                    continue
                if n >= 5 and se <= 6 and fair[i] * se - 1 >= 0.03:
                    cands["Oddsjakt"].append((fair[i] * se - 1, mk, v, fair[i], se, mx, fair[i]))
                if mu and mk[0] == "C" and n >= 3 and se <= 4:
                    po = nb_over(mu, float(mk[1:]), disp)
                    p = po if v == "Over" else 1 - po
                    if p * se - 1 >= 0.05:
                        cands["Hörnmodellen"].append((p * se - 1, mk, v, p, se, mx, fair[i]))
        for strat, L in cands.items():
            if not L or (mid, strat) in have:
                continue
            edge, mk, v, p, se, mx, fm = max(L)
            bets.append({"id": f"{mid}-{strat[0]}", "strat": strat, "code": code, "mid": mid, "d": e["d"], "kick": k or "",
                         "h": e["h"], "a": e["a"], "mk": mk, "v": v, "p": round(p, 4), "fair_mkt": round(fm, 4),
                         "odds": se, "odds_max": mx, "edge": round(edge, 4), "t": e.get("t", now.strftime("%Y-%m-%dT%H:%M")),
                         "stake": STAKE, "status": "open"})

    # 3. Sammanställning per strategi.
    summ = {}
    for strat in ("Hörnmodellen", "Oddsjakt"):
        B = [b for b in bets if b["strat"] == strat]
        done = [b for b in B if b["status"] in ("won", "lost")]
        prof = sum((b["odds"] - 1) * b["stake"] if b["status"] == "won" else -b["stake"] for b in done)
        clv = [b["clv"] for b in B if b.get("clv") is not None]
        summ[strat] = {"bets": len(B), "settled": len(done), "won": sum(b["status"] == "won" for b in done),
                       "profit": round(prof), "roi": round(prof / (STAKE * len(done)), 4) if done else None,
                       "edge": round(sum(b["edge"] for b in B) / len(B), 4) if B else None,
                       "clv": round(sum(clv) / len(clv), 4) if clv else None, "clv_n": len(clv),
                       "clv_pos": round(sum(c > 0 for c in clv) / len(clv), 3) if clv else None}
    S = {"updated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "start": S.get("start") or today.isoformat(), "summary": summ,
         "bets": sorted(bets, key=lambda b: (b["d"], b["kick"]))}
    with open(os.path.join(D, "shadow.json"), "w", encoding="utf-8") as f:
        json.dump(S, f, ensure_ascii=False, separators=(",", ":"))
    print("Skuggspel:", {k: (v["bets"], v["settled"], v["roi"]) for k, v in summ.items()})


if __name__ == "__main__":
    main()
