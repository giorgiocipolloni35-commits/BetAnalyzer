"""
Assenti delle prossime partite da Sofascore (infortunati, squalificati, in dubbio).

Il worker chiama refresh() ogni qualche ora e salva tutto in un file; le pagine
leggono solo il file con get_missing_by_team(), senza chiamare Sofascore.
Stessa pagina "formazioni" che il worker legge già: prima dell'annuncio contiene
le formazioni probabili e l'elenco degli assenti (missingPlayers).
"""
import json
import logging
import os
import time

logger = logging.getLogger(__name__)

PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "sofascore_missing.json")
REFRESH_EVERY = 4 * 3600   # ogni quanto il worker la riscarica
MAX_AGE = 12 * 3600        # oltre questa età il file non si usa
DAYS_AHEAD = 21            # prossima partita di ogni squadra, anche dopo una sosta

# reason di Sofascore: 1 infortunio, 11 squalifica per somma di gialli,
# 12 giallo/rosso, 13 rosso diretto
SUSPENSION_REASONS = {11: "Squalifica (somma di gialli)", 12: "Squalifica (espulsione)",
                      13: "Squalifica (rosso diretto)"}


def _label(mp: dict) -> str:
    reason, desc = mp.get("reason"), (mp.get("description") or "").strip()
    if reason in SUSPENSION_REASONS:
        return SUSPENSION_REASONS[reason]
    if reason == 1:
        return f"Infortunio ({desc})" if desc else "Infortunio"
    return f"Assente ({desc})" if desc else "Assente"


def refresh(codes=None) -> dict:
    """Scarica gli assenti della prossima partita di ogni squadra (entro DAYS_AHEAD giorni) e salva il file.
    Un campionato che non risponde tiene i dati del giro precedente."""
    from scraper.sofascore_details import SS_TOURNAMENTS, _ss_get, current_season_id
    old = _load() or {}
    leagues = dict(old.get("leagues") or {})
    limit = time.time() + DAYS_AHEAD * 86400
    for code, tournament in SS_TOURNAMENTS.items():
        if codes and code not in codes:
            continue
        try:
            season = current_season_id(tournament)
            if not season:
                continue
            events = (_ss_get(f"/unique-tournament/{tournament}/season/{season}/events/next/0") or {}).get("events", [])
            teams, read = {}, 0
            for e in events:
                if (e.get("startTimestamp") or 0) > limit:
                    continue
                sides = [(e.get(f"{x}Team") or {}).get("name") for x in ("home", "away")]
                if all(t in teams for t in sides):
                    continue  # tutte e due hanno già la loro partita più vicina
                data = _ss_get(f"/event/{e['id']}/lineups") or {}
                read += 1
                for side in ("home", "away"):
                    team = (e.get(f"{side}Team") or {}).get("name")
                    if not team or team in teams:
                        continue  # se una squadra gioca due volte vale la partita più vicina
                    teams[team] = [{
                        "player": (mp.get("player") or {}).get("name") or "",
                        "status": mp.get("type") or "missing",
                        "reason": _label(mp),
                        "until": (mp.get("expectedEndDate") or "")[:10],
                    } for mp in (data.get(side) or {}).get("missingPlayers", []) if (mp.get("player") or {}).get("name")]
            leagues[code] = {"updated": time.time(), "teams": teams, "events": read}
            logger.info("Assenti Sofascore %s: %d partite, %d giocatori", code, read,
                        sum(len(v) for v in teams.values()))
        except Exception as e:
            logger.warning("Assenti Sofascore %s non aggiornati: %s", code, e)
    out = {"updated": time.time(), "leagues": leagues}
    tmp = PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(out, f, ensure_ascii=False)
    os.replace(tmp, PATH)  # scrittura atomica: il sito non legge mai un file a metà
    return out


def _load():
    try:
        with open(PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def missing_age(league_key: str):
    """Età in secondi dei dati di un campionato, None se non ci sono."""
    from scraper.penalties import LEAGUE_CODES
    entry = ((_load() or {}).get("leagues") or {}).get(LEAGUE_CODES.get(league_key, ""))
    return time.time() - entry["updated"] if entry else None


def get_missing_by_team(league_key: str) -> dict[str, list[dict]]:
    """{nome squadra football-data in minuscolo: [{player, status, reason, until}]}.
    Vuoto se i dati mancano o sono più vecchi di MAX_AGE."""
    from scraper.penalties import LEAGUE_CODES
    code = LEAGUE_CODES.get(league_key)
    entry = ((_load() or {}).get("leagues") or {}).get(code or "")
    if not entry or time.time() - entry.get("updated", 0) > MAX_AGE:
        return {}
    teams = entry.get("teams") or {}
    names = {}
    try:
        from scraper.injuries import map_tm_teams
        from scraper.standings import load_standings
        fd_teams = [t["name"] for t in load_standings(code).values() if t.get("name")]
        names = map_tm_teams(teams.keys(), fd_teams)
    except Exception as e:
        logger.debug("Nomi squadre Sofascore non abbinati per %s: %s", league_key, e)
    return {names.get(t, t).lower(): players for t, players in teams.items()}
