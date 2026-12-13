#!/usr/bin/env python3
"""Samlar spelarstatistik per match från Highlightly och sparar den i docs/data/players.

Gratisplanen tillåter 100 anrop per dygn, så skriptet håller en kö i
docs/data/players/state.json och hämtar lite i taget: först nya matcher,
sedan bakåt i säsongen tills allt är inhämtat.

Två lägen:
  python fetch_players.py          box score för spelade matcher (natt)
  python fetch_players.py lineups  startelvor för matcher som börjar inom drygt en timme

Anropen räknas per dygn (UTC) i state.json, så att båda lägena delar på kvoten.
Nattkörningen lämnar kvar så många anrop som dagens startelvor behöver.

Körs av GitHub-flödena om hemligheten HIGHLIGHTLY_KEY finns. Bara standardbiblioteket används.
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# Sport API (alla sporter, Pro-planen). Fotbollen ligger under /football.
# För den fristående Football API:t: HIGHLIGHTLY_BASE=https://soccer.highlightly.net och tomt prefix.
BASE = os.environ.get("HIGHLIGHTLY_BASE", "https://sports.highlightly.net")
PREFIX = os.environ.get("HIGHLIGHTLY_PREFIX", "/football")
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
# xg = expected goals, xa = expected assists, fo = fouls begångna, fd = fouls dragna,
# dr = dribblingsförsök, tk = tacklingar, kp = nyckelpassningar, home = 1 för hemmalaget.
RAW_COLS = ["m", "d", "team", "pid", "name", "pos", "min", "sub", "g", "sot", "sh", "yc", "rc",
            "xg", "xa", "fo", "fd", "dr", "tk", "kp", "home"]
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "data", "fixtures.json")

calls = 0
limit = BUDGET
QUOTA = {}


class OutOfBudget(Exception):
    pass


def api(path, **params):
    global calls
    if calls >= limit:
        raise OutOfBudget()
    q = {k: v for k, v in params.items() if v is not None}
    url = BASE + PREFIX + path + ("?" + urllib.parse.urlencode(q) if q else "")
    req = urllib.request.Request(url, headers={"x-rapidapi-key": KEY, "Accept": "application/json",
                                               "User-Agent": "valuebetting-data/1.0 (personal use)"})
    calls += 1
    time.sleep(PAUSE)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            for k, v in r.headers.items():
                if "ratelimit" in k.lower():
                    QUOTA[k.lower()] = v
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:300]
        if os.environ.get("PROBE"):
            print("HTTP", e.code, {k: v for k, v in e.headers.items() if "rate" in k.lower() or "limit" in k.lower() or "quota" in k.lower()}, body)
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


def parse_box(mid, date, box, home_name=None):
    rows = []
    for t in as_list(box):
        team = g(t, "team", "name", default="")
        home = None if not home_name else int(team == home_name)
        for p in t.get("players") or []:
            st = p.get("statistics")
            rows.append([
                mid, date, team, p.get("id"), p.get("name") or p.get("fullName") or "",
                (p.get("position") or "")[:1], num(p.get("minutesPlayed")), 1 if p.get("isSubstitute") else 0,
                num(stat(st, "goalsScored", "goals")), num(stat(st, "shotsOnTarget")),
                num(stat(st, "shotsTotal", "totalShots")), num(stat(st, "cardsYellow", "yellowCards")),
                num(stat(st, "cardsRed", "redCards")) + num(stat(st, "cardsSecondYellow")),
                num(stat(st, "expectedGoals")), num(stat(st, "expectedAssists")),
                num(stat(st, "fouledOthers")), num(stat(st, "fouledByOthers")),
                num(stat(st, "dribblesTotal")), num(stat(st, "tacklesTotal")), num(stat(st, "passesKey")), home,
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


def seen_entry(m, now):
    return [str(m.get("date", ""))[:10], finished(m, now), g(m, "homeTeam", "name", default=""),
            g(m, "awayTeam", "name", default=""), str(m.get("date", ""))]


def used_today(state, today):
    b = state.get("budget") or {}
    return b.get("used", 0) if b.get("day") == today.isoformat() else 0


def todays_fixtures(today):
    try:
        fx = json.load(open(FIXTURES, encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [f for f in fx if f.get("div") in LEAGUES and f.get("d") == today.isoformat()]


def kickoff(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def lineups():
    """Hämtar startelvor för matcher som börjar inom 75 minuter (eller nyss har börjat)."""
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    state = load("state.json", {})
    global calls, limit
    calls, limit = used_today(state, today), BUDGET
    days_fx = todays_fixtures(today)
    if not days_fx:
        print("Inga matcher i dag i ligorna med spelardata.")
        return
    up = state.setdefault("upcoming", {})
    listed = state.setdefault("listed_day", {})
    LU = load("lineups.json", {})
    log = []
    try:
        for code in sorted({f["div"] for f in days_fx}):
            L = state.get("leagues", {}).get(code)
            if not L or not L.get("id") or listed.get(code) == today.isoformat():
                continue
            for m in as_list(api("/matches", leagueId=L["id"], date=today.isoformat(), season=state.get("season"))):
                up[str(m["id"])] = {"code": code, "kick": str(m.get("date", "")), "h": g(m, "homeTeam", "name", default=""),
                                    "a": g(m, "awayTeam", "name", default=""), "tries": 0}
            listed[code] = today.isoformat()
        for mid, u in sorted(up.items(), key=lambda x: x[1]["kick"]):
            k = kickoff(u["kick"])
            if not k or mid in LU or u["tries"] >= 3 or not (k - dt.timedelta(minutes=75) <= now <= k + dt.timedelta(minutes=20)):
                continue
            u["tries"] += 1
            j = api(f"/lineups/{mid}")
            side = lambda t: {"team": g(t, "name", default=""), "form": g(t, "formation", default=""),
                              "xi": [[p.get("id"), p.get("name"), (p.get("position") or "")[:1]] for p in t.get("initialLineup") or [] for p in (p if isinstance(p, list) else [p])],
                              "subs": [[p.get("id"), p.get("name"), (p.get("position") or "")[:1]] for p in t.get("substitutes") or []]}
            h, a = side(g(j, "homeTeam", default={})), side(g(j, "awayTeam", default={}))
            if len(h["xi"]) >= 11 and len(a["xi"]) >= 11:
                LU[mid] = {"code": u["code"], "d": u["kick"][:10], "kick": u["kick"], "h": u["h"], "a": u["a"], "home": h, "away": a}
                log.append(f"Startelvor: {u['h']} – {u['a']}")
    except OutOfBudget:
        log.append("Dagens anropskvot är slut.")
    except RuntimeError as e:
        log.append(f"Fel: {e}")
    finally:
        cut = (today - dt.timedelta(days=45)).isoformat()
        LU = {k: v for k, v in LU.items() if v["d"] >= cut}
        state["upcoming"] = {k: v for k, v in up.items() if v["kick"][:10] >= today.isoformat()}
        state["budget"] = {"day": today.isoformat(), "used": calls}
        save("lineups.json", LU)
        save("state.json", state)
        for line in log:
            print(line)
        print(f"Anrop i dag: {calls}")


def probe():
    """Skriver ut kvot, ligornas namn och exempel på odds i loggen (ingen data sparas)."""
    global limit
    limit = 60
    os.environ["PROBE"] = "1"
    state = load("state.json", {})
    season = state.get("season") or season_year(dt.date.today())
    try:
        api("/leagues", leagueName="Premier League", countryName="England", season=season)
    except OutOfBudget:
        print("KVOT SLUT", QUOTA)
        return
    print("KVOT", QUOTA)
    for country in ["England", "Scotland", "Germany", "Italy", "Spain", "France", "Netherlands", "Belgium",
                    "Portugal", "Turkey", "Greece", "Sweden", "Norway", "Denmark", "Finland"]:
        try:
            ls = as_list(api("/leagues", countryName=country, season=season, limit=100))
            print("LIGOR", country, [(x.get("id"), x.get("name")) for x in ls][:40])
        except Exception as e:
            print("LIGOR", country, "fel", e)
    import collections
    mids = [m for _, m in sorted(((e[0], m) for m, e in state["leagues"]["E0"]["seen"].items() if e[1]), reverse=True)[:2]]
    fut = [m for m, e in state["leagues"]["E0"]["seen"].items() if not e[1]][:1]
    for mid in mids + fut:
        try:
            j = api("/odds", matchId=mid)
            rows = [o for d in as_list(j) for o in d.get("odds", [])]
            mk = collections.Counter(o.get("market") for o in rows)
            bk = collections.Counter(o.get("bookmakerName") for o in rows)
            types = collections.Counter(o.get("type") for o in rows)
            print("ODDS", mid, "rader", len(rows), "typer", dict(types), "bolag", len(bk), sorted(bk)[:60])
            print("MARKNADER", mid, sorted(mk.items())[:400])
            ex = [o for o in rows if "orner" in str(o.get("market")) or "ard" in str(o.get("market"))][:4]
            print("EXEMPEL", json.dumps(ex, ensure_ascii=False)[:1500])
            print("NYCKLAR", list(j.keys()) if isinstance(j, dict) else type(j), json.dumps({k: v for k, v in j.items() if k != "data"})[:300] if isinstance(j, dict) else "")
        except Exception as e:
            print("ODDS", mid, "fel", e)
    print("KVOT EFTER", QUOTA, "anrop", calls)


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
    global calls, limit
    calls = used_today(state, today)
    reserve = len(todays_fixtures(today)) + len(LEAGUES)
    limit = max(0, BUDGET - reserve)
    log = [f"Reserverar {reserve} anrop för dagens startelvor."] if reserve > len(LEAGUES) else []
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
            # Hela säsongens matchlista en gång, sedan bara de senaste dagarna. Listan hämtas
            # om en gång om den sparades innan hemma- och bortalag fanns med.
            if any(len(e) < 5 for e in L["seen"].values()):
                L["listed"] = False
            if not L["listed"]:
                offset = 0
                while True:
                    j = api("/matches", leagueId=L["id"], season=season, limit=100, offset=offset)
                    ms = as_list(j)
                    for m in ms:
                        L["seen"][str(m["id"])] = seen_entry(m, now)
                    total = g(j, "pagination", "totalCount", default=len(ms))
                    offset += 100
                    if not ms or offset >= total:
                        break
                L["listed"] = True
            else:
                for back in (1, 2):
                    day = (today - dt.timedelta(days=back)).isoformat()
                    for m in as_list(api("/matches", leagueId=L["id"], date=day, season=season)):
                        L["seen"][str(m["id"])] = seen_entry(m, now)
            # Matcher som var ospelade vid listningen men har passerat räknas som spelade.
            for mid, e in L["seen"].items():
                if not e[1] and e[0] and e[0] < (today - dt.timedelta(days=1)).isoformat():
                    e[1] = True

        # Hämta box score: nyaste först, varvat mellan ligorna.
        # Matcher som hämtades innan de nya fälten fanns hämtas om, efter de nya matcherna.
        raws.update({code: load(f"raw-{code}.json", []) for code in state["leagues"]})
        queues = {}
        for code, L in state["leagues"].items():
            old = {r[0] for r in raws[code] if len(r) < len(RAW_COLS)}
            done = set(L["done"]) - old
            new = sorted(((e[0], mid) for mid, e in L["seen"].items() if e[1] and mid not in done and mid not in old), reverse=True)
            queues[code] = new + sorted(((L["seen"].get(m, [""])[0], m) for m in old), reverse=True)
        while any(queues.values()):
            for code in list(queues):
                if not queues[code]:
                    continue
                d, mid = queues[code].pop(0)
                e = state["leagues"][code]["seen"].get(mid, [])
                try:
                    rows = parse_box(mid, d, api(f"/box-score/{mid}"), e[2] if len(e) > 2 else None)
                except RuntimeError as e:
                    # Försök igen nästa körning, men ge upp efter tre misslyckanden.
                    fails = state["leagues"][code].setdefault("fail", {})
                    fails[mid] = fails.get(mid, 0) + 1
                    log.append(f"{code} match {mid}: {e}")
                    if fails[mid] < 3:
                        continue
                    rows = []
                if rows:
                    raws[code] = [r for r in raws[code] if r[0] != mid] + rows
                if mid not in state["leagues"][code]["done"]:
                    state["leagues"][code]["done"].append(mid)
    except OutOfBudget:
        log.append("Dagens anropskvot är slut, fortsätter nästa körning.")
    finally:
        for code, L in state.get("leagues", {}).items():
            raw = raws[code] if code in raws else load(f"raw-{code}.json", [])
            save(f"raw-{code}.json", raw)
            save(f"{code}.json", aggregate(code, raw))
        left = {c: sum(1 for m, e in L["seen"].items() if e[1] and m not in set(L["done"]))
                for c, L in state.get("leagues", {}).items()}
        state["updated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        state["calls"] = calls
        state["budget"] = {"day": today.isoformat(), "used": calls}
        save("state.json", state)
        save("index.json", {"updated": state["updated"], "season": season,
                            "leagues": {c: {"done": len(L["done"]), "left": left.get(c, 0)}
                                        for c, L in state.get("leagues", {}).items()}})
        for line in log:
            print(line)
        print(f"Anrop: {calls}. Kvar att hämta: {left}")


if __name__ == "__main__":
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "probe":
            probe()
        elif len(sys.argv) > 1 and sys.argv[1] == "lineups":
            if KEY:
                lineups()
            else:
                print("HIGHLIGHTLY_KEY saknas.")
        else:
            main()
    except RuntimeError as e:
        print("Fel:", e)
        sys.exit(1)
