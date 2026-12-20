"""Severità dell'arbitro con lo storico lungo.

Il sito da solo conosce l'arbitro da circa una stagione e mezza: troppo poco per capire quanto è
severo, e infatti con quello storico il peso che gli diamo è già il massimo utile. Con le partite dal
2012 (archivio Transfermarkt, logic/arbitri_storico.json, le stagioni vecchie pesano meno) l'arbitro
si stima meglio e può pesare di più. Misurato su 61.680 squadre-partita (imparato 2013-2019, provato
2020-2025): tools/studio_cartellini/tm_arbitro_multiple.py.
La stagione in corso viene dalla cache del sito; quelle prima dalla tabella.
"""
import json, os, re, unicodedata
from datetime import date
from functools import lru_cache

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "arbitri_storico.json")
PRIOR = 5  # partite "medie" di prudenza, come prima


# Diminutivi inglesi: "Andy Madley" e "Andrew Madley" sono lo stesso arbitro
_NICK = {"andy": "andrew", "matt": "matthew", "sam": "samuel", "tom": "thomas", "chris": "christopher",
         "rob": "robert", "mike": "michael", "dave": "david", "tim": "timothy", "josh": "joshua",
         "ben": "benjamin", "tony": "anthony", "stu": "stuart", "jon": "jonathan", "jarred": "jarred"}


def _norm(n):
    n = unicodedata.normalize("NFKD", (n or "").replace("\xad", ""))
    n = "".join(c for c in n if not unicodedata.combining(c))
    n = re.sub(r"\s+", " ", re.sub(r"[^a-z ]", " ", n.lower())).strip()
    return " ".join(_NICK.get(w, w) for w in n.split())


@lru_cache(maxsize=1)
def _table():
    try:
        raw = json.load(open(PATH, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for code, d in raw.items():
        refs = {_norm(k): v for k, v in d["refs"].items()}
        out[code] = (date.fromisoformat(d["until"]), d.get("half_days"), refs)
    return out


def _find(refs, name):
    """Stesso nome, oppure tutte le parole del nome più corto nell'altro (nomi spagnoli e
    portoghesi scritti per intero o no), purché il candidato sia uno solo."""
    n = _norm(name)
    if not n:
        return None
    if n in refs:
        return refs[n]
    words = n.split()

    def same(k):
        kw = k.split()
        common = set(kw) & set(words)
        if len(common) < 2:
            return False
        # tutte le parole di uno dei due nomi, oppure il suo cognome ("Ricardo de Burgos" e
        # "De Burgos Bengoetxea")
        return any(set(x) <= common or x[-1] in common for x in (kw, words))

    hits = [v for k, v in refs.items() if same(k)]
    return hits[0] if len(hits) == 1 else None


def history(code, name, today=None):
    """(somma dei rapporti, partite) dell'arbitro prima della stagione in corso, già fatti
    "invecchiare" fino a oggi. None se non c'è."""
    t = _table().get(code)
    if not t or not name:
        return None
    until, half, refs = t
    v = _find(refs, name)
    if not v:
        return None
    f = 0.5 ** (max(0, ((today or date.today()) - until).days) / half) if half else 1.0
    return v[0] * f, v[1] * f


def multiplier(code, name, cur_cards_pm, cur_matches, league_avg, today=None):
    """Moltiplicatore dell'arbitro: storico lungo + stagione in corso, verso 1 con PRIOR partite.
    None se l'arbitro non è nella tabella (allora il sito usa il calcolo di prima)."""
    h = history(code, name, today)
    if h is None or not league_avg:
        return None
    r, n = h
    if cur_matches:
        r += cur_matches * (cur_cards_pm / league_avg); n += cur_matches
    return (r + PRIOR) / (n + PRIOR)
