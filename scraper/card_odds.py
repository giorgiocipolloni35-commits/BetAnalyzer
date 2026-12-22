"""
Quote "giocatore ammonito" (The Odds API, bookmaker inglesi): media per giocatore.

Ogni partita costa 1 richiesta del piano mensile, condiviso con le quote 1X2:
  - solo le partite che iniziano entro 48 ore;
  - risposta salvata su disco, riscaricata dopo 24 ore o una volta nelle ultime
    6 ore prima del calcio d'inizio;
  - sotto MIN_REMAINING richieste rimaste non si scarica più niente.
"""
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

from scraper.odds_api import CACHE_DIR, LEAGUES
from scraper.sofascore_details import _norm_person, _team_similarity

logger = logging.getLogger(__name__)

BASE_URL = "https://api.the-odds-api.com/v4/sports"
# Campionati con quote sui cartellini (verificato il 12/12/2026: gli altri rispondono vuoto)
MIN_PRICE = 1.10  # sotto, nessun giallo a un giocatore viene quotato davvero
CARD_LEAGUES = {"italy_serie_a", "england_premier_league", "spain_la_liga",
                "germany_bundesliga", "france_ligue_1"}
WINDOW = 48 * 3600
MAX_AGE = 24 * 3600
LAST_HOURS = 6 * 3600
EVENTS_AGE = 3 * 3600
MIN_REMAINING = 100

_remaining = None  # (richieste rimaste, istante) dall'ultima risposta


def _ts(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


def _read(path):
    """(dati, istante di scaricamento) oppure (None, 0)."""
    try:
        with open(path) as f:
            d = json.load(f)
        return d["data"], d["saved_at"]
    except Exception:
        return None, 0


def _write(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump({"saved_at": time.time(), "data": data}, f)
        os.replace(tmp, path)
    except OSError as e:
        logger.warning(f"Quote cartellini: cache non scritta ({e})")


def _get(path, params, api_key):
    """JSON della risposta o None. Non scrive mai l'URL nei log: contiene la chiave."""
    global _remaining
    try:
        r = requests.get(f"{BASE_URL}/{path}", params=dict(params, apiKey=api_key), timeout=12)
    except requests.RequestException as e:
        logger.warning(f"Quote cartellini: rete non disponibile ({type(e).__name__})")
        return None
    left = r.headers.get("x-requests-remaining")
    if left is not None:
        try:
            _remaining = (float(left), time.time())
        except ValueError:
            pass
    if r.status_code != 200:
        logger.warning(f"Quote cartellini: HTTP {r.status_code}")
        return None
    return r.json()


def _quota_low():
    return _remaining is not None and time.time() - _remaining[1] < 3600 and _remaining[0] < MIN_REMAINING


def _events(sport_key, api_key):
    """Elenco partite (gratuito, non consuma richieste)."""
    path = CACHE_DIR / f"card_events_{sport_key}.json"
    data, saved = _read(path)
    if data is not None and time.time() - saved < EVENTS_AGE:
        return data
    fresh = _get(f"{sport_key}/events", {}, api_key)
    if isinstance(fresh, list):
        _write(path, fresh)
        return fresh
    return data or []


def _event_odds(sport_key, event, api_key, market_key="player_to_receive_card", prefix="card_odds", reserve=None,
                cache_only=False):
    """Quote di una partita: {"nome giocatore": [quota, quota, ...]}. cache_only: solo quelle già
    scaricate, senza spendere richieste."""
    path = CACHE_DIR / f"{prefix}_{event['id']}.json"
    data, saved = _read(path)
    if cache_only:
        return data or {}
    now, kickoff = time.time(), _ts(event["commence_time"])
    if now >= kickoff:
        return data or {}  # iniziata: si tengono le ultime quote prima del via
    fresh_enough = now - saved < MAX_AGE and not (kickoff - now < LAST_HOURS and saved < kickoff - LAST_HOURS)
    if data is not None and fresh_enough:
        return data
    if _quota_low() or (reserve is not None and _remaining is not None and _remaining[0] < reserve):
        logger.warning(f"Quote {prefix}: poche richieste rimaste questo mese, non scarico")
        return data or {}
    resp = _get(f"{sport_key}/events/{event['id']}/odds",
                {"regions": "uk", "markets": market_key, "oddsFormat": "decimal"}, api_key)
    if not isinstance(resp, dict):
        return data or {}
    prices = {}
    for bk in resp.get("bookmakers", []):
        for market in bk.get("markets", []):
            if market.get("key") != market_key:
                continue
            for o in market.get("outcomes", []):
                if o.get("name") == "Yes" and o.get("description") and (o.get("price") or 0) > 1:
                    prices.setdefault(o["description"], {})[bk["key"]] = o["price"]
    prices = {name: list(by_book.values()) for name, by_book in prices.items()}
    _write(path, prices)
    return prices


def _find_event(match, events):
    """Partita di The Odds API con lo stesso orario e le squadre più simili."""
    try:
        kickoff = _ts(match["utcDate"])
    except (KeyError, TypeError, ValueError):
        return None
    best, best_sim = None, 0.55
    for e in events:
        if abs(_ts(e["commence_time"]) - kickoff) > 3 * 3600:
            continue
        sim = (_team_similarity(match["home_team"], e["home_team"]) +
               _team_similarity(match["away_team"], e["away_team"])) / 2
        if sim > best_sim:
            best, best_sim = e, sim
    return best


# Lettere che la rimozione degli accenti non tocca (Guðmundsson, Højlund, Çalhanoğlu...)
_LETTERS = str.maketrans({"ð": "d", "Ð": "D", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "ı": "i",
                          "đ": "d", "Đ": "D", "þ": "th", "Þ": "Th", "æ": "ae", "Æ": "Ae", "ß": "ss"})


def _norm(name):
    return _norm_person((name or "").translate(_LETTERS))


def _same_person(a, b):
    """Nomi già normalizzati. Uguali, o uno contenuto nell'altro ("juan jesus" /
    "juan guilherme nunes jesus"), o stesso cognome e stesso inizio del nome
    ("k perez" / "kike perez", "nico paz" / "nicolas paz")."""
    if a == b:
        return True
    ta, tb = a.split(), b.split()
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(short) >= 2 and set(short) <= set(long_):
        return True
    if len(ta) < 2 or len(tb) < 2 or ta[-1] != tb[-1]:
        return False
    k = min(3, len(ta[0]), len(tb[0]))
    return ta[0][:k] == tb[0][:k]


def _player_prices(player, prices):
    """Tutte le quote del giocatore. I bookmaker possono scriverne il nome in modi
    diversi. Un nome di una parola sola ("Pedro") vale solo se è identico."""
    target = _norm(player)
    names = [(_norm(n), v) for n, v in prices.items()]
    hits = [(n, v) for n, v in names if _same_person(target, n)]
    # Due persone diverse per lo stesso giocatore (es. "S. Esposito"): meglio niente
    if any(not _same_person(x, y) for x, _ in hits for y, _ in hits):
        hits = [(n, v) for n, v in hits if n == target]
    # Un bookmaker mette 1,01 a metà dei giocatori: è un segnaposto, non una quota
    return [q for _, v in hits for q in v if q >= MIN_PRICE]


def _soon_pairs(matches, league_key, api_key):
    now = time.time()
    soon = []
    for m in matches:
        try:
            if -3 * 3600 < _ts(m["utcDate"]) - now < WINDOW:
                soon.append(m)
        except (KeyError, TypeError, ValueError):
            continue
    if not soon:
        return None, []
    sport_key = LEAGUES[league_key][0]
    events = _events(sport_key, api_key)
    return sport_key, [(m, e) for m in soon if (e := _find_event(m, events))]


# Marcatori: una richiesta in più per partita, solo se il mese ne ha ancora parecchie.
# I cartellini hanno la precedenza (le quote 1X2 tengono le ultime MIN_REMAINING).
SCORER_RESERVE = 200


def add_scorer_odds(matches, league_key, api_key, cache_only=False):
    """Aggiunge a ogni marcatore scorer_odds (quota media "segna in qualsiasi momento")."""
    if not api_key or league_key not in CARD_LEAGUES:
        return
    sport_key, pairs = _soon_pairs(matches, league_key, api_key)
    for m, e in pairs:
        prices = _event_odds(sport_key, e, api_key, "player_goal_scorer_anytime", "scorer_odds", SCORER_RESERVE,
                             cache_only=cache_only)
        for pick in m.get("top_picks", []):
            values = _player_prices(pick.get("player"), prices)
            if values:
                pick["scorer_odds"] = round(sum(values) / len(values), 2)
                pick["scorer_odds_books"] = len(values)


# Miscela con le quote. Dal vivo su 417 titolari (22/12/2026) le quote da sole sbagliano meno di
# metà e metà (+2,6% contro +1,9% sulla media fissa; noi +0,4%) e ordinano meglio (62,8 contro
# 58,0): da qui un quarto noi e tre quarti quote. Da ricontrollare in Controlli dopo altri 300.
# Margine dei bookmaker sui gialli circa 22%: la probabilità della quota è 1/quota / 1,22.
BLEND_MODEL = 0.25
BOOK_K = 1 / 1.22


def blend(model_pct, odds):
    """Probabilità (0-100): un quarto nostra e tre quarti dei bookmaker, senza il loro margine."""
    book = min(100 * BOOK_K / odds, 95)
    return BLEND_MODEL * model_pct + (1 - BLEND_MODEL) * book


def add_card_odds(matches, league_key, api_key):
    """Aggiunge a ogni pick card_odds (quota media) e card_odds_books (quanti
    bookmaker). Se le quote non ci sono i campi restano assenti."""
    if not api_key or league_key not in CARD_LEAGUES:
        return
    now = time.time()
    soon = []
    for m in matches:
        try:
            if -3 * 3600 < _ts(m["utcDate"]) - now < WINDOW:
                soon.append(m)
        except (KeyError, TypeError, ValueError):
            continue
    if not soon:
        return
    sport_key = LEAGUES[league_key][0]
    events = _events(sport_key, api_key)
    pairs = [(m, e) for m in soon if (e := _find_event(m, events))]
    with ThreadPoolExecutor(max_workers=4) as pool:
        all_prices = list(pool.map(lambda p: _event_odds(sport_key, p[1], api_key), pairs))
    for (m, _), prices in zip(pairs, all_prices):
        for pick in m.get("top_picks", []):
            values = _player_prices(pick.get("player"), prices)
            if values:
                pick["card_odds"] = round(sum(values) / len(values), 2)
                pick["card_odds_books"] = len(values)
                if pick.get("probability") is not None and "probability_model" not in pick:
                    pick["probability_model"] = pick["probability"]
                    pick["probability"] = round(blend(pick["probability"], pick["card_odds"]))
                    if pick.get("adjusted_prob") is not None:
                        pick["adjusted_prob"] = pick["probability"] / 100
        # Le quote contano anche nell'ordine (primi 3 delle email e della Multipla)
        m.get("top_picks", []).sort(key=lambda p: -(p.get("probability") or 0))
