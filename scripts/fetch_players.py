#!/usr/bin/env python3
"""Samlar spelarstatistik per match från Highlightly och sparar den i docs/data/players.

Gratisplanen tillåter 100 anrop per dygn, så skriptet håller en kö i
docs/data/players/state.json och hämtar lite i taget: först nya matcher,
sedan bakåt i säsongen tills allt är inhämtat.

Körs av GitHub-flödet om hemligheten HIGHLIGHTLY_KEY finns. Bara standardbiblioteket används.
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://soccer.highlightly.net"
KEY = os.environ.get("HIGHLIGHTLY_KEY", "").strip()
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "data", "players")

# Ligor att samla spelare för, i prioritetsordning. Nyckeln är football-data-koden som sidan använder.
# Värdet är (ligans namn hos Highlightly, land). Lägg till fler här om du vill.
LEAGUES = {
    "E0": ("Premier League", "England"),
    "E1": ("Championship", "England"),
    "E2": ("League One", "England"),
    "E3": ("League Two", "England"),
}

BUDGET = int(os.environ.get("HIGHLIGHTLY_BUDGET", "95"))  # lämna lite marginal under 100
PAUSE = 1.3  # sekunder mellan anrop

# Kolumner i rådatan per spelare och match.
RAW_COLS = ["m", "d", "team", "pid", "name", "pos", "min", "sub", "g", "sot", "sh", "yc", "rc"]

calls = 0


class OutOfBudget(Exception):
    pass


def api(path, **params):
    global calls
    if calls >= BUDGET:
        raise OutOfBudget()
    q = {k: v for k, v in params.items() if v is not None}
    url = BASE + path + ("?" + urllib.parse.urlencode(q) if q else "")
    req = urllib.request.Request(url, headers={"x-rapidapi-key": KEY, "Accept": "application/json",
                                               "User-Agent": "valuebetting-data/1.0 (personal use)"})
    calls += 1
    time.sleep(PAUSE)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:300]
        if e.code == 429:
            raise OutOfBudget()
        raise RuntimeError(f"HTTP {e.code} för {path}: {body}")


def load(name, default):
    try:
        with open(os.path.join(OUT, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(name, obj):
    path = os.path.join(OUT, name)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".tmp", path)


def season_year(today):
    return today.year if today.month >= 7 else today.year - 1


def as_list(j):
    if isinstance(j, list):
        return j
    if isinstance(j, dict):
        return j.get("data") or []
    return []


def g(o, *path, default=None):
    for p in path:
        if isinstance(o, dict):
            o = o.get(p)
        else:
            return default
    return default if o is None else o


def finished(m, now):
    desc = str(g(m, "state", "description", default="")).lower()
    if any(w in desc for w in ("not started", "postpon", "cancel", "abandon", "suspend", "delay", "tbd")):
        return False
    if any(w in desc for w in ("finish", "ended", "full time", "after penalties", "after extra")):
        return True
    try:
        kick = dt.datetime.fromisoformat(str(m.get("date")).replace("Z", "+00:00"))
    except ValueError:
        return False
    return now - kick > dt.timedelta(hours=4) and g(m, "state", "score", "current") not in (None, "")


def stat(stats, *names):
    """Hämtar ett värde ur statistics-listan oavsett om den är lista eller dict."""
    if isinstance(stats, dict):
        for n in names:
            if stats.get(n) is not None:
                return stats[n]
        return 0
    for s in stats or []:
        if not isinstance(s, dict):
            continue
        key = s.get("name") or s.get("displayName") or s.get("type") or s.get("key")
        if key in names:
            try:
                return float(s.get("value") or 0)
            except (TypeError, ValueError):
                return 0
        for n in names:  # formen [{"goalsScored": 1, ...}]
            if n in s and not isinstance(s[n], (dict, list)):
                try:
                    return float(s[n] or 0)
                except (TypeError, ValueError):
                    return 0
    return 0


def num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return 0
    return int(x) if x.is_integer() else round(x, 2)


def parse_box(mid, date, box):
    rows = []
    for t in as_list(box):
        team = g(t, "team", "name", default="")
        for p in t.get("players") or []:
            st = p.get("statistics")
            rows.append([
                mid, date, team, p.get("id"), p.get("name") or p.get("fullName") or "",
                (p.get("position") or "")[:1], num(p.get("minutesPlayed")), 1 if p.get("isSubstitute") else 0,
                num(stat(st, "goalsScored", "goals")), num(stat(st, "shotsOnTarget")),
                num(stat(st, "shotsTotal", "totalShots")), num(stat(st, "cardsYellow", "yellowCards")),
                num(stat(st, "cardsRed", "redCards")) + num(stat(st, "cardsSecondYellow")),
            ])
    return rows


def aggregate(code, raw):
    """Summerar per spelare och per lag för sidan."""
    P, T, matches = {}, {}, {}
    for r in raw:
        x = dict(zip(RAW_COLS, r))
        if x["min"] <= 0:
            continue
        matches.setdefault(x["team"], set()).add(x["m"])
        key = f'{x["pid"]}|{x["team"]}'
        p = P.setdefault(key, {"name": x["name"], "team": x["team"], "pos": x["pos"], "apps": 0, "starts": 0,
                               "min": 0, "g": 0, "sot": 0, "sh": 0, "yc": 0, "rc": 0, "last": ""})
        p["apps"] += 1
        p["starts"] += 0 if x["sub"] else 1
        for k in ("min", "g", "sot", "sh", "yc", "rc"):
            p[k] += x[k]
        p["last"] = max(p["last"], x["d"])
        if x["pos"]:
            p["pos"] = x["pos"]
        t = T.setdefault(x["team"], {"g": 0, "sot": 0, "sh": 0, "yc": 0})
        for k in ("g", "sot", "sh", "yc"):
            t[k] += x[k]
    for name, t in T.items():
        t["n"] = len(matches.get(name, ()))
    cols = ["name", "team", "pos", "apps", "starts", "min", "g", "sot", "sh", "yc", "rc", "last"]
    rows = [[p[c] for c in cols] for p in sorted(P.values(), key=lambda p: (p["team"], -p["min"]))]
    return {"code": code, "cols": cols, "players": rows, "teams": T}


def main():
    if not KEY:
        print("HIGHLIGHTLY_KEY saknas, hoppar över spelarstatistik.")
        return
    os.makedirs(OUT, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    season = season_year(today)
    state = load("state.json", {})
    if state.get("season") != season:
        state = {"season": season, "leagues": {}}
    log = []
    raws = {}

    try:
        for code, (lname, country) in LEAGUES.items():
            L = state["leagues"].setdefault(code, {"id": None, "listed": False, "seen": {}, "done": []})
            if not L["id"]:
                res = as_list(api("/leagues", leagueName=lname, countryName=country, season=season))
                exact = [x for x in res if str(x.get("name", "")).lower() == lname.lower()] or res
                if not exact:
                    log.append(f"{code}: hittade ingen liga '{lname}' i {country}")
                    continue
                L["id"] = exact[0]["id"]
                log.append(f"{code}: liga-id {L['id']} ({exact[0].get('name')})")
            # Hela säsongens matchlista en gång, sedan bara de senaste dagarna.
            if not L["listed"]:
                offset = 0
                while True:
                    j = api("/matches", leagueId=L["id"], season=season, limit=100, offset=offset)
                    ms = as_list(j)
                    for m in ms:
                        L["seen"][str(m["id"])] = [str(m.get("date", ""))[:10], finished(m, now)]
                    total = g(j, "pagination", "totalCount", default=len(ms))
                    offset += 100
                    if not ms or offset >= total:
                        break
                L["listed"] = True
            else:
                for back in (1, 2):
                    day = (today - dt.timedelta(days=back)).isoformat()
                    for m in as_list(api("/matches", leagueId=L["id"], date=day, season=season)):
                        L["seen"][str(m["id"])] = [str(m.get("date", ""))[:10], finished(m, now)]
            # Matcher som var ospelade vid listningen men har passerat räknas som spelade.
            for mid, (d, fin) in L["seen"].items():
                if not fin and d and d < (today - dt.timedelta(days=1)).isoformat():
                    L["seen"][mid] = [d, True]

        # Hämta box score: nyaste först, varvat mellan ligorna.
        queues = {}
        for code, L in state["leagues"].items():
            done = set(L["done"])
            queues[code] = sorted(((d, mid) for mid, (d, fin) in L["seen"].items() if fin and mid not in done), reverse=True)
        raws.update({code: load(f"raw-{code}.json", []) for code in queues})
        while any(queues.values()):
            for code in list(queues):
                if not queues[code]:
                    continue
                d, mid = queues[code].pop(0)
                try:
                    rows = parse_box(mid, d, api(f"/box-score/{mid}"))
                except RuntimeError as e:
                    # Försök igen nästa körning, men ge upp efter tre misslyckanden.
                    fails = state["leagues"][code].setdefault("fail", {})
                    fails[mid] = fails.get(mid, 0) + 1
                    log.append(f"{code} match {mid}: {e}")
                    if fails[mid] < 3:
                        continue
                    rows = []
                if rows:
                    raws[code].extend(rows)
                state["leagues"][code]["done"].append(mid)
    except OutOfBudget:
        log.append("Dagens anropskvot är slut, fortsätter nästa körning.")
    finally:
        for code, L in state.get("leagues", {}).items():
            raw = raws[code] if code in raws else load(f"raw-{code}.json", [])
            save(f"raw-{code}.json", raw)
            save(f"{code}.json", aggregate(code, raw))
        left = {c: sum(1 for m, (d, f) in L["seen"].items() if f and m not in set(L["done"]))
                for c, L in state.get("leagues", {}).items()}
        state["updated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        state["calls"] = calls
        save("state.json", state)
        save("index.json", {"updated": state["updated"], "season": season,
                            "leagues": {c: {"done": len(L["done"]), "left": left.get(c, 0)}
                                        for c, L in state.get("leagues", {}).items()}})
        for line in log:
            print(line)
        print(f"Anrop: {calls}. Kvar att hämta: {left}")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        print("Fel:", e)
        sys.exit(1)
