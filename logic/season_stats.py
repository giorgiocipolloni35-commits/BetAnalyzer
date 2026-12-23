"""Tiri, falli e recuperi di un giocatore nella stagione in corso, da player_stats_cache.

La scheda cercava il nome in tutto l'archivio: "Christian Pulisic" trovava la riga della stagione
scorsa, perché quella di quest'anno è "Christian Pulišić". Qui contano solo l'ultima stagione del
campionato e la squadra giusta; l'abbinamento usa nome e data di nascita. Nel dubbio, niente.
"""
import json
import logging
import sqlite3

from scraper.sofascore_details import match_in_squad, same_person
from scraper.sofascore_missing import norm_name

logger = logging.getLogger(__name__)

DB_PATH = "data/betanalyzer.db"
SOFASCORE_SEASON = 1_000_000   # gli id sotto sono di stagioni passate (fetch_sofascore_stats.py)
DB_LEAGUES = {
    "italy_serie_a": "serie_a", "england_premier_league": "premier_league", "spain_la_liga": "la_liga",
    "germany_bundesliga": "bundesliga", "france_ligue_1": "ligue_1", "netherlands_eredivisie": "eredivisie",
    "brazil_serie_a": "brasileirao", "portugal_primeira_liga": "primeira_liga",
    "england_championship": "championship",
}


def pick(name, dob, rows, squad_names=()):
    """La riga {"name", "dateOfBirth", ...} del giocatore tra quelle della sua squadra, o None
    se non è sicuro. squad_names: i nomi di tutta la rosa; chi ha già il nome di un compagno è
    quel compagno (i gemelli Jack e Tyler Fletcher sono nati lo stesso giorno)."""
    mates = {norm_name(n) for n in squad_names} - {norm_name(name)}
    rows = [r for r in rows if norm_name(r["name"]) not in mates]
    exact = [r for r in rows if norm_name(r["name"]) == norm_name(name)]
    if len(exact) == 1:
        return exact[0]
    found = match_in_squad(name, rows, dob)
    # Il cognome uguale non basta se la data di nascita non lo conferma
    if found and ((dob and found.get("dateOfBirth") == dob) or same_person(name, found["name"])):
        return found
    alike = [r for r in rows if same_person(name, r["name"])
             and not (dob and r.get("dateOfBirth") and r["dateOfBirth"] != dob)]
    return alike[0] if len(alike) == 1 else None


def _team_rows(team_name, league_key, rows):
    """Le righe della squadra, con i nomi Sofascore abbinati a quelli di football-data
    ("Inter" è l'Internazionale, non il Milan)."""
    from scraper.injuries import map_tm_teams
    from scraper.penalties import LEAGUE_CODES
    from scraper.standings import load_standings
    names = [t["name"] for t in load_standings(LEAGUE_CODES[league_key]).values() if t.get("name")]
    clubs = map_tm_teams({r["team"] for r in rows if r["team"]}, names or [team_name])
    return [r for r in rows if clubs.get(r["team"]) == team_name]


def season_stats(name, dob, team_name, league_key, team_matches, squad_names=(), db_path=None):
    """stats_json della stagione in corso, o None. team_matches: partite giocate dalla squadra;
    chi ne risulta con molte di più ha i numeri di un'altra stagione."""
    try:
        conn = sqlite3.connect(db_path or DB_PATH, timeout=30)
        try:
            found = conn.execute("""
                SELECT pi.name, pi.team_name, psc.stats_json
                FROM player_stats_cache psc
                JOIN player_info pi ON pi.player_id = psc.player_id AND pi.team_id = psc.team_id
                WHERE pi.league_id = ? AND psc.season_id >= ? AND psc.season_id = (
                    SELECT MAX(s.season_id) FROM player_stats_cache s
                    JOIN player_info i ON i.player_id = s.player_id AND i.team_id = s.team_id
                    WHERE i.league_id = ?)
            """, (DB_LEAGUES.get(league_key), SOFASCORE_SEASON, DB_LEAGUES.get(league_key))).fetchall()
        finally:
            conn.close()
        rows = _team_rows(team_name, league_key, [{"name": n, "team": t, "stats": json.loads(j)} for n, t, j in found])
        row = pick(name, dob, [dict(r, dateOfBirth=r["stats"].get("date_of_birth")) for r in rows], squad_names)
    except (sqlite3.Error, ValueError, KeyError) as e:
        logger.warning("Statistiche di %s non lette: %s", name, e)
        return None
    if not row or (row["stats"].get("appearances") or 0) > team_matches + 2:
        return None
    return row["stats"]
