#!/usr/bin/env python3
"""Hämtar matchdata från football-data.co.uk och sparar den som kompakt JSON i docs/data.

Körs varje natt av GitHub-flödet .github/workflows/update-data.yml.
Bara standardbiblioteket används, så inget behöver installeras.
"""
import csv
import datetime as dt
import io
import json
import os
import sys
import time
import urllib.request

BASE = "https://www.football-data.co.uk"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "data")

# Ligor med full matchstatistik (hörnor, kort, skott, xG) och odds.
MAIN = {
    "E0": "Premier League", "E1": "Championship", "E2": "League One", "E3": "League Two",
    "EC": "National League", "SC0": "Skotska Premiership", "SC1": "Skotska Championship",
    "SC2": "Skotska League One", "SC3": "Skotska League Two", "D1": "Bundesliga",
    "D2": "2. Bundesliga", "I1": "Serie A", "I2": "Serie B", "SP1": "La Liga", "SP2": "La Liga 2",
    "F1": "Ligue 1", "F2": "Ligue 2", "N1": "Eredivisie", "B1": "Belgiska ligan",
    "P1": "Primeira Liga", "T1": "Süper Lig", "G1": "Grekiska ligan",
}
# Ligor där football-data.co.uk bara har resultat och odds (ingen hörn- eller kortstatistik).
EXTRA = {"SWE": "Allsvenskan", "NOR": "Eliteserien", "DNK": "Superligaen", "FIN": "Veikkausliiga"}

# Ordningen på fälten i varje match i JSON-filerna. Sidan använder samma lista.
COLS = ["d", "h", "a", "hg", "ag", "ref", "hx", "ax", "hs", "as", "hst", "ast", "hf", "af",
        "hc", "ac", "hy", "ay", "hr", "ar", "oh", "od", "oa", "oo", "ou", "hth", "hta"]


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "valuebetting-data/1.0 (personal use)"})
    with urllib.request.urlopen(req, timeout=90) as r:
        raw = r.read()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def read_rows(text):
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        out.append({(k or "").strip(): (v or "").strip() for k, v in r.items() if k})
    return out


def num(v):
    if v is None or v == "":
        return None
    try:
        x = float(str(v).replace(",", "."))
    except ValueError:
        return None
    return int(x) if x.is_integer() else round(x, 3)


def pick(r, *keys):
    for k in keys:
        x = num(r.get(k))
        if x is not None:
            return x
    return None


def pdate(s):
    try:
        d, m, y = (s or "").split("/")[:3]
        y = int(y[:4])
        if y < 100:
            y += 2000
        return f"{y:04d}-{int(m):02d}-{int(d):02d}"
    except (ValueError, AttributeError):
        return ""


def to_match(r):
    return [
        pdate(r.get("Date")), r.get("HomeTeam") or r.get("Home"), r.get("AwayTeam") or r.get("Away"),
        pick(r, "FTHG", "HG"), pick(r, "FTAG", "AG"), r.get("Referee", ""),
        pick(r, "HxG"), pick(r, "AxG"), pick(r, "HS"), pick(r, "AS"), pick(r, "HST"), pick(r, "AST"),
        pick(r, "HF"), pick(r, "AF"), pick(r, "HC"), pick(r, "AC"), pick(r, "HY"), pick(r, "AY"),
        pick(r, "HR"), pick(r, "AR"),
        pick(r, "AvgCH", "AvgH", "B365CH", "B365H", "PSCH"),
        pick(r, "AvgCD", "AvgD", "B365CD", "B365D", "PSCD"),
        pick(r, "AvgCA", "AvgA", "B365CA", "B365A", "PSCA"),
        pick(r, "AvgC>2.5", "Avg>2.5", "B365C>2.5", "B365>2.5"),
        pick(r, "AvgC<2.5", "Avg<2.5", "B365C<2.5", "B365<2.5"),
        pick(r, "HTHG"), pick(r, "HTAG"),
    ]


def played(rows):
    ms = [to_match(r) for r in rows]
    return [m for m in ms if m[0] and m[1] and m[2] and m[3] is not None and m[4] is not None]


def season_code(today):
    y = today.year if today.month >= 7 else today.year - 1
    return f"{y % 100:02d}{(y + 1) % 100:02d}"


def to_fixture(r):
    return {
        "div": r.get("Div", ""), "d": pdate(r.get("Date")), "t": r.get("Time", ""),
        "h": r.get("HomeTeam", ""), "a": r.get("AwayTeam", ""), "ref": r.get("Referee", ""),
        "oh": pick(r, "AvgH", "B365H", "MaxH"), "od": pick(r, "AvgD", "B365D", "MaxD"),
        "oa": pick(r, "AvgA", "B365A", "MaxA"), "oo": pick(r, "Avg>2.5", "B365>2.5"),
        "ou": pick(r, "Avg<2.5", "B365<2.5"),
        "ph": pick(r, "PSH"), "pd": pick(r, "PSD"), "pa": pick(r, "PSA"),
        "mh": pick(r, "MaxH"), "md": pick(r, "MaxD"), "ma": pick(r, "MaxA"),
        "mo": pick(r, "Max>2.5"), "mu": pick(r, "Max<2.5"),
    }


def write_json(name, obj):
    path = os.path.join(OUT, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def old_index():
    try:
        with open(os.path.join(OUT, "index.json"), encoding="utf-8") as f:
            return {x["code"]: x for x in json.load(f).get("leagues", [])}
    except (OSError, ValueError):
        return {}


def main():
    os.makedirs(OUT, exist_ok=True)
    today = dt.date.today()
    season = season_code(today)
    prev = old_index()
    leagues, errors = [], []

    def save_league(code, name, matches, src):
        write_json(f"{code}.json", {"code": code, "name": name, "cols": COLS, "matches": matches})
        leagues.append({"code": code, "name": name, "n": len(matches),
                        "last": max((m[0] for m in matches), default=""), "src": src})

    for code, name in MAIN.items():
        url = f"{BASE}/mmz4281/{season}/{code}.csv"
        try:
            ms = played(read_rows(get(url)))
            if not ms:
                raise ValueError("inga spelade matcher")
            save_league(code, name, ms, url)
        except Exception as e:  # behåll förra versionen om hämtningen misslyckas
            errors.append(f"{code}: {e}")
            if code in prev:
                leagues.append(prev[code])
        time.sleep(1)

    for code, name in EXTRA.items():
        url = f"{BASE}/new/{code}.csv"
        try:
            rows = read_rows(get(url))
            latest = max(r.get("Season", "") for r in rows)
            ms = played([r for r in rows if r.get("Season", "") == latest])
            if not ms:
                raise ValueError("inga spelade matcher")
            save_league(code, f"{name} {latest}", ms, url)
        except Exception as e:
            errors.append(f"{code}: {e}")
            if code in prev:
                leagues.append(prev[code])
        time.sleep(1)

    try:
        fx = [to_fixture(r) for r in read_rows(get(f"{BASE}/fixtures.csv"))]
        since = (today - dt.timedelta(days=1)).isoformat()
        fx = [f for f in fx if f["d"] and f["d"] >= since and f["h"] and f["a"]]
        write_json("fixtures.json", fx)
    except Exception as e:
        errors.append(f"fixtures: {e}")

    write_json("index.json", {
        "updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "season": season, "source": BASE, "leagues": leagues, "errors": errors,
    })
    print(f"Klart: {len(leagues)} ligor, {sum(x['n'] for x in leagues)} matcher.")
    for e in errors:
        print("Varning:", e)
    if not leagues:
        sys.exit(1)


if __name__ == "__main__":
    main()
