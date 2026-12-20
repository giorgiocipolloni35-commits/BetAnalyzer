"""Archivio pubblico Transfermarkt (github.com/dcaribou/transfermarkt-datasets): partite, presenze con
gialli/rossi/gol/minuti, formazioni e moduli dal 2012. Sta in data/transfermarkt (fuori da GitHub).
Per scaricarlo o aggiornarlo, dalla cartella del progetto: venv/bin/python tools/studio_cartellini/tm_load.py"""
import os, urllib.request

TM_DIR = "data/transfermarkt"
BASE = "https://pub-e682421888d945d684bcae8890b0ec20.r2.dev/data"
FILES = ["games", "appearances", "game_lineups", "game_events", "players", "competitions"]
# Serie A, Premier, Liga, Bundesliga, Ligue 1, Eredivisie, Primeira Liga
LEAGUES = {"IT1", "GB1", "ES1", "L1", "FR1", "NL1", "PO1"}
HALF_DAYS = 365.0  # le partite di un anno fa pesano la metà


class Dec:
    """Somma che si dimezza ogni HALF_DAYS giorni: a = eventi, b = partite (o minuti/90)."""
    __slots__ = ("a", "b", "t")

    def __init__(self):
        self.a = self.b = 0.0; self.t = None

    def get(self, d):
        if self.t is not None:
            f = 0.5 ** ((d - self.t).days / HALF_DAYS); self.a *= f; self.b *= f
        self.t = d
        return self.a, self.b


def download():
    os.makedirs(TM_DIR, exist_ok=True)
    for n in FILES:
        url = f"{BASE}/{n}.csv.gz"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        data = urllib.request.urlopen(req, timeout=300).read()
        open(os.path.join(TM_DIR, f"{n}.csv.gz"), "wb").write(data)
        print("ok", n, len(data))


if __name__ == "__main__":
    download()
