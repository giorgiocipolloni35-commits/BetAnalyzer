"""Prezzo dei giocatori (Transfermarkt) dalla tabella player_market_values, con la data.

Gli id della tabella non sono quelli delle rose football-data: si abbina per nome, e solo
quando non ci sono dubbi. Meglio nessun prezzo che quello di un altro giocatore.
"""
import logging
import sqlite3
from functools import lru_cache

from scraper.sofascore_details import _team_similarity, same_person
from scraper.sofascore_missing import norm_name

logger = logging.getLogger(__name__)

DB_PATH = "data/betanalyzer.db"
MONTHS = ("gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic")


def format_eur(value) -> str:
    """35000000 -> "€35M", 2500000 -> "€2,5M", 800000 -> "€800K"."""
    if value >= 1_000_000:
        return "€" + f"{value / 1_000_000:.1f}".removesuffix(".0").replace(".", ",") + "M"
    return f"€{value / 1_000:.0f}K" if value >= 1_000 else f"€{value}"


def month_label(updated_at) -> str:
    """"2026-05-23 13:37:44" -> "mag 2026"."""
    try:
        return f"{MONTHS[int(updated_at[5:7]) - 1]} {int(updated_at[:4])}"
    except (TypeError, ValueError, IndexError):
        return "data ignota"


def _drop_wrong(rows):
    """La ricerca su Transfermarkt a volte ha preso un altro giocatore: "Nicolas" del Pisa ha
    la scheda di Courtois. Se due nomi diversi hanno la stessa scheda, vale solo quello
    completo; se sono completi tutti e due non si sa di chi è, e non vale nessuno."""
    by_card = {}
    for r in rows:
        by_card.setdefault(r["tm_id"], []).append(r)
    kept = []
    for group in by_card.values():
        if len({r["norm"] for r in group}) > 1:
            full = [r for r in group if " " in r["norm"]]
            group = full if len({r["norm"] for r in full}) == 1 else []
        kept += group
    return kept


def load_values(db_path=None) -> list:
    try:
        conn = sqlite3.connect(db_path or DB_PATH, timeout=30)
        try:
            found = conn.execute("SELECT name, team, tm_id, market_value_eur, updated_at "
                                 "FROM player_market_values WHERE market_value_eur > 0").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning("Prezzi dei giocatori non letti: %s", e)
        return []
    return _drop_wrong([{"norm": norm_name(n), "name": n, "team": t or "", "tm_id": i,
                         "value": v, "updated_at": u} for n, t, i, v, u in found])


@lru_cache(maxsize=4096)
def _same_team(a, b) -> bool:
    return _team_similarity(a, b) >= 0.8


def find_price(name, teams, rows):
    """{"text", "date", "value"} oppure None. teams: i nomi della squadra di oggi."""
    norm = norm_name(name)
    if not norm:
        return None
    clubs = {c for c in {r["team"] for r in rows} if any(t and _same_team(t, c) for t in teams)}
    here = [r for r in rows if r["team"] in clubs]
    hits = [r for r in here if r["norm"] == norm]
    if not hits and " " in norm:   # ha cambiato squadra: serve nome e cognome uguali
        hits = [r for r in rows if r["norm"] == norm]
    if not hits and " " in norm:   # stessa squadra, nome scritto in un altro modo. Il solo
        # nome di battesimo non basta: "Gabriel" (Magalhães) prendeva il prezzo di Gabriel Jesus
        hits = [r for r in here if " " in r["norm"] and same_person(name, r["name"])]
    if len({(r["value"], r["norm"]) for r in hits}) != 1:
        return None
    best = max(hits, key=lambda r: r["updated_at"] or "")
    return {"text": format_eur(best["value"]), "date": month_label(best["updated_at"]),
            "value": best["value"]}
