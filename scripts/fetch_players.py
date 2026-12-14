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
    "E0": ("Premier League", "England"), "E1": ("Championship", "England"),
    "E2": ("League One", "England"), "E3": ("League Two", "England"), "EC": ("National League", "England"),
    "SC0": ("Premiership", "Scotland"), "SC1": ("Championship", "Scotland"),
    "SC2": ("League One", "Scotland"), "SC3": ("League Two", "Scotland"),
    "D1": ("Bundesliga", "Germany"), "D2": ("2. Bundesliga", "Germany"),
    "I1": ("Serie A", "Italy"), "I2": ("Serie B", "Italy"),
    "SP1": ("La Liga", "Spain"), "SP2": ("Segunda División", "Spain"),
    "F1": ("Ligue 1", "France"), "F2": ("Ligue 2", "France"),
    "N1": ("Eredivisie", "Netherlands"), "B1": ("Jupiler Pro League", "Belgium"),
    "P1": ("Primeira Liga", "Portugal"), "T1": ("Süper Lig", "Turkey"), "G1": ("Super League 1", "Greece"),
    "SWE": ("Allsvenskan", "Sweden"), "NOR": ("Eliteserien", "Norway"),
    "DNK": ("Superliga", "Denmark"), "FIN": ("Veikkausliiga", "Finland"),
}

# Europacuper och nationella cuper. Namnen provas i tur och ordning; land None = ingen landsfiltrering.
CUPS = {
    "CL": (["UEFA Champions League", "Champions League"], None),
    "EL": (["UEFA Europa League", "Europa League"], None),
    "ECL": (["UEFA Conference League", "UEFA Europa Conference League", "Conference League", "Europa Conference League"], None),
    "FAC": (["FA Cup"], "England"), "EFL": (["League Cup", "EFL Cup", "Carabao Cup"], "England"),
    "CDR": (["Copa del Rey"], "Spain"), "CIT": (["Coppa Italia"], "Italy"),
    "DFB": (["DFB Pokal"], "Germany"), "CDF": (["Coupe de France"], "France"),
}
CUP_NAMES = {"CL": "Champions League", "EL": "Europa League", "ECL": "Conference League", "FAC": "FA-cupen",
             "EFL": "Ligacupen", "CDR": "Copa del Rey", "CIT": "Coppa Italia", "DFB": "DFB-Pokal", "CDF": "Coupe de France"}
LEAGUES = {**LEAGUES, **CUPS}

# Toppligorna hämtas först. HIGHLIGHTLY_ONLY="E0,SP1" begränsar en körning till vissa ligor.
TOP = ["E0", "SP1", "I1", "D1", "F1", "CL", "EL", "ECL"]
ONLY = [c.strip() for c in os.environ.get("HIGHLIGHTLY_ONLY", "").split(",") if c.strip()]
if ONLY:
    LEAGUES = {c: v for c, v in LEAGUES.items() if c in ONLY}

# Pro-planen: 7 500 anrop per dygn och 12 per sekund. Lämna marginal.
BUDGET = int(os.environ.get("HIGHLIGHTLY_BUDGET", "7000"))
PAUSE = 0.15  # sekunder mellan anrop

# Spelbolag med svensk licens som finns i Highlightlys odds. Bästa odds hos dessa visas separat.
SE_BOOKS = {"Unibet", "Betsson", "LeoVegas Sport", "bet365", "Bwin", "888sport", "Interwetten"}

# Kolumner i rådatan per spelare och match.
# xg = expected goals, xa = expected assists, fo = fouls begångna, fd = fouls dragna,
# dr = dribblingsförsök, tk = tacklingar, kp = nyckelpassningar, home = 1 för hemmalaget.
RAW_COLS = ["m", "d", "team", "pid", "name", "pos", "min", "sub", "g", "sot", "sh", "yc", "rc",
            "xg", "xa", "fo", "fd", "dr", "tk", "kp", "home"]
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "data", "fixtures.json")

calls = 0
limit = BUDGET
QUOTA = {}
MIN_LEFT = 0  # nattkörningen lämnar kvar så här många anrop enligt API:ts egen räknare


class OutOfBudget(Exception):
    pass


def api(path, **params):
    global calls
    if calls >= limit:
        raise OutOfBudget()
    left = QUOTA.get("x-ratelimit-requests-remaining")
    if left is not None and left.isdigit() and int(left) < MIN_LEFT:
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


def parse_odds(j):
    """Komprimerar alla spelbolags odds för en match till snitt, bästa och bästa svenska per utfall."""
    keep = {"Full Time Result": "1X2", "Both Teams To Score": "BTTS"}
    acc = {}
    for d in as_list(j):
        for o in d.get("odds") or []:
            if o.get("type") != "prematch":
                continue
            mk = o.get("market") or ""
            key = keep.get(mk)
            if not key:
                for pre, short in (("Total Goals ", "G"), ("Total Corners ", "C"), ("Total Cards ", "K")):
                    if mk.startswith(pre):
                        line = mk[len(pre):]
                        if short != "G" or line in ("1.5", "2.5", "3.5"):
                            key = short + line
            if not key:
                continue
            for v in o.get("values") or []:
                try:
                    odd = float(v.get("odd"))
                except (TypeError, ValueError):
                    continue
                if odd > 1:
                    acc.setdefault(key, {}).setdefault(str(v.get("value")), []).append((odd, o.get("bookmakerName") in SE_BOOKS))
    out = {}
    for key, vals in acc.items():
        out[key] = {k: [round(sum(x for x, _ in L) / len(L), 3), max(x for x, _ in L),
                        max((x for x, se in L if se), default=None), len(L)] for k, L in vals.items()}
    return out


def keep_first(old, new):
    """Behåller den första ögonblicksbilden av oddsen (o0, t0) när nya odds skrivs över,
    så att sidan kan visa hur oddsen rört sig fram till avspark."""
    if old and old.get("o"):
        new["o0"] = old.get("o0") or old["o"]
        new["t0"] = old.get("t0") or old.get("t", "")
    return new


def write_upcoming(state, today):
    """Samlar odds för dagens och kommande matcher i alla ligor i en liten fil för värdelistan."""
    out = {}
    for f in os.listdir(OUT):
        if not (f.startswith("odds-") and f.endswith(".json")):
            continue
        code = f[5:-5]
        seen = state.get("leagues", {}).get(code, {}).get("seen", {})
        for mid, e in load(f, {}).items():
            if e.get("d", "") >= today.isoformat():
                s = seen.get(mid, [])
                out[mid] = dict(e, code=code, kick=s[4] if len(s) > 4 else "")
    save("upcoming.json", out)


def seen_entry(m, now):
    return [str(m.get("date", ""))[:10], finished(m, now), g(m, "homeTeam", "name", default=""),
            g(m, "awayTeam", "name", default=""), str(m.get("date", "")), str(g(m, "state", "score", "current", default="") or "")]


# Händelser med minut (mål, kort, byten), väder och domare för toppligorna och Champions League.
# Hämtas med /matches/{id}, som ger allt i ett anrop.
EV_LEAGUES = ["E0", "SP1", "I1", "D1", "F1", "CL"]
EV_MAX = 300


def parse_match(j):
    m = j[0] if isinstance(j, list) and j else j
    if not isinstance(m, dict):
        return None
    home = g(m, "homeTeam", "name", default="")
    ev = []
    for x in m.get("events") or []:
        t = str(x.get("time") or "")
        base, _, extra = t.partition("+")
        try:
            mi, ad = int(base), int(extra or 0)
        except ValueError:
            continue
        side = "h" if g(x, "team", "name", default="") == home else "a"
        ev.append([mi, ad, x.get("type"), side, x.get("playerId"), x.get("player"), x.get("assistingPlayerId"), x.get("substituted")])
    fc = m.get("forecast") or {}
    try:
        temp = round(float(str(fc.get("temperature") or "").replace("°C", "")), 1)
    except ValueError:
        temp = None
    return {"d": str(m.get("date", ""))[:10], "h": home, "a": g(m, "awayTeam", "name", default=""),
            "e": ev, "w": [fc.get("status"), temp], "ref": g(m, "referee", "name", default=None)}


def parse_stats(j):
    """Lagstatistik per match (hörnor m.m.) som {lagnamn: {visningsnamn: värde}}."""
    out = {}
    for t in as_list(j):
        name = g(t, "team", "name", default="")
        d = {}
        for x in t.get("statistics") or []:
            if isinstance(x, dict) and x.get("displayName") is not None:
                d[str(x["displayName"])] = x.get("value")
        out[name] = d
    return out


def stat_val(d, *names):
    for k, v in (d or {}).items():
        if k.lower() in names:
            try:
                return float(str(v).rstrip("%"))
            except (TypeError, ValueError):
                return None
    return None


def build_cups(state, today):
    """Bygger ligafiler i football-datas format för cuperna, så att sidan kan visa dem som ligor."""
    from fetch_data import COLS
    try:
        from zoneinfo import ZoneInfo
        uk = ZoneInfo("Europe/London")
    except Exception:
        uk = dt.timezone.utc
    data = os.path.join(OUT, "..")
    index, fixtures = [], []
    for code in CUPS:
        L = state.get("leagues", {}).get(code)
        if not L or not L.get("id"):
            continue
        raw = load(f"raw-{code}.json", [])
        stats = load(f"stats-{code}.json", {})
        odds = load(f"odds-{code}.json", {})
        agg = {}
        for r in raw:
            x = dict(zip(RAW_COLS, r))
            a = agg.setdefault((x["m"], x["team"]), {"xg": 0, "sh": 0, "sot": 0, "fo": 0, "yc": 0})
            for k in a:
                a[k] += x.get(k) or 0
        rows = []
        for mid, e in L["seen"].items():
            if len(e) < 6:
                continue
            o = (odds.get(mid) or {}).get("o", {})
            avg = lambda mk, v: (o.get(mk) or {}).get(v, [None])[0]
            if e[1]:
                sc = e[5].replace(" ", "").split("-")
                if len(sc) != 2 or not all(x.isdigit() for x in sc):
                    continue
                h, a = e[2], e[3]
                ah, aa = agg.get((mid, h)), agg.get((mid, a))
                st = stats.get(mid, {})
                corn = lambda t: stat_val(st.get(t), "corner kicks", "corners")
                rows.append([e[0], h, a, int(sc[0]), int(sc[1]), "",
                             round(ah["xg"], 2) if ah else None, round(aa["xg"], 2) if aa else None,
                             ah["sh"] if ah else None, aa["sh"] if aa else None, ah["sot"] if ah else None, aa["sot"] if aa else None,
                             ah["fo"] if ah else None, aa["fo"] if aa else None, corn(h), corn(a),
                             ah["yc"] if ah else None, aa["yc"] if aa else None, 0 if ah else None, 0 if aa else None,
                             avg("1X2", "Home"), avg("1X2", "Draw"), avg("1X2", "Away"), avg("G2.5", "Over"), avg("G2.5", "Under"), None, None])
            elif e[0] >= today.isoformat() and e[0] <= (today + dt.timedelta(days=14)).isoformat():
                try:
                    k = dt.datetime.fromisoformat(e[4].replace("Z", "+00:00")).astimezone(uk)
                except ValueError:
                    continue
                fixtures.append({"div": code, "d": k.strftime("%Y-%m-%d"), "t": k.strftime("%H:%M"), "h": e[2], "a": e[3], "ref": "",
                                 "oh": avg("1X2", "Home"), "od": avg("1X2", "Draw"), "oa": avg("1X2", "Away"),
                                 "oo": avg("G2.5", "Over"), "ou": avg("G2.5", "Under")})
        rows.sort(key=lambda r: r[0])
        with open(os.path.join(data, f"{code}.json"), "w", encoding="utf-8") as f:
            json.dump({"code": code, "name": CUP_NAMES[code], "cols": COLS, "matches": rows, "cup": True}, f, ensure_ascii=False, separators=(",", ":"))
        index.append({"code": code, "name": CUP_NAMES[code], "n": len(rows), "last": rows[-1][0] if rows else ""})
    with open(os.path.join(data, "cups.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "cups": index, "fixtures": fixtures},
                  f, ensure_ascii=False, separators=(",", ":"))
    # Highlightly-lagnamn till hemmaliga, för att koppla cuplag till sin liga på sidan.
    teams = {}
    for code, L in state.get("leagues", {}).items():
        if code in CUPS:
            continue
        for e in L["seen"].values():
            for t in e[2:4]:
                if t:
                    teams[t] = code
    save("teams.json", teams)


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


SNAP_LEAGUES = ["E0", "SP1", "I1", "D1", "F1", "CL", "EL", "ECL"]
SNAP_MAX = 30


def snapshots(up, LU, SN, now, log):
    """Oddsserie runt startelvan: en ögonblicksbild per körning (var 15:e minut) från 100 till 2 minuter före
    avspark, för toppligorna och Europacuperna. Används för att testa om oddsen hinner flytta sig efter att
    startelvan släppts (startelvelarmet). Högst SNAP_MAX anrop per körning."""
    n = 0
    for mid, u in sorted(up.items(), key=lambda x: x[1]["kick"]):
        k = kickoff(u["kick"])
        if not k or u["code"] not in SNAP_LEAGUES or not (k - dt.timedelta(minutes=100) <= now <= k - dt.timedelta(minutes=2)):
            continue
        if n >= SNAP_MAX:
            break
        o = parse_odds(api("/odds", matchId=mid))
        n += 1
        if not o or "1X2" not in o:
            continue
        x, gl = o["1X2"], o.get("G2.5", {})
        row = [now.strftime("%Y-%m-%dT%H:%M"), *[x.get(s, [None])[0] for s in ("Home", "Draw", "Away")],
               *[x.get(s, [None, None])[1] for s in ("Home", "Draw", "Away")],
               gl.get("Over", [None])[0], gl.get("Under", [None])[0], mid in LU]
        e = SN.setdefault(mid, {"code": u["code"], "d": u["kick"][:10], "kick": u["kick"], "h": u["h"], "a": u["a"], "s": []})
        e["s"].append(row)
    if n:
        log.append(f"Oddsserie: {n} ögonblicksbilder")


def lineups():
    """Hämtar startelvor för matcher som börjar inom 75 minuter (eller nyss har börjat)."""
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    state = load("state.json", {})
    global calls, limit
    calls, limit = used_today(state, today), BUDGET
    up = state.setdefault("upcoming", {})
    listed = state.setdefault("listed_day", {})
    LU = load("lineups.json", {})
    SN = load("snaps.json", {})
    OD = {}
    log = []
    try:
        # Dagens matcher i alla ligor (ett anrop per liga och dag).
        for code in LEAGUES:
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
                if mid in SN:
                    SN[mid]["lu"] = now.strftime("%Y-%m-%dT%H:%M")
                log.append(f"Startelvor: {u['h']} – {u['a']}")
                # Oddsen strax före avspark ligger nära stängningsoddsen.
                o = parse_odds(api("/odds", matchId=mid))
                if o:
                    OD.setdefault(u["code"], load(f"odds-{u['code']}.json", {}))
                    OD[u["code"]][mid] = keep_first(OD[u["code"]].get(mid), {
                        "d": u["kick"][:10], "h": u["h"], "a": u["a"], "t": now.strftime("%Y-%m-%dT%H:%M"), "o": o})
        snapshots(up, LU, SN, now, log)
    except OutOfBudget:
        log.append("Dagens anropskvot är slut.")
    except RuntimeError as e:
        log.append(f"Fel: {e}")
    finally:
        cut = (today - dt.timedelta(days=45)).isoformat()
        LU = {k: v for k, v in LU.items() if v["d"] >= cut}
        SN = {k: v for k, v in SN.items() if v["d"] >= (today - dt.timedelta(days=90)).isoformat()}
        save("snaps.json", SN)
        state["upcoming"] = {k: v for k, v in up.items() if v["kick"][:10] >= today.isoformat()}
        state["budget"] = {"day": today.isoformat(), "used": calls}
        save("lineups.json", LU)
        for c, o in OD.items():
            save(f"odds-{c}.json", o)
        save("state.json", state)
        write_upcoming(state, today)
        try:
            build_cups(state, today)
        except Exception as ex:  # cupfilerna får inte stoppa resten
            print("Varning: cupfiler", ex)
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
    """Nattkörning: matchlistor, box score och odds för alla ligor.

    Prioritet: nya matcher (box score), odds för kommande matcher, odds för nya matcher,
    sedan bakåt i säsongen för box score och odds tills allt är inhämtat.
    """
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
    tf = todays_fixtures(today)
    # 3 anrop per match för startelvor och odds, plus oddsserien (cirka 7 bilder per toppmatch).
    reserve = 3 * len(tf) + 7 * sum(f.get("div") in SNAP_LEAGUES for f in tf) + len(LEAGUES) + 50
    limit = max(0, BUDGET - reserve)
    global MIN_LEFT
    MIN_LEFT = reserve
    log = [f"Reserverar {reserve} anrop för dagens startelvor och odds."]
    raws, odds, prevraw = {}, {}, {}

    try:
        for code, (lname, country) in LEAGUES.items():
            L = state["leagues"].setdefault(code, {"id": None, "listed": False, "seen": {}, "done": []})
            L.setdefault("odds_done", [])
            if not L["id"]:
                exact, seen_names = [], []
                for nm in (lname if isinstance(lname, list) else [lname]):
                    res = as_list(api("/leagues", leagueName=nm, countryName=country, season=season))
                    seen_names += [x.get("name") for x in res][:5]
                    exact = [x for x in res if str(x.get("name", "")).lower() == nm.lower()]
                    if exact:
                        break
                if not exact:
                    log.append(f"{code}: hittade ingen liga {lname} i {country}: {seen_names[:10]}")
                    continue
                L["id"] = exact[0]["id"]
                log.append(f"{code}: liga-id {L['id']} ({exact[0].get('name')})")
            if any(len(e) < (6 if code in CUPS else 5) for e in L["seen"].values()):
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
                for back in (-2, -1, 0, 1, 2):  # två dagar framåt för odds, två bakåt för resultat
                    day = (today - dt.timedelta(days=back)).isoformat()
                    for m in as_list(api("/matches", leagueId=L["id"], date=day, season=season)):
                        L["seen"][str(m["id"])] = seen_entry(m, now)
            for mid, e in L["seen"].items():
                if not e[1] and e[0] and e[0] < (today - dt.timedelta(days=1)).isoformat():
                    e[1] = True

        # Förra säsongen för toppligorna: bara box score, ger mer underlag per spelare.
        for code in [c for c in TOP[:5] if c in LEAGUES and state["leagues"].get(c, {}).get("id")]:
            Q = state.setdefault("prev", {}).setdefault(code, {"season": season - 1, "listed": False, "seen": {}, "done": []})
            if not Q["listed"]:
                offset = 0
                while True:
                    j = api("/matches", leagueId=state["leagues"][code]["id"], season=season - 1, limit=100, offset=offset)
                    ms = as_list(j)
                    for m in ms:
                        e = seen_entry(m, now)
                        e[1] = True  # hela säsongen är spelad
                        Q["seen"][str(m["id"])] = e
                    total = g(j, "pagination", "totalCount", default=len(ms))
                    offset += 100
                    if not ms or offset >= total:
                        break
                Q["listed"] = True
        raws.update({c: load(f"raw-{c}.json", []) for c in state["leagues"]})
        prevraw = {c: load(f"raw-{c}-prev.json", []) for c in state.get("prev", {})}
        odds.update({c: load(f"odds-{c}.json", {}) for c in state["leagues"]})
        recent = (today - dt.timedelta(days=3)).isoformat()
        soon = (today + dt.timedelta(days=2)).isoformat()
        tasks = []
        known = {t for c, L in state["leagues"].items() if c not in CUPS for e in L["seen"].values() for t in e[2:4]}
        cstats = {c: load(f"stats-{c}.json", {}) for c in state["leagues"] if c in CUPS}
        evs = {c: load(f"events-{c}.json", {}) for c in EV_LEAGUES if c in state["leagues"]}
        # Högst EV_MAX per natt (nyast först), så att historiken byggs upp utan att tränga undan övriga ligor.
        evt = sorted(((2 if e[0] >= recent else 4, e[0], "ev", code, mid) for code, E in evs.items()
                      for mid, e in state["leagues"][code]["seen"].items() if e[1] and mid not in E), key=lambda t: t[1], reverse=True)
        tasks += evt[:EV_MAX]
        for code, L in state["leagues"].items():
            if code not in LEAGUES:
                continue
            if code in CUPS:  # bara cupmatcher där minst ett lag finns i våra ligor (inte amatörlag)
                for mid, e in L["seen"].items():
                    if e[1] and (e[2] in known or e[3] in known) and mid not in cstats[code]:
                        tasks.append((0 if e[0] >= recent else 3, e[0], "stats", code, mid))
            old = {r[0] for r in raws[code] if len(r) < len(RAW_COLS)}
            done, odone = set(L["done"]) - old, set(L.get("odds_done", []))
            for mid, e in L["seen"].items():
                d = e[0]
                if code in CUPS and not (e[2] in known or e[3] in known):
                    continue
                if e[1] and mid not in done:
                    tasks.append((0 if d >= recent and mid not in old else 3, d, "box", code, mid))
                if e[1] and mid not in odone:
                    tasks.append((2 if d >= recent else 4, d, "odds", code, mid))
                if not e[1] and today.isoformat() <= d <= soon:
                    tasks.append((1, d, "odds", code, mid))
        for code, Q in state.get("prev", {}).items():
            if code in LEAGUES:
                done = set(Q["done"])
                tasks += [(5, e[0], "prev", code, mid) for mid, e in Q["seen"].items() if mid not in done]
        # Högst prioritet först, inom samma prioritet nyast först (kommande matcher: närmast först).
        tasks.sort(key=lambda t: t[1], reverse=True)  # nyast först ...
        tasks.sort(key=lambda t: (t[0], t[1] if t[0] == 1 else ""))  # ... men kommande matcher närmast först
        tasks.sort(key=lambda t: t[3] not in TOP)  # toppligorna helt klara före övriga
        log.append(f"Uppgifter: {len(tasks)} ({sum(1 for t in tasks if t[2] == 'box')} box score, {sum(1 for t in tasks if t[2] == 'odds')} odds)")
        for pri, d, kind, code, mid in tasks:
            L = state["leagues"][code]
            e = L["seen"].get(mid, [])
            try:
                if kind == "stats":
                    cstats[code][mid] = parse_stats(api(f"/statistics/{mid}"))
                    continue
                if kind == "ev":
                    ev = parse_match(api(f"/matches/{mid}"))
                    if ev:
                        evs[code][mid] = ev
                    continue
                if kind == "prev":
                    Q = state["prev"][code]
                    e = Q["seen"].get(mid, [])
                    rows = parse_box(mid, d, api(f"/box-score/{mid}"), e[2] if len(e) > 2 else None)
                    prevraw[code] = [r for r in prevraw[code] if r[0] != mid] + rows
                    Q["done"].append(mid)
                    continue
                if kind == "box":
                    rows = parse_box(mid, d, api(f"/box-score/{mid}"), e[2] if len(e) > 2 else None)
                    if rows:
                        raws[code] = [r for r in raws[code] if r[0] != mid] + rows
                    if mid not in L["done"]:
                        L["done"].append(mid)
                else:
                    o = parse_odds(api("/odds", matchId=mid))
                    if o:
                        odds[code][mid] = keep_first(odds[code].get(mid), {"d": d, "h": e[2] if len(e) > 2 else "", "a": e[3] if len(e) > 3 else "",
                                                                          "t": now.strftime("%Y-%m-%dT%H:%M"), "o": o})
                    if pri != 1 and mid not in L["odds_done"]:
                        L["odds_done"].append(mid)  # spelade matcher hämtas bara en gång
            except RuntimeError as ex:
                fails = L.setdefault("fail", {})
                fails[kind + mid] = fails.get(kind + mid, 0) + 1
                if fails[kind + mid] >= 3:
                    if kind == "ev":
                        evs[code][mid] = {"fail": True}
                    else:
                        (L["done"] if kind == "box" else L["odds_done"]).append(mid)
                if len(log) < 60:
                    log.append(f"{code} {kind} {mid}: {ex}")
    except OutOfBudget:
        log.append("Dagens anropskvot är slut, fortsätter nästa körning.")
    finally:
        for code, L in state.get("leagues", {}).items():
            raw = raws[code] if code in raws else load(f"raw-{code}.json", [])
            save(f"raw-{code}.json", raw)
            save(f"{code}.json", aggregate(code, raw))
            if code in odds:
                save(f"odds-{code}.json", odds[code])
        for code, rows in prevraw.items():
            save(f"raw-{code}-prev.json", rows)
        for code, st in (locals().get("cstats") or {}).items():
            save(f"stats-{code}.json", st)
        for code, E in (locals().get("evs") or {}).items():
            save(f"events-{code}.json", E)
        left = {c: sum(1 for m, e in L["seen"].items() if e[1] and m not in set(L["done"]))
                for c, L in state.get("leagues", {}).items()}
        oleft = {c: sum(1 for m, e in L["seen"].items() if e[1] and m not in set(L.get("odds_done", [])))
                 for c, L in state.get("leagues", {}).items()}
        state["updated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        state["calls"] = calls
        state["budget"] = {"day": today.isoformat(), "used": calls}
        save("state.json", state)
        write_upcoming(state, today)
        try:
            build_cups(state, today)
        except Exception as ex:  # cupfilerna får inte stoppa resten
            print("Varning: cupfiler", ex)
        save("index.json", {"updated": state["updated"], "season": season,
                            "leagues": {c: {"done": len(L["done"]), "left": left.get(c, 0),
                                            "odds": len(L.get("odds_done", [])), "odds_left": oleft.get(c, 0),
                                            **({"prev": len(state["prev"][c]["done"]), "prev_left": len(state["prev"][c]["seen"]) - len(state["prev"][c]["done"])}
                                               if c in state.get("prev", {}) else {})}
                                        for c, L in state.get("leagues", {}).items()}})
        for line in log:
            print(line)
        print(f"Anrop i dag: {calls}. Kvar box score: {sum(left.values())}, odds: {sum(oleft.values())}")


def probe2():
    """Visar vad /events och /matches/{id} innehåller (minuter, matchtryck, halvlekar). Sparar inget."""
    global limit
    limit = 12
    import collections
    state = load("state.json", {})
    mids = [m for _, m in sorted(((e[0], m) for m, e in state["leagues"]["E0"]["seen"].items() if e[1]), reverse=True)[:2]]
    for mid in mids:
        for path in (f"/events/{mid}", f"/matches/{mid}", f"/statistics/{mid}"):
            try:
                j = api(path)
            except Exception as e:
                print("PROBE2", path, "fel", e)
                continue
            js = json.dumps(j, ensure_ascii=False)
            print("PROBE2", path, "längd", len(js), "typ", type(j).__name__)
            if isinstance(j, list) and j and isinstance(j[0], dict):
                print("PROBE2 nycklar", list(j[0].keys())[:40])
                if "type" in j[0]:
                    print("PROBE2 typer", dict(collections.Counter(str(x.get("type")) for x in j)))
            elif isinstance(j, dict):
                print("PROBE2 nycklar", list(j.keys())[:40])
            print("PROBE2 exempel", js[:1500])


if __name__ == "__main__":
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "probe2":
            probe2()
        elif len(sys.argv) > 1 and sys.argv[1] == "probe":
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
