"""Quante volte l'arbitro va al monitor del VAR, stimato dalle partite di quest'anno (Sofascore).

Sofascore scrive la decisione cambiata dal VAR, non se l'arbitro è andato allo schermo. Un rigore
o un cartellino rivisto passa di solito dal monitor; un gol annullato o convalidato quasi sempre
no (fuorigioco). Contate così, le prime 5 giornate di Serie A 2026/27 danno 1 partita, la stessa
riportata dai giornali (Genoa-Frosinone); nel 2025/26 danno 14 revisioni contro 10. È una stima:
sfuggono i gol annullati per fallo e le revisioni che confermano la decisione.

File a parte, {codice}_var.json, come i moduli in scraper/formations.py.
"""
import json
import logging
import os
import time
from collections import Counter

logger = logging.getLogger(__name__)

MONITOR = {   # incidentClass di Sofascore (la decisione rivista) -> cosa è successo
    "penaltyNotAwarded": "rigore dato", "penaltyAwarded": "rigore tolto",
    "cardUpgrade": "cartellino diventato rosso", "redCardGiven": "rosso rivisto",
}
CONFIRMED = {"penaltyNotAwarded": "rigore non dato, confermato", "penaltyAwarded": "rigore confermato",
             "cardUpgrade": "cartellino confermato", "redCardGiven": "rosso confermato"}


def _path(league_code):
    from scraper.penalties import CACHE_DIR
    return os.path.join(CACHE_DIR, f"{league_code}_var.json")


def load_var(league_code) -> dict:
    """{id partita football-data: {"date", "matchday", "home", "away", "score", "reviews": [...]}}"""
    try:
        with open(_path(league_code)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(league_code, data):
    tmp = f"{_path(league_code)}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, _path(league_code))


def reviews_from_incidents(incidents) -> list:
    return sorted(({"minute": i.get("time"), "added": i.get("addedTime"), "class": i.get("incidentClass"),
                    "confirmed": bool(i.get("confirmed")), "player": (i.get("player") or {}).get("shortName")}
                   for i in incidents if i.get("incidentType") == "varDecision"),
                  key=lambda r: (r["minute"] or 0, r["added"] or 0))


def update_var(league_code, finished, limit=400) -> int:
    """Aggiunge le partite che mancano, dalle più recenti. finished: elenco football-data delle
    partite finite della stagione."""
    from scraper.sofascore_details import SofascoreDetails, SofascoreUnavailable, _ss_get
    data = load_var(league_code)
    todo = sorted((m for m in finished if str(m["id"]) not in data),
                  key=lambda m: m.get("utcDate") or "", reverse=True)[:limit]
    if not todo:
        return 0
    ss, added = SofascoreDetails(league_code), 0
    try:
        for m in todo:
            event = ss.find_event(m)
            answer = _ss_get(f"/event/{event['id']}/incidents") if event else None
            time.sleep(0.5)
            if not answer or not answer.get("incidents"):
                continue   # non ancora su Sofascore: si riprova al prossimo giro
            ft = (m.get("score") or {}).get("fullTime") or {}
            data[str(m["id"])] = {
                "date": (m.get("utcDate") or "")[:10], "matchday": m.get("matchday"),
                "home": (m.get("homeTeam") or {}).get("shortName") or (m.get("homeTeam") or {}).get("name"),
                "away": (m.get("awayTeam") or {}).get("shortName") or (m.get("awayTeam") or {}).get("name"),
                "score": f"{ft.get('home')}-{ft.get('away')}",
                "reviews": reviews_from_incidents(answer["incidents"]),
            }
            added += 1
            if added % 20 == 0:
                _save(league_code, data)
    except SofascoreUnavailable:
        logger.warning("%s: Sofascore non risponde, il VAR mancante al prossimo giro", league_code)
    if added:
        _save(league_code, data)
    return added


def summarize(data, referee_of) -> tuple[dict, dict]:
    """(riassunto del campionato, {arbitro: riassunto}). referee_of(id partita) -> nome o None.
    Riassunto: partite, partite con almeno una revisione al monitor, elenco in ordine di data."""
    def new():
        return {"matches": 0, "monitor": 0, "goals_only": 0, "list": []}
    total, refs = new(), {}
    for mid, m in sorted(data.items(), key=lambda kv: kv[1].get("date") or ""):
        ref = referee_of(mid)
        boxes = [total] + ([refs.setdefault(ref, new())] if ref else [])
        seen = [r for r in m["reviews"] if r["class"] in MONITOR]
        for b in boxes:
            b["matches"] += 1
            b["monitor"] += bool(seen)
            b["goals_only"] += bool(m["reviews"]) and not seen
            if seen:
                b["list"].append({
                    "date": m["date"], "matchday": m["matchday"], "home": m["home"], "away": m["away"],
                    "score": m["score"], "referee": ref,
                    "events": [{"minute": f"{r['minute']}+{r['added']}" if r["added"] else str(r["minute"]),
                                "what": (CONFIRMED if r["confirmed"] else MONITOR)[r["class"]],
                                "player": r["player"]} for r in seen]})
    return total, refs


def add_to_referees(result, league_codes) -> dict:
    """Aggiunge a quello che dà analyze_referees il riassunto VAR: result["var"] e r["var"]."""
    from scraper.referees import _load_cache
    data, referee, any_var = {}, {}, Counter()
    for code in league_codes:
        saved = load_var(code)
        any_var[code] = sum(bool(m["reviews"]) for m in saved.values())
        if len(saved) >= 30 and not any_var[code]:
            continue   # campionato senza VAR (Championship): 0% trarrebbe in inganno
        cache = _load_cache(code) if saved else {}
        for mid, m in saved.items():
            data[f"{code}_{mid}"] = m
            referee[f"{code}_{mid}"] = (cache.get(mid) or {}).get("referee")
    if not data:
        return result
    total, refs = summarize(data, referee.get)
    if len(league_codes) > 1:
        total["list"] = []   # troppe: l'elenco si guarda un campionato per volta
    share = total["monitor"] / total["matches"]
    total["pct"] = round(share * 100, 1)
    total["fair_yes"] = round(1 / share, 2) if share else None
    total["fair_no"] = round(1 / (1 - share), 2) if share < 1 else None
    result["var"] = total
    for r in result.get("data", []):
        r["var"] = refs.get(r["name"])
    return result
