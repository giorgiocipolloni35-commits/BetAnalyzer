"""Squadre "pareggione": pareggi di quest'anno, della stagione scorsa, delle ultime 5 e dal 2000.

Cosa dicono 25 anni dei 5 grandi campionati (tools/studio_cartellini/fd_pareggi.py):
- i pareggi dell'andata non dicono niente sul ritorno (correlazione 0,00 su 2.510 casi);
- della stagione scorsa si ripete il 15% dello scarto dalla media, delle ultime 3 il 31%, delle
  ultime 5 il 49%.
Sulle singole partite (fd_pareggi_partita.py, imparato 1999-2014, provato 2015-2026) la tendenza
pesa 0,60 e la stagione in corso il 5% dello scarto per squadra: conta, ma pochissimo.
"""
import json, os, re, unicodedata
from functools import lru_cache

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pareggi_storico.json")
# quanto dello scarto dalla media si ripete, secondo quante stagioni passate ci sono (su 5)
CARRY = {0: 0.0, 1: 0.15, 2: 0.23, 3: 0.31, 4: 0.40, 5: 0.49}
W_HIST, W_NOW = 0.60, 0.05  # peso dello storico e della stagione in corso (dalla 5a partita)

# Nomi del sito (football-data.org) -> nomi dello storico (football-data.co.uk), dove non basta
# togliere FC, Calcio e simili
ALIAS = {
    "Manchester United FC": "Man United", "Manchester City FC": "Man City",
    "Nottingham Forest FC": "Nott'm Forest", "Brighton & Hove Albion FC": "Brighton",
    "Wolverhampton Wanderers FC": "Wolves", "West Ham United FC": "West Ham",
    "Sheffield United FC": "Sheffield United", "Leicester City FC": "Leicester",
    "Borussia Mönchengladbach": "M'gladbach", "Eintracht Frankfurt": "Ein Frankfurt",
    "1. FC Köln": "FC Koln", "FC Bayern München": "Bayern Munich", "Bayer 04 Leverkusen": "Leverkusen",
    "Borussia Dortmund": "Dortmund", "1. FC Heidenheim 1846": "Heidenheim", "FC St. Pauli 1910": "St Pauli",
    "Holstein Kiel": "Holstein Kiel", "Hamburger SV": "Hamburg", "VfL Bochum 1848": "Bochum", "VfL Wolfsburg": "Wolfsburg",
    "Paris Saint-Germain FC": "Paris SG", "Paris FC": "Paris FC", "Olympique Lyonnais": "Lyon",
    "Olympique de Marseille": "Marseille", "Racing Club de Lens": "Lens", "Stade Brestois 29": "Brest",
    "Stade Rennais FC 1901": "Rennes", "RC Strasbourg Alsace": "Strasbourg", "ES Troyes AC": "Troyes",
    "AS Saint-Étienne": "St Etienne", "FC Internazionale Milano": "Inter", "AC Milan": "Milan",
    "Hellas Verona FC": "Verona", "AC Pisa 1909": "Pisa",
    "Athletic Club": "Ath Bilbao", "Club Atlético de Madrid": "Ath Madrid", "Real Betis Balompié": "Betis",
    "RC Celta de Vigo": "Celta", "RCD Espanyol de Barcelona": "Espanol", "RC Deportivo La Coruña": "La Coruna",
    "Real Racing Club de Santander": "Santander", "Real Sociedad de Fútbol": "Sociedad",
    "Rayo Vallecano de Madrid": "Vallecano", "Deportivo Alavés": "Alaves", "RCD Mallorca": "Mallorca",
    "Real Valladolid CF": "Valladolid", "UD Las Palmas": "Las Palmas", "Girona FC": "Girona",
    "NEC": "Nijmegen", "AZ": "AZ Alkmaar", "PSV": "PSV Eindhoven", "Fortuna Sittard": "For Sittard",
    "Feyenoord Rotterdam": "Feyenoord", "FC Twente '65": "Twente", "ADO Den Haag": "Den Haag",
    "SC Cambuur-Leeuwarden": "Cambuur", "Willem II Tilburg": "Willem II", "PEC Zwolle": "Zwolle",
    "AFC Ajax": "Ajax", "SBV Excelsior": "Excelsior", "Telstar 1963": "Telstar", "NAC Breda": "NAC Breda",
    "Sporting Clube de Portugal": "Sp Lisbon", "Sporting Clube de Braga": "Sp Braga",
    "Sport Lisboa e Benfica": "Benfica", "Vitória SC": "Guimaraes", "CF Estrela da Amadora": "Estrela",
    "CS Marítimo": "Maritimo", "Académico de Viseu FC": "Academico Viseu", "GD Estoril Praia": "Estoril",
    "FC Famalicão": "Famalicao", "Boavista FC": "Boavista", "SC Farense": "Farense",
    "Queens Park Rangers FC": "QPR", "West Bromwich Albion FC": "West Brom", "Preston North End FC": "Preston",
    "Real Oviedo": "Oviedo", "Sporting Clube de Gijón": "Sp Gijon", "Real Sporting de Gijón": "Sp Gijon",
}
_DROP = {"fc", "cf", "ac", "as", "sc", "ss", "ssc", "us", "afc", "bc", "cfc", "acf", "ud", "cd", "rc", "rcd",
         "calcio", "club", "de", "sv", "tsg", "fsv", "vfb", "vfl", "1", "ogc", "aj", "sco", "osc", "ca"}


def _norm(n):
    n = unicodedata.normalize("NFKD", n or "")
    n = "".join(c for c in n if not unicodedata.combining(c)).lower()
    return [w for w in re.sub(r"[^a-z0-9' ]", " ", n).split() if w not in _DROP and not w.isdigit()]


@lru_cache(maxsize=1)
def _table():
    try:
        return json.load(open(PATH, encoding="utf-8"))
    except (OSError, ValueError):
        return {"until": None, "leagues": {}}


def find_team(code, site_name):
    """Nome dello storico per una squadra del sito, o None."""
    teams = _table()["leagues"].get(code, {})
    if site_name in ALIAS and ALIAS[site_name] in teams:
        return ALIAS[site_name]
    words = _norm(site_name)
    hits = [t for t in teams if _norm(t) and all(w in words for w in _norm(t))]
    if len(hits) > 1:  # "Paris" e "Paris SG": il più lungo
        best = max(len(_norm(t)) for t in hits)
        hits = [t for t in hits if len(_norm(t)) == best]
    return hits[0] if len(hits) == 1 else None


def league_avg(code, last=5):
    t = _table(); until = t["until"]
    d = n = 0
    for seasons in t["leagues"].get(code, {}).values():
        for s, (dd, nn) in seasons.items():
            if until is not None and int(s) > until - last:
                d += dd; n += nn
    return d / n if n else 0.25


def team_row(code, site_name, draws_now, matches_now):
    """Una riga della tabella per una squadra del sito."""
    t = _table(); until = t["until"]
    name = find_team(code, site_name)
    seasons = t["leagues"].get(code, {}).get(name, {}) if name else {}
    L = league_avg(code)

    def pct(d, n):
        return round(100 * d / n, 1) if n else None

    last = seasons.get(str(until)) if until is not None else None
    five = [seasons[str(s)] for s in range(until - 4, until + 1) if str(s) in seasons] if until is not None else []
    d5, n5 = sum(x[0] for x in five), sum(x[1] for x in five)
    dall, nall = sum(x[0] for x in seasons.values()), sum(x[1] for x in seasons.values())
    trend = L + W_HIST * CARRY[len(five)] * ((d5 / n5 - L) if n5 else 0.0)
    if matches_now >= 5:
        trend += W_NOW * (draws_now / matches_now - L)
    return {
        "history_name": name,
        "now_draws": draws_now, "now_matches": matches_now, "now_pct": pct(draws_now, matches_now),
        "last_pct": pct(*last) if last else None, "last_draws": last[0] if last else None,
        "last_matches": last[1] if last else None,
        "five_pct": pct(d5, n5), "five_seasons": len(five), "five_draws": d5, "five_matches": n5,
        "all_pct": pct(dall, nall), "all_seasons": len(seasons), "all_draws": dall, "all_matches": nall,
        "trend_pct": round(100 * trend, 1), "league_pct": round(100 * L, 1),
    }
