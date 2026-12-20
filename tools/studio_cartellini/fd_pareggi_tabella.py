"""Pareggi di ogni squadra, stagione per stagione, nei 5 grandi campionati, Eredivisie, Portogallo e Championship (football-data.co.uk, dal
2000-01) per la pagina Martingala: logic/pareggi_storico.json. La stagione in corso la aggiunge il
sito dalla sua cache. Da rifare ogni estate dopo scarica.py.
Uso, dalla cartella del progetto: venv/bin/python tools/studio_cartellini/fd_pareggi_tabella.py [--nomi]"""
import csv, glob, io, json, os, sys
from collections import defaultdict
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fd_load import CSV_DIR

DIVS = {"E0": "PL", "I1": "SA", "SP1": "PD", "D1": "BL1", "F1": "FL1", "N1": "DED", "P1": "PPL", "E1": "ELC"}
today = date.today()
current = today.year if today.month >= 7 else today.year - 1  # anno d'inizio della stagione in corso

out = {code: {} for code in DIVS.values()}
names_now = defaultdict(set)
for f in sorted(glob.glob(os.path.join(CSV_DIR, "*.csv"))):
    div, s = os.path.basename(f)[:-4].split("_")
    if div not in DIVS:
        continue
    year = 2000 + int(s[:2]) if int(s[:2]) < 50 else 1900 + int(s[:2])
    raw = open(f, "rb").read().decode("latin-1").lstrip("﻿")
    agg = defaultdict(lambda: [0, 0])
    for r in csv.DictReader(io.StringIO(raw)):
        if r.get("FTR") not in ("H", "D", "A") or not r.get("HomeTeam"):
            continue
        for t in (r["HomeTeam"].strip(), r["AwayTeam"].strip()):
            agg[t][0] += r["FTR"] == "D"; agg[t][1] += 1
    if year >= current:
        names_now[DIVS[div]].update(agg)
        continue
    for t, v in agg.items():
        out[DIVS[div]].setdefault(t, {})[str(year)] = v

if "--nomi" in sys.argv:
    for code, ns in names_now.items():
        print(code, sorted(ns))
    sys.exit()
path = "logic/pareggi_storico.json"
json.dump({"until": current - 1, "leagues": out}, open(path, "w"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
print("scritto", path, os.path.getsize(path), "byte; stagioni fino al", current - 1)
