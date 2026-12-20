"""Tabella degli arbitri con lo storico lungo (archivio Transfermarkt, dal 2012) per il sito.
Per ogni arbitro: somma dei "rapporti" partita per partita (gialli della partita / media del
campionato in quel momento) e numero di partite, con le stagioni vecchie che pesano meno (si
dimezzano ogni anno). Il sito ci aggiunge la stagione in corso dalla sua cache (logic/referees.py).
Da rifare ogni estate, dopo aver aggiornato l'archivio con tm_load.py.
Uso, dalla cartella del progetto:
    venv/bin/python tools/studio_cartellini/tm_arbitri.py                 -> logic/arbitri_storico.json
    venv/bin/python tools/studio_cartellini/tm_arbitri.py --fino 2024 --out FILE   (per le prove)
    --dal 2024 --senza-dimezzare: solo una stagione, come la cache del sito (per le prove)"""
import argparse, csv, gzip, json, os, sys
from collections import defaultdict
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tm_load import TM_DIR, HALF_DAYS

# codici Transfermarkt -> codici football-data del sito
CODES = {"IT1": "SA", "GB1": "PL", "ES1": "PD", "L1": "BL1", "FR1": "FL1", "NL1": "DED", "PO1": "PPL"}

ap = argparse.ArgumentParser()
ap.add_argument("--fino", type=int, default=9999, help="ultima stagione inclusa (2024 = 2024-25)")
ap.add_argument("--dal", type=int, default=0)
ap.add_argument("--senza-dimezzare", action="store_true")
ap.add_argument("--out", default="logic/arbitri_storico.json")
args = ap.parse_args()

rd = lambda n: csv.DictReader(gzip.open(os.path.join(TM_DIR, f"{n}.csv.gz"), "rt", encoding="utf-8"))
G = {}
for x in rd("games"):
    s = int(x["season"])
    if x["competition_id"] in CODES and x["date"] and s <= args.fino:
        G[x["game_id"]] = (date.fromisoformat(x["date"]), s, CODES[x["competition_id"]], (x["referee"] or "").strip())
Y = defaultdict(int)
seen = set()
for x in rd("appearances"):
    if x["game_id"] in G:
        seen.add(x["game_id"])
        Y[x["game_id"]] += min(int(x["yellow_cards"] or 0), 1)

half = float("inf") if args.senza_dimezzare else HALF_DAYS
lg = defaultdict(lambda: [0.0, 0.0, None])        # campionato: gialli, partite, ultima data
refs = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, None]))  # campionato -> arbitro -> rapporti, partite, data


def decay(s, d):
    if s[2] is not None and half != float("inf"):
        f = 0.5 ** ((d - s[2]).days / half); s[0] *= f; s[1] *= f
    s[2] = d


for gid in sorted((g for g in G if g in seen), key=lambda g: G[g][0]):
    d, season, code, ref = G[gid]
    L = lg[code]; decay(L, d)
    avg = L[0] / L[1] if L[1] > 30 else None
    if ref and avg and season >= args.dal:
        r = refs[code][ref]; decay(r, d)
        r[0] += Y[gid] / avg; r[1] += 1
    L[0] += Y[gid]; L[1] += 1

out = {}
for code, L in lg.items():
    until = L[2]
    table = {}
    for name, r in refs[code].items():
        decay(r, until)
        if r[1] >= 0.5:
            table[name] = [round(r[0], 3), round(r[1], 3)]
    out[code] = {"until": until.isoformat(), "half_days": None if half == float("inf") else half, "refs": table}
    print(code, "fino al", until, "arbitri", len(table))
json.dump(out, open(args.out, "w"), ensure_ascii=False, sort_keys=True, indent=0)
print("scritto", args.out, os.path.getsize(args.out), "byte")
