"""
Classifica di un campionato (nome e posizione delle squadre), salvata su disco.

Il piano gratuito di football-data accetta 10 richieste al minuto: una pagina che
apre tutti i campionati le superava e le squadre restavano senza nome ("Team 98")
e senza posizione. Con la copia su disco la richiesta serve solo ogni 6 ore.
"""
import json
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
FRESH_SECONDS = 6 * 3600
STALE_SECONDS = 7 * 86400  # oltre, la classifica è troppo vecchia anche come ripiego
BACKGROUND_PAUSE = 10      # secondi tra due aggiornamenti in sottofondo: lascia richieste alle pagine

_pending, _pending_lock, _one_at_a_time = set(), threading.Lock(), threading.Lock()


def _path(code):
    return os.path.join(DATA_DIR, f"standings_{code}.json")


def _read(code):
    try:
        with open(_path(code)) as f:
            saved = json.load(f)
        return {int(k): v for k, v in saved["teams"].items()}, time.time() - saved["ts"]
    except FileNotFoundError:
        return {}, None
    except Exception as e:
        logger.warning("Classifica %s salvata illeggibile: %s", code, e)
        return {}, None


def _save(code, teams):
    tmp = f"{_path(code)}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump({"ts": time.time(), "teams": teams}, f, ensure_ascii=False)
        os.replace(tmp, _path(code))
    except Exception as e:
        logger.warning("Classifica %s non salvata: %s", code, e)


def _download(code):
    """Classifica da football-data (se il limite è raggiunto aspetta) e copia su disco."""
    from scraper.penalties import PenaltyAnalyzer
    api_key = os.environ.get("FOOTBALL_DATA_API_KEY", "")
    if not api_key:
        return {}
    teams = {s["team_id"]: {"name": s["name"], "position": s["position"] or 99}
             for s in PenaltyAnalyzer(api_key)._get_standings(code) if s.get("team_id")}
    if teams:
        _save(code, teams)
    return teams


def _refresh_in_background(code):
    with _pending_lock:
        if code in _pending:
            return
        _pending.add(code)

    def run():
        try:
            with _one_at_a_time:
                _download(code)
                time.sleep(BACKGROUND_PAUSE)
        except Exception as e:
            logger.warning("Classifica %s non aggiornata: %s", code, e)
        finally:
            with _pending_lock:
                _pending.discard(code)

    threading.Thread(target=run, daemon=True).start()


def load_standings(code, refresh=False):
    """{id squadra: {"name", "position"}}; vuoto solo se la classifica non si riesce ad avere.

    Una copia di più di 6 ore si usa lo stesso e si aggiorna in sottofondo, così la
    pagina non aspetta. refresh=True (nightly) la riscarica subito."""
    saved, age = _read(code)
    usable = saved if saved and age < STALE_SECONDS else {}
    if refresh or not usable:
        return _download(code) or usable
    if age >= FRESH_SECONDS:
        _refresh_in_background(code)
    return usable


# Ordine: i campionati prima della Champions, dove le stesse squadre compaiono di nuovo
_CODES = ("SA", "PL", "PD", "BL1", "FL1", "DED", "ELC", "PPL", "BSA", "CL")


def saved_league_of(team_id):
    """Codice del campionato di una squadra, dalle classifiche già salvate."""
    return next((c for c in _CODES if team_id in _read(c)[0]), None)


def saved_team_name(team_id):
    code = saved_league_of(team_id)
    return _read(code)[0][team_id]["name"] if code else None
