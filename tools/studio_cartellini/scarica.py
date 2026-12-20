"""Scarica i CSV gratuiti di football-data.co.uk (gialli, falli, arbitro, quote) in data/storico_fd.
Salta i file già presenti. Una richiesta al secondo, per non pesare sul sito.
Uso, dalla cartella del progetto: venv/bin/python tools/studio_cartellini/scarica.py [prima_stagione]"""
import os, sys, time, urllib.request
from datetime import date

DIVISIONI = ["E0", "E1", "E2", "E3", "SC0", "SC1", "D1", "D2", "I1", "I2", "SP1", "SP2",
             "F1", "F2", "N1", "B1", "P1", "T1", "G1", "EC"]
DEST = "data/storico_fd"


def stagioni(prima=2000):
    oggi = date.today()
    ultima = oggi.year if oggi.month >= 7 else oggi.year - 1
    return [f"{y % 100:02d}{(y + 1) % 100:02d}" for y in range(prima, ultima + 1)]


def main():
    os.makedirs(DEST, exist_ok=True)
    prima = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    elenco = stagioni(prima)
    for s in elenco:
        for d in DIVISIONI:
            path = os.path.join(DEST, f"{d}_{s}.csv")
            # la stagione in corso si riscarica sempre, le altre solo se mancano
            if os.path.exists(path) and s != elenco[-1]:
                continue
            url = f"https://www.football-data.co.uk/mmz4281/{s}/{d}.csv"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                data = urllib.request.urlopen(req, timeout=30).read()
                if data[:3] == b"\xef\xbb\xbf" or b"," in data[:200]:
                    open(path, "wb").write(data)
                    print("ok", d, s, len(data))
            except Exception as e:
                print("manca", d, s, e)
            time.sleep(1)


if __name__ == "__main__":
    main()
