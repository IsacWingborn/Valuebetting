#!/usr/bin/env python3
"""Hämtar tidigare säsonger från football-data.co.uk till docs/data/hist.

Avslutade säsonger hämtas bara en gång och sparas sedan i repot. Innevarande
säsong hämtas om varje gång, eftersom den växer. Varje match får fler oddskolumner
än sidans vanliga filer: snittodds och Pinnacle både före stängning (fredag
eftermiddag för helgmatcher) och vid stängning, samt bästa odds.
"""
import datetime as dt
import json
import os
import time

from fetch_data import BASE, EXTRA, MAIN, get, pdate, pick, read_rows, season_code

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "data", "hist")
SEASONS_BACK = 5

HCOLS = ["d", "h", "a", "hg", "ag", "hs", "as", "hst", "ast", "hc", "ac", "hy", "ay", "hr", "ar",
         "ah", "ad", "aa", "ch", "cd", "ca", "ph", "pd", "pa", "pch", "pcd", "pca",
         "mh", "md", "ma", "mch", "mcd", "mca", "ao", "au", "co", "cu", "pco", "pcu", "hth", "hta"]


def row(r):
    return [pdate(r.get("Date")), r.get("HomeTeam") or r.get("Home"), r.get("AwayTeam") or r.get("Away"),
            pick(r, "FTHG", "HG"), pick(r, "FTAG", "AG"),
            pick(r, "HS"), pick(r, "AS"), pick(r, "HST"), pick(r, "AST"), pick(r, "HC"), pick(r, "AC"),
            pick(r, "HY"), pick(r, "AY"), pick(r, "HR"), pick(r, "AR"),
            pick(r, "AvgH", "BbAvH"), pick(r, "AvgD", "BbAvD"), pick(r, "AvgA", "BbAvA"),
            pick(r, "AvgCH"), pick(r, "AvgCD"), pick(r, "AvgCA"),
            pick(r, "PSH"), pick(r, "PSD"), pick(r, "PSA"),
            pick(r, "PSCH"), pick(r, "PSCD"), pick(r, "PSCA"),
            pick(r, "MaxH", "BbMxH"), pick(r, "MaxD", "BbMxD"), pick(r, "MaxA", "BbMxA"),
            pick(r, "MaxCH"), pick(r, "MaxCD"), pick(r, "MaxCA"),
            pick(r, "Avg>2.5", "BbAv>2.5"), pick(r, "Avg<2.5", "BbAv<2.5"),
            pick(r, "AvgC>2.5"), pick(r, "AvgC<2.5"), pick(r, "PC>2.5"), pick(r, "PC<2.5"),
            pick(r, "HTHG"), pick(r, "HTAG")]


def played(rows):
    out = [row(r) for r in rows]
    return [m for m in out if m[0] and m[1] and m[2] and m[3] is not None and m[4] is not None]


def save(name, matches):
    with open(os.path.join(OUT, name), "w", encoding="utf-8") as f:
        json.dump({"cols": HCOLS, "matches": matches}, f, ensure_ascii=False, separators=(",", ":"))


def has_cols(name):
    """Sparad fil med alla nuvarande kolumner (äldre filer saknar halvtidsresultat och hämtas om)."""
    try:
        with open(os.path.join(OUT, name), encoding="utf-8") as f:
            return json.load(f).get("cols") == HCOLS
    except (OSError, ValueError):
        return False


def main():
    os.makedirs(OUT, exist_ok=True)
    cur = season_code(dt.date.today())
    y = int(cur[:2])
    seasons = [f"{(y - i) % 100:02d}{(y - i + 1) % 100:02d}" for i in range(SEASONS_BACK, -1, -1)]
    done, errors = [], []
    for code in MAIN:
        for s in seasons:
            name = f"{code}_{s}.json"
            if s != cur and os.path.exists(os.path.join(OUT, name)) and has_cols(name):
                done.append(name)
                continue
            try:
                ms = played(read_rows(get(f"{BASE}/mmz4281/{s}/{code}.csv")))
                if ms:
                    save(name, ms)
                    done.append(name)
            except Exception as e:  # äldre säsonger kan saknas för vissa ligor
                errors.append(f"{name}: {e}")
            time.sleep(1)
    for code in EXTRA:  # Norden: en fil med alla säsonger, delas upp per säsong
        try:
            rows = read_rows(get(f"{BASE}/new/{code}.csv"))
            ss = sorted({r.get("Season", "") for r in rows if r.get("Season")})[-(SEASONS_BACK + 1):]
            for s in ss:
                ms = played([r for r in rows if r.get("Season") == s])
                if ms:
                    name = f"{code}_{s.replace('/', '-')}.json"
                    save(name, ms)
                    done.append(name)
        except Exception as e:
            errors.append(f"{code}: {e}")
        time.sleep(1)
    with open(os.path.join(OUT, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "files": sorted(done), "errors": errors}, f, ensure_ascii=False, indent=0)
    print(f"Historik: {len(done)} filer, {len(errors)} fel")
    for e in errors:
        print("Varning:", e)


if __name__ == "__main__":
    main()
