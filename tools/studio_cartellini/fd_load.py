"""Carica i CSV di football-data (25 anni) in righe pulite. Uso: import fd_load; fd_load.load(cartella)."""
import csv, glob, io, os
from datetime import datetime

# Da avviare dalla cartella del progetto. I dati non vanno su GitHub (data/ è escluso).
CSV_DIR = "data/storico_fd"
WORK_DIR = "data/studio_cartellini"
os.makedirs(WORK_DIR, exist_ok=True)


def _int(v):
    v = (v or "").strip()
    try:
        return int(float(v))
    except ValueError:
        return None


def _float(v):
    try:
        return float((v or "").strip())
    except ValueError:
        return None


def _date(v):
    v = (v or "").strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            pass
    return None


def load(folder):
    out = []
    for f in sorted(glob.glob(os.path.join(folder, "*.csv"))):
        div, s = os.path.basename(f)[:-4].split("_")
        raw = open(f, "rb").read().decode("latin-1").lstrip("﻿")
        for r in csv.DictReader(io.StringIO(raw)):
            if not r.get("HomeTeam"):
                continue
            hy, ay = _int(r.get("HY")), _int(r.get("AY"))
            d = _date(r.get("Date"))
            if hy is None or ay is None or d is None:
                continue
            oh = _float(r.get("AvgH")) or _float(r.get("BbAvH")) or _float(r.get("B365H"))
            od = _float(r.get("AvgD")) or _float(r.get("BbAvD")) or _float(r.get("B365D"))
            oa = _float(r.get("AvgA")) or _float(r.get("BbAvA")) or _float(r.get("B365A"))
            out.append({"div": div, "season": 2000 + int(s[:2]), "date": d,
                        "home": r["HomeTeam"].strip(), "away": r["AwayTeam"].strip(),
                        "hg": _int(r.get("FTHG")), "ag": _int(r.get("FTAG")),
                        "hy": hy, "ay": ay, "hr": _int(r.get("HR")) or 0, "ar": _int(r.get("AR")) or 0,
                        "hf": _int(r.get("HF")), "af": _int(r.get("AF")),
                        "ref": (r.get("Referee") or "").strip() or None,
                        "oh": oh, "od": od, "oa": oa})
    return out
