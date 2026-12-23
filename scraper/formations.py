"""Modulo ufficiale ("3-4-2-1") di ogni partita giocata, da Sofascore.

La cache delle partite conosce solo difesa, centrocampo e attacco: un 3-4-2-1 sembrava un 3-4-3
e un 4-2-3-1 un 4-5-1. Il modulo sta in un file a parte, {codice}_formations.json, così un altro
processo che riscrive la cache delle partite non può cancellarlo.
"""
import json
import logging
import os
import time

logger = logging.getLogger(__name__)


def _path(league_code):
    from scraper.penalties import CACHE_DIR
    return os.path.join(CACHE_DIR, f"{league_code}_formations.json")


def load_formations(league_code) -> dict:
    """{id partita football-data: {"home": "3-4-2-1", "away": "4-3-3"}}"""
    try:
        with open(_path(league_code)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(league_code, data):
    tmp = f"{_path(league_code)}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, _path(league_code))


def update_formations(league_code, finished, limit=400) -> int:
    """Aggiunge i moduli che mancano, dalle partite più recenti. finished: elenco football-data
    delle partite finite della stagione. Una partita senza modulo si segna vuota e non si richiede più."""
    from scraper.sofascore_details import SofascoreDetails, SofascoreUnavailable, _ss_get
    data = load_formations(league_code)
    todo = sorted((m for m in finished if str(m["id"]) not in data),
                  key=lambda m: m.get("utcDate") or "", reverse=True)[:limit]
    if not todo:
        return 0
    ss, added = SofascoreDetails(league_code), 0
    try:
        for m in todo:
            event = ss.find_event(m)
            if not event:
                continue   # non ancora su Sofascore: si riprova al prossimo giro
            lineups = _ss_get(f"/event/{event['id']}/lineups") or {}
            data[str(m["id"])] = {side: (lineups.get(side) or {}).get("formation") for side in ("home", "away")}
            added += 1
            if added % 20 == 0:
                _save(league_code, data)
            time.sleep(0.5)
    except SofascoreUnavailable:
        logger.warning("%s: Sofascore non risponde, i moduli mancanti al prossimo giro", league_code)
    if added:
        _save(league_code, data)
    return added
