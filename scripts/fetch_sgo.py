"""Spelarodds (målgörare, skott, skott på mål, kort) från SportsGameOdds, licensierad odds-API.

Gratisnivån räknar varje match som ett objekt (2 500 per månad), så skriptet hämtar bara matcher som
startar inom SGO_HOURS timmar i topp 5-ligorna och Champions/Europa League, en gång per körning.
Resultatet sparas per dag i docs/data/sgo/ så att vi efter en testvecka kan jämföra spelbolagens
målgörarchans med modellens och med utfallen.

Lägen: probe (skriver ut svarets struktur i loggen, sparar inget) och main (standard).
"""
import datetime as dt, json, os, sys, time, urllib.parse, urllib.request

KEY = os.environ.get("SPORTSGAMEODDS_KEY", "")
BASE = "https://api.sportsgameodds.com/v2"
# Gratisnivån har bara Champions League (fotboll); övriga kräver Rookie-planen. Välj ligor med SGO_LEAGUES.
LEAGUES = {"EPL": "E0", "LA_LIGA": "SP1", "IT_SERIE_A": "I1", "BUNDESLIGA": "D1", "FR_LIGUE_1": "F1",
           "UEFA_CHAMPIONS_LEAGUE": "CL", "UEFA_EUROPA_LEAGUE": "EL"}
BOOKS = ["unibet", "pinnacle", "betsson", "leovegas", "bet365", "williamhill", "betfairexchange"]
HOURS = int(os.environ.get("SGO_HOURS") or 30)
MAX_OBJ = int(os.environ.get("SGO_MAX") or 60)
OUT = os.path.join(os.path.dirname(__file__), "..", "docs", "data", "sgo")


def get(path, **q):
    q["apiKey"] = KEY
    url = BASE + path + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": "iw-bet/1.0"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r), dict(r.headers)
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode("utf-8", "replace")
            if e.code == 429 and i < 2:
                time.sleep(10)
                continue
            raise RuntimeError(f"HTTP {e.code} {path}: {body}")
    raise RuntimeError("för många försök")


def dec(o):
    """Amerikanska odds ('+120', '-150') till decimala."""
    try:
        v = float(str(o).replace("+", ""))
    except (TypeError, ValueError):
        return None
    if v == 0:
        return None
    return round(1 + v / 100, 3) if v > 0 else round(1 + 100 / -v, 3)


def probe():
    j, h = get("/events", leagueID=os.environ.get("SGO_LEAGUE") or "UEFA_CHAMPIONS_LEAGUE", oddsAvailable="true", limit=2)
    print("NYCKLAR", list(j.keys()), "nextCursor" in j, {k: v for k, v in h.items() if "limit" in k.lower() or "rate" in k.lower()})
    for e in (j.get("data") or [])[:2]:
        print("EVENT-NYCKLAR", list(e.keys()))
        print("TEAMS", json.dumps(e.get("teams"), ensure_ascii=False)[:600])
        print("STATUS", json.dumps(e.get("status"), ensure_ascii=False)[:600])
        od = e.get("odds") or {}
        print("ANTAL ODDS", len(od))
        stats, books, bt = {}, {}, {}
        for k, o in od.items():
            stats[o.get("statID")] = stats.get(o.get("statID"), 0) + 1
            bt[(o.get("statID"), o.get("betTypeID"), o.get("periodID"), "spelare" if o.get("playerID") or "_1_" in str(o.get("statEntityID")) else o.get("statEntityID"))] = 1
            for b in (o.get("byBookmaker") or {}):
                books[b] = books.get(b, 0) + 1
        print("STATS", stats)
        print("BOLAG", books)
        print("MARKNADER", sorted(map(str, bt))[:120])
        ex = [o for o in od.values() if o.get("statID") == "points" and "_1_" in str(o.get("statEntityID"))][:1]
        print("EXEMPEL", json.dumps(ex, ensure_ascii=False)[:2000])
        print("PLAYERS", json.dumps(dict(list((e.get("players") or {}).items())[:2]), ensure_ascii=False)[:800])


def main():
    now = dt.datetime.now(dt.timezone.utc)
    before = (now + dt.timedelta(hours=HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    used, out = 0, {}
    want = (os.environ.get("SGO_LEAGUES") or "UEFA_CHAMPIONS_LEAGUE").split(",")
    for lid, code in LEAGUES.items():
        if lid not in want:
            continue
        cursor = None
        while used < MAX_OBJ:
            q = dict(leagueID=lid, oddsAvailable="true", startsAfter=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                     startsBefore=before, limit=min(10, MAX_OBJ - used))
            if cursor:
                q["cursor"] = cursor
            try:
                j, _ = get("/events", **q)
            except RuntimeError as e:
                print("Fel", lid, e)
                break
            ev = j.get("data") or []
            used += len(ev)
            for e in ev:
                rec = parse_event(e, code)
                if rec:
                    out[e.get("eventID")] = rec
            cursor = j.get("nextCursor")
            if not cursor or not ev:
                break
    print(f"{len(out)} matcher, {used} objekt använda")
    if not out:
        return
    os.makedirs(OUT, exist_ok=True)
    day = now.astimezone(dt.timezone(dt.timedelta(hours=1))).strftime("%Y-%m-%d")
    path = os.path.join(OUT, day + ".json")
    old = json.load(open(path)) if os.path.exists(path) else {}
    for k, v in out.items():
        if k in old:
            v["first"] = old[k].get("first") or old[k].get("t")
        else:
            v["first"] = v["t"]
        old[k] = v
    json.dump(old, open(path, "w"), ensure_ascii=False, separators=(",", ":"))
    idx = sorted(f[:-5] for f in os.listdir(OUT) if f.endswith(".json") and f[0].isdigit())
    json.dump({"days": idx, "updated": now.strftime("%Y-%m-%dT%H:%M:%SZ")}, open(os.path.join(OUT, "index.json"), "w"))


def name_of(t):
    n = (t or {}).get("names") or {}
    return n.get("long") or n.get("medium") or n.get("short") or (t or {}).get("teamID")


def parse_event(e, code):
    """Sparar per spelare och marknad: rättvist odds enligt SGO, deras konsensus och utvalda bolag."""
    teams = e.get("teams") or {}
    st = e.get("status") or {}
    players = e.get("players") or {}
    rec = {"lg": code, "h": name_of(teams.get("home")), "a": name_of(teams.get("away")),
           "start": st.get("startsAt"), "t": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "p": {}}
    for o in (e.get("odds") or {}).values():
        pid = o.get("playerID") or o.get("statEntityID")
        if not pid or pid in ("home", "away", "all") or o.get("periodID") not in ("game", "reg"):
            continue
        if o.get("sideID") not in ("yes", "over"):
            continue
        stat, bt = o.get("statID"), o.get("betTypeID")
        line = o.get("bookOverUnder") or o.get("fairOverUnder")
        mk = stat + ("" if bt == "yn" else "@" + str(line))
        tid = (players.get(pid) or {}).get("teamID")
        side = "h" if tid and tid == (teams.get("home") or {}).get("teamID") else "a" if tid and tid == (teams.get("away") or {}).get("teamID") else None
        pl = rec["p"].setdefault(pid, {"n": (players.get(pid) or {}).get("name") or pid, "s": side, "m": {}})
        row = {"fair": dec(o.get("fairOdds")), "book": dec(o.get("bookOdds"))}
        for b, v in (o.get("byBookmaker") or {}).items():
            if b in BOOKS and v.get("available", True):
                row[b] = dec(v.get("odds"))
        pl["m"][mk] = row
    return rec if rec["p"] else None


if __name__ == "__main__":
    if not KEY:
        print("SPORTSGAMEODDS_KEY saknas.")
        sys.exit(0)
    probe() if len(sys.argv) > 1 and sys.argv[1] == "probe" else main()
