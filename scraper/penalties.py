import bisect
import math

import os
import requests
import json
import re
import time
import threading
import logging
from datetime import datetime, timezone

# Configurazione logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s', datefmt='%H:%M:%S')
logger = logging.getLogger(__name__)

LEAGUE_CODES = {
    "italy_serie_a": "SA",
    "england_premier_league": "PL",
    "spain_la_liga": "PD",
    "germany_bundesliga": "BL1",
    "france_ligue_1": "FL1",
    "netherlands_eredivisie": "DED",
    "champions_league": "CL",
    "england_championship": "ELC",
    "portugal_primeira_liga": "PPL",
    "brazil_serie_a": "BSA",
}

BASE_URL = "https://api.football-data.org/v4"
CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "penalties")

_SEASON_IDS_MEMO = {}  # codice campionato -> (istante, id partite della stagione in corso)

# ── Calendari e classifiche di football-data, condivisi fra sito, worker e nightly ──
# Il limite è di 10 richieste al minuto per tutti: quando il nightly le aveva usate, una
# pagina restava ferma 60 secondi. La copia su disco evita richieste doppie e il sito
# (SERVE_STALE) mostra subito l'ultima copia mentre la aggiorna in sottofondo.
FD_DIR = os.path.join(os.path.dirname(CACHE_DIR), "fd_lists")
FD_FRESH = {"matches": 180, "standings": 600}  # secondi
FD_STALE_MAX = 86400
FD_REFRESH_PAUSE = 7   # fra due aggiornamenti in sottofondo: resta sotto il limite
SERVE_STALE = False    # app.py lo accende; nightly e worker vogliono dati freschi

_FD_MEMO = {}  # endpoint -> (istante, risposta)
_fd_pending, _fd_lock, _fd_one_at_a_time = set(), threading.Lock(), threading.Lock()


def _fd_path(endpoint):
    return os.path.join(FD_DIR, endpoint.strip("/").replace("/", "_") + ".json")


def _fd_saved(endpoint):
    """(istante, risposta) più recente fra memoria e disco, o None."""
    hit = _FD_MEMO.get(endpoint)
    fresh = FD_FRESH[endpoint.rsplit("/", 1)[1]]
    if hit and time.time() - hit[0] < fresh:
        return hit
    try:
        path = _fd_path(endpoint)
        if not hit or os.path.getmtime(path) > hit[0] + 1:
            with open(path) as f:
                saved = json.load(f)
            hit = _FD_MEMO[endpoint] = (saved["ts"], saved["data"])
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.warning(f"Copia di {endpoint} illeggibile: {e}")
    return hit


def _fd_store(endpoint, data):
    now = time.time()
    _FD_MEMO[endpoint] = (now, data)
    path = _fd_path(endpoint)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(FD_DIR, exist_ok=True)
        with open(tmp, "w") as f:
            json.dump({"ts": now, "data": data}, f)
        os.replace(tmp, path)
    except Exception as e:
        logger.warning(f"Copia di {endpoint} non salvata: {e}")


def season_ids(league_code):
    """current_season_ids senza dover creare un PenaltyAnalyzer (per i moduli
    con funzioni sciolte: arbitri, martingala, record)."""
    return PenaltyAnalyzer(os.getenv("FOOTBALL_DATA_API_KEY", "")).current_season_ids(league_code)


def _calendar_positions(matches):
    """id partita → posizione nel calendario vero, dall'elenco completo del campionato.

    Il numero di giornata non dice quando si è giocato: Barcellona-Atlético della 23ª
    è stata anticipata fra la 14ª e la 15ª, e i recuperi arrivano settimane dopo.
    Una partita giocata insieme alla sua giornata tiene il suo numero; un anticipo o un
    recupero prende un numero con la virgola fra le due giornate in cui si è giocato (14,4)."""
    by_round = {}
    for m in matches:
        try:
            when = datetime.fromisoformat((m.get("utcDate") or "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if m.get("matchday") and m.get("id"):
            by_round.setdefault(m["matchday"], []).append((when, str(m["id"])))
    if not by_round:
        return {}
    # Data di ogni giornata = la mediana: pochi anticipi o recuperi non la spostano
    middle = sorted((sorted(x)[len(x) // 2][0], md) for md, x in by_round.items())
    dates = [when for when, _ in middle]
    place = {md: i for i, (_, md) in enumerate(middle)}
    out = {}
    for md, games in by_round.items():
        i = place[md]
        for when, mid in games:
            after_prev = i == 0 or when > dates[i - 1]
            before_next = i == len(dates) - 1 or when < dates[i + 1]
            if after_prev and before_next:
                out[mid] = i + 1
                continue
            k = bisect.bisect_right(dates, when)   # giornate già passate in quella data
            if k == 0:
                out[mid] = 0.5
            elif k == len(dates):
                out[mid] = k + 0.5
            else:
                share = (when - dates[k - 1]) / ((dates[k] - dates[k - 1]) or 1)
                out[mid] = round(k + min(0.95, max(0.05, share)), 2)
    return out


def in_calendar_order(cache, league_code):
    """Copia della cache in cui "matchday" segue le date vere, per chi ordina o conta le
    "ultime giornate". Il numero ufficiale resta in "matchday_label", la data in "date".
    Da non salvare: nel file deve restare il numero ufficiale. Le partite che non sono
    nel calendario di quest'anno (stagione scorsa) restano come sono."""
    pa = PenaltyAnalyzer(os.getenv("FOOTBALL_DATA_API_KEY", ""))
    matches = (pa._fd_cached(f"/competitions/{league_code}/matches")[1] or {}).get("matches", [])
    position = _calendar_positions(matches)
    if not position:
        logger.warning(f"{league_code}: calendario non disponibile, partite ordinate per numero di giornata")
        return cache
    dates = {str(m["id"]): (m.get("utcDate") or "")[:10] for m in matches if m.get("id")}
    return {k: dict(d, matchday=position[str(k)], matchday_label=d.get("matchday"), date=dates.get(str(k)))
            if str(k) in position else d
            for k, d in cache.items()}


def current_season_only(cache, league_code, current_ids=None):
    """Solo le partite della stagione in corso, in ordine di calendario. Se la stagione non si riesce a
    ricavare o non ha ancora partite in cache, avvisa e restituisce tutta la cache."""
    ids = current_ids if current_ids is not None else season_ids(league_code)
    if ids is None:
        return cache
    sub = {k: v for k, v in cache.items() if str(k) in ids}
    if not sub:
        logger.warning(f"{league_code}: nessuna partita di quest'anno in cache, uso tutta la cache")
        return cache
    return in_calendar_order(sub, league_code)


def under_way(data):
    """Solo le partite in corso. Serve quando un campionato non ha partite in programma:
    a stagione finita (Brasileirão a dicembre) le "finite" sono tutta la stagione, e
    venivano mostrate come prossime partite."""
    if not data:
        return None
    return dict(data, matches=[m for m in data.get("matches", []) if m.get("status") in ("IN_PLAY", "PAUSED")])


def _penalty_label(detail):
    """"12/12 (G16)": con la data, perché anticipi e recuperi hanno un numero di giornata
    che da solo trae in inganno. None se la squadra non ha ancora avuto rigori."""
    if not detail:
        return None
    md = detail.get("matchday_label") or detail.get("matchday")
    day = detail.get("date") or ""
    if not day:
        return f"G{md}" if md else None
    return f"{day[8:10]}/{day[5:7]}" + (f" (G{md})" if md else "")


def penalties_awarded(detail: dict) -> list:
    """Rigori ASSEGNATI in una partita, segnati e sbagliati/parati.
    Ogni voce: team_id, scorer, scorer_id, minute, scored (bool).
    Le partite salvate da Sofascore dalla versione 2 hanno anche i rigori
    sbagliati in detail["penalties"]; per le altre (football-data, o Sofascore
    vecchie) si possono ricostruire solo quelli segnati, dai gol."""
    if detail.get("ss_version", 1) >= 2:
        return detail.get("penalties") or []
    return [dict(g, scored=True) for g in detail.get("goals", []) if g.get("type") == "PENALTY"]


def still_in_team(name, team_id, pid, squads, seen_cur, season_started) -> bool:
    """Il giocatore fa ancora parte della squadra? Con la rosa attuale di Sofascore
    (squads: {id squadra: nomi}) decide la rosa, così resta anche chi è in rosa ma
    non gioca; senza rosa per quella squadra, basta essere comparso quest'anno
    (in campo, in panchina, nei cambi o nei cartellini), dopo le prime giornate."""
    squad = (squads or {}).get(team_id)
    if squad:
        from scraper.sofascore_missing import in_squad
        return in_squad(name, squad)
    return not season_started or pid in seen_cur


def latest_teams(cache: dict, current_ids: set = None) -> tuple[dict, set]:
    """Squadra di ogni giocatore nella sua partita più recente: (id → squadra,
    id di chi ha giocato o è stato convocato nella stagione in corso).
    La cache parte dalla stagione scorsa: prendendo la prima squadra trovata, chi
    ha cambiato squadra in estate resterebbe a quella vecchia."""
    best, seen_cur = {}, set()
    for mid, d in cache.items():
        cur = current_ids is None or str(mid) in current_ids
        rank = (1 if cur else 0, d.get("matchday") or 0)
        teams = {}
        for s in d.get("substitutions", []):
            for k in ("player_in_id", "player_out_id"):
                teams[s.get(k)] = s.get("team_id")
        for c in d.get("cards", []):
            teams[c.get("player_id")] = c.get("team_id")
        for k, v in (d.get("players") or {}).items():
            if isinstance(v, dict) and v.get("team_id") and str(k).lstrip("-").isdigit():
                teams[int(k)] = v["team_id"]
        for pid, tid in teams.items():
            if pid is None or tid is None:
                continue
            if cur:
                seen_cur.add(pid)
            if pid not in best or rank >= best[pid][0]:
                best[pid] = (rank, tid)
    return {pid: t for pid, (_, t) in best.items()}, seen_cur


# Campionato nel database dei giocatori. Champions: nessun filtro (squadre di più campionati)
TEAM_STATS_LEAGUE = {
    "italy_serie_a": "serie_a", "england_premier_league": "premier_league",
    "spain_la_liga": "la_liga", "germany_bundesliga": "bundesliga", "france_ligue_1": "ligue_1",
    "netherlands_eredivisie": "eredivisie", "portugal_primeira_liga": "primeira_liga",
    "england_championship": "championship", "brazil_serie_a": "brasileirao",
}

class PenaltyAnalyzer:
    def __init__(self, api_key: str):
        self.api_key = api_key
        self.headers = {"X-Auth-Token": api_key}
        self._mem_cache = {}
        os.makedirs(CACHE_DIR, exist_ok=True)

    def _get(self, endpoint, params=None):
        # Elenco partite di un campionato filtrato per stato: il filtro lato server di
        # football-data può saltare partite (Championship 26/27: 116 finite invece di
        # 240). Si chiede l'elenco intero e si filtra qui.
        if params and set(params) == {"status"} and re.fullmatch(r"/competitions/[^/]+/matches", endpoint):
            wanted = {x.strip() for x in params["status"].split(",")}
            ts, data = self._fd_cached(endpoint)
            if not data:
                return None
            matches = [m for m in data.get("matches", []) if m.get("status") in wanted]
            if time.time() - ts > FD_FRESH["matches"]:
                # Copia non recente: una partita già iniziata non è più "in programma"
                now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                matches = [m for m in matches if m["status"] not in ("SCHEDULED", "TIMED")
                           or (m.get("utcDate") or "") > now]
            return dict(data, matches=matches)
        if not params and endpoint.endswith("/standings"):
            return self._fd_cached(endpoint)[1]
        return self._request(endpoint, params)

    def _fd_cached(self, endpoint):
        """(istante, risposta) di un calendario completo o di una classifica."""
        hit = _fd_saved(endpoint)
        age = time.time() - hit[0] if hit else None
        if hit and age < FD_FRESH[endpoint.rsplit("/", 1)[1]]:
            return hit
        usable = hit if hit and age < FD_STALE_MAX else None
        if usable and SERVE_STALE:
            self._fd_refresh_later(endpoint)
            return usable
        data = self._request(endpoint)
        if data:
            _fd_store(endpoint, data)
            return _FD_MEMO[endpoint]
        return usable or (0, None)

    def _fd_refresh_later(self, endpoint):
        with _fd_lock:
            if endpoint in _fd_pending:
                return
            _fd_pending.add(endpoint)

        def run():
            try:
                with _fd_one_at_a_time:
                    data = self._request(endpoint)
                    if data:
                        _fd_store(endpoint, data)
                    time.sleep(FD_REFRESH_PAUSE)
            except Exception as e:
                logger.warning(f"{endpoint} non aggiornato: {e}")
            finally:
                with _fd_lock:
                    _fd_pending.discard(endpoint)

        threading.Thread(target=run, daemon=True).start()

    def _request(self, endpoint, params=None):
        """Richiesta a football-data; se il limite al minuto è raggiunto aspetta."""
        url = f"{BASE_URL}{endpoint}"
        for attempt in range(3):
            try:
                resp = requests.get(url, headers=self.headers, params=params, timeout=30)
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code == 429:
                    wait = int(resp.headers.get("Retry-After", 60))
                    logger.warning(f"Rate limited, waiting {wait}s (attempt {attempt+1}/3)")
                    time.sleep(wait + 1)
                    continue
                logger.error(f"API Error {resp.status_code} for {endpoint}")
                return None
            except Exception as e:
                logger.error(f"Request error: {e}")
                time.sleep(5)
        return None

    def _load_cache(self, league_code):
        if league_code in self._mem_cache:
            return self._mem_cache[league_code]
        path = os.path.join(CACHE_DIR, f"{league_code}_matches.json")
        if os.path.exists(path):
            # Un file scritto da una versione precedente (non atomica) può essere
            # letto a metà mentre un altro processo lo riscrive: riprova un attimo dopo
            for attempt in range(3):
                try:
                    with open(path, 'r') as f:
                        data = json.load(f)
                    self._mem_cache[league_code] = data
                    return data
                except json.JSONDecodeError as e:
                    if attempt == 2:
                        # Non ripartire da vuota: salvandola si perderebbe la storia
                        # (stagioni passate). Meglio un errore e il file intatto.
                        logger.error(f"{league_code}: cache illeggibile ({e})")
                        raise
                    time.sleep(1.0)
        return {}

    def _save_cache(self, league_code, cache):
        path = os.path.join(CACHE_DIR, f"{league_code}_matches.json")
        # Scrittura atomica: file temporaneo e poi scambio. Chi legge nel frattempo
        # (sito, worker, nightly) trova sempre il file intero, vecchio o nuovo.
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, 'w') as f:
            json.dump(cache, f)
        os.replace(tmp, path)
        self._mem_cache[league_code] = cache

    def get_team_roster(self, team_id: int):
        data = self._get_team_info(team_id)
        if data and "squad" in data:
            return data["squad"]
        return []

    def _get_team_info(self, team_id: int):
        path = os.path.join(CACHE_DIR, f"team_{team_id}.json")
        if os.path.exists(path):
            # Cache valid for 7 days for team info (coach, etc)
            if time.time() - os.path.getmtime(path) < 86400 * 7:
                try:
                    with open(path, 'r') as f:
                        return json.load(f)
                except: pass
        
        data = self._get(f"/teams/{team_id}")
        if data:
            try:
                with open(path, 'w') as f:
                    json.dump(data, f)
            except: pass
            return data
        return None

    def _get_player_info(self, player_id: int):
        path = os.path.join(CACHE_DIR, f"player_{player_id}.json")
        if os.path.exists(path):
            # Cache valid for 7 days for player info
            if time.time() - os.path.getmtime(path) < 86400 * 7:
                try:
                    with open(path, 'r') as f:
                        return json.load(f)
                except: pass
        
        data = self._get(f"/persons/{player_id}")
        if data:
            try:
                with open(path, 'w') as f:
                    json.dump(data, f)
            except: pass
            return data
        return None

    def _fetch_match_details(self, league_code, matches_list, progress_cb=None):
        cache = self._load_cache(league_code)
        to_fetch = []

        # Il piano gratuito di football-data non restituisce gol, cartellini né formazioni.
        # Una partita salvata senza dettagli conterebbe come "0 rigori, 0 cartellini" e
        # falserebbe le medie: le togliamo dalla cache e non le salviamo più.
        empty = [mid for mid, m in cache.items()
                 if not m.get("lineup_ids") and not m.get("goals") and not m.get("cards")]
        if empty:
            for mid in empty:
                del cache[mid]
            self._save_cache(league_code, cache)
            logger.warning(f"{league_code}: tolte {len(empty)} partite senza dettagli dalla cache")

        # Partite già tentate di recente senza dettagli: non le richiediamo a ogni giro
        nodetail_path = os.path.join(CACHE_DIR, f"{league_code}_nodetail_ss.json")
        try:
            with open(nodetail_path) as f:
                nodetail = json.load(f)
        except Exception:
            nodetail = {}
        nodetail = {k: t for k, t in nodetail.items() if time.time() - t < 86400 * 3}

        # Mapping score from general list
        match_scores = {}
        for m in matches_list:
            mid = str(m["id"])
            match_scores[mid] = m.get("score")
            cached = cache.get(mid)
            # Force fetch if missing, incomplete lineups (< 22 players), no score, or empty substitutions data
            if mid in nodetail or (cached and cached.get("source") == "sofascore"):
                continue
            if not cached or len(cached.get("lineup_ids", [])) < 22 or "score" not in cached or not cached.get("substitutions"):
                to_fetch.append(mid)
        
        ss_details = None  # creato solo se serve
        fd_free_plan = False  # True quando football-data risponde senza gol/cartellini
        matches_by_id = {str(m["id"]): m for m in matches_list}
        for i, mid in enumerate(to_fetch):
            if progress_cb: progress_cb(i + 1, len(to_fetch), mid)

            if fd_free_plan and matches_by_id.get(mid, {}).get("utcDate"):
                # Piano gratuito: il dettaglio non aggiunge niente all'elenco partite
                # (arbitro, orario, squadre e risultato ci sono già). Si risparmia una
                # chiamata a football-data per partita e il limite di 10 al minuto.
                detail = matches_by_id[mid]
            else:
                if i > 0: time.sleep(3.0)
                detail = self._get(f"/matches/{mid}")
                if not detail: continue
                if "goals" not in detail and "bookings" not in detail:
                    fd_free_plan = True

            if "goals" not in detail and "bookings" not in detail:
                # Piano football-data senza dettagli: gol, cartellini e formazioni da Sofascore.
                # Se non si trova la partita, non salvarla "vuota".
                entry = None
                try:
                    if ss_details is None:
                        from scraper.sofascore_details import SofascoreDetails
                        ss_details = SofascoreDetails(league_code, roster_loader=self._get_team_info)
                    entry = ss_details.build_entry(detail)
                except Exception as e:
                    # Sofascore bloccato o irraggiungibile: riprova al prossimo giro,
                    # non segnarla come partita senza dettagli
                    logger.warning(f"{league_code} {mid}: Sofascore non risponde ({e}), riprovo al prossimo giro")
                    continue
                if not entry:
                    nodetail[mid] = time.time()
                    continue
                ref_name = var_name = ref_nationality = None
                for ref in detail.get("referees", []):
                    if ref.get("type") == "REFEREE":
                        ref_name = ref.get("name")
                        ref_nationality = ref.get("nationality")
                    elif ref.get("type") == "VIDEO_ASSISTANT_REFEREE_N1":
                        var_name = ref.get("name")
                entry.update({
                    "matchday": detail.get("matchday"),
                    "home_id": detail.get("homeTeam", {}).get("id"),
                    "away_id": detail.get("awayTeam", {}).get("id"),
                    "referee": ref_name,
                    "var_referee": var_name,
                    "referee_nationality": ref_nationality,
                    "score": match_scores.get(mid),
                })
                cache[mid] = entry
                if (i + 1) % 10 == 0: self._save_cache(league_code, cache)
                continue

            matchday = detail.get("matchday")
            home_id = detail.get("homeTeam", {}).get("id")
            away_id = detail.get("awayTeam", {}).get("id")
            ref_name = None
            var_name = None
            ref_nationality = None
            for ref in detail.get("referees", []):
                if ref.get("type") == "REFEREE":
                    ref_name = ref.get("name")
                    ref_nationality = ref.get("nationality")
                elif ref.get("type") == "VIDEO_ASSISTANT_REFEREE_N1":
                    var_name = ref.get("name")

            all_goals = []
            for g in detail.get("goals", []):
                scorer = g.get("scorer") or {}
                assist = g.get("assist") or {}
                all_goals.append({
                    "team_id": g.get("team", {}).get("id"),
                    "scorer": scorer.get("name", "?"),
                    "scorer_id": scorer.get("id"),
                    "assist": assist.get("name"),
                    "assist_id": assist.get("id"),
                    "minute": g.get("minute"),
                    "type": g.get("type", "REGULAR")
                })

            cards = []
            for c in detail.get("bookings", []):
                cards.append({
                    "team_id": c.get("team", {}).get("id"),
                    "player_id": c.get("player", {}).get("id"),
                    "player": c.get("player", {}).get("name", "?"),
                    "card": c.get("card"),
                    "minute": c.get("minute")
                })

            player_positions = {}
            players_info = {}
            lineup_ids = []
            for side in ("homeTeam", "awayTeam"):
                team_data = detail.get(side, {})
                tid = team_data.get("id")
                lineup_ids.extend([p.get("id") for p in team_data.get("lineup", []) if p.get("id")])
                for p in team_data.get("lineup", []) + team_data.get("bench", []):
                    pid = p.get("id")
                    if pid:
                        player_positions[pid] = p.get("position")
                        players_info[pid] = {"name": p.get("name"), "position": p.get("position"), "team_id": tid}

            # Extract substitutions
            subs = []
            for s in detail.get("substitutions", []):
                subs.append({
                    "team_id": s.get("team", {}).get("id"),
                    "player_in_id": s.get("playerIn", {}).get("id"),
                    "player_out_id": s.get("playerOut", {}).get("id"),
                    "minute": s.get("minute")
                })

            # Extract penalties from goals
            pens = [g for g in all_goals if g.get("type") == "PENALTY"]

            cache[mid] = {
                "matchday": matchday,
                "home_id": home_id,
                "away_id": away_id,
                "referee": ref_name,
                "var_referee": var_name,
                "referee_nationality": ref_nationality,
                "goals": all_goals,
                "cards": cards,
                "penalties": pens,
                "substitutions": subs,
                "player_positions": player_positions,
                "players": players_info,
                "lineup_ids": lineup_ids,
                "player_ids": lineup_ids,
                "score": match_scores.get(mid)
            }
            if (i + 1) % 10 == 0: self._save_cache(league_code, cache)

        self._save_cache(league_code, cache)
        try:
            with open(nodetail_path, "w") as f:
                json.dump(nodetail, f)
        except Exception:
            pass
        if ss_details is not None:
            logger.info(f"{league_code}: giocatori Sofascore collegati a football-data "
                        f"{ss_details.mapped}, non collegati {ss_details.unmapped}")
        if nodetail:
            logger.warning(f"{league_code}: {len(nodetail)} partite senza dettagli né da football-data né da Sofascore")
        return cache

    def _get_standings(self, league_code):
        resp = self._get(f"/competitions/{league_code}/standings")
        if not resp: return []
        res = []
        for table in resp.get("standings", []):
            if table.get("type") == "TOTAL":
                for entry in table.get("table", []):
                    team = entry.get("team", {})
                    res.append({
                        "team_id": team.get("id"),
                        "name": team.get("name"),
                        "position": entry.get("position"),
                        "points": entry.get("points"),
                        "played": entry.get("playedGames"),
                        "goals_for": entry.get("goalsFor"),
                        "goals_against": entry.get("goalsAgainst")
                    })
        return res

    def analyze_league(self, league_key: str, skip_fetch: bool = False) -> list:
        league_code = LEAGUE_CODES.get(league_key)
        if not league_code: return []
        
        cache = self._load_cache(league_code)
        
        if not skip_fetch:
            # Check for new finished matches to update cache
            logger.info(f"Checking for new finished matches in {league_key}...")
            data = self._get(f"/competitions/{league_code}/matches", params={"status": "FINISHED"})
            if data:
                finished = data.get("matches", [])
                to_fetch = []
                for m in finished:
                    mid = str(m["id"])
                    if mid not in cache:
                        to_fetch.append(m)
                
                if to_fetch:
                    logger.info(f"Found {len(to_fetch)} new matches for {league_key}. Fetching details...")
                    # We only fetch the missing ones
                    cache = self._fetch_match_details(league_code, finished)
        
        if not cache: return []

        # Stagione in corso: la cache tiene anche la stagione scorsa. Squadre,
        # astinenza, trend e rigoristi contano solo quest'anno; arbitri e
        # precedenti (H2H) usano tutto lo storico, che per loro è il dato giusto.
        current_ids = self.current_season_ids(league_code, data if not skip_fetch else None)
        cache = in_calendar_order(cache, league_code)
        season_cache = {k: v for k, v in cache.items() if current_ids is None or str(k) in current_ids}
        prev_cache = {k: v for k, v in cache.items() if k not in season_cache}
        if not season_cache:
            logger.warning(f"{league_code}: nessuna partita di quest'anno in cache, uso tutta la cache")
            season_cache, prev_cache = cache, {}

        standings = self._get_standings(league_code)
        team_stats = {}
        for s in standings:
            team_stats[s["team_id"]] = {
                "team": s["name"],
                "penalties_for": 0,
                "penalties_against": 0,
                "matches": 0,
                "played": s["played"],
                "goals_for": s.get("goals_for", 0),
                "goals_against": s.get("goals_against", 0)
            }
            
        for mid, detail in season_cache.items():
            h_id, a_id = detail.get("home_id"), detail.get("away_id")
            if h_id in team_stats: team_stats[h_id]["matches"] += 1
            if a_id in team_stats: team_stats[a_id]["matches"] += 1
            
            for g in penalties_awarded(detail):
                if True:
                    tid = g.get("team_id")
                    if tid == h_id and h_id in team_stats: team_stats[h_id]["penalties_for"] += 1
                    if tid == a_id and a_id in team_stats: team_stats[a_id]["penalties_for"] += 1
                    # Against
                    opp_id = a_id if tid == h_id else h_id
                    if opp_id in team_stats: team_stats[opp_id]["penalties_against"] += 1

        # Load Sportmonks team-level aggregated stats
        sportmonks_team_stats = self._load_sportmonks_team_stats(league_key)

        # Get scheduled matches + today's in-play/finished (for referee data)
        scheduled = self._get(f"/competitions/{league_code}/matches", params={"status": "SCHEDULED,TIMED"})
        # Also fetch today's matches that may already be in play (they have referee assigned)
        today_live = self._get(f"/competitions/{league_code}/matches", params={"status": "IN_PLAY,PAUSED,FINISHED"})

        # Build referee map from today's live/finished matches (API assigns referee once match starts)
        live_referee_map = {}  # (home_id, away_id) -> referee_name
        if today_live:
            from datetime import datetime, timedelta
            today_str = datetime.utcnow().strftime("%Y-%m-%d")
            yesterday_str = (datetime.utcnow() - timedelta(days=1)).strftime("%Y-%m-%d")
            for m in today_live.get("matches", []):
                match_date = (m.get("utcDate") or "")[:10]
                if match_date not in (today_str, yesterday_str):
                    continue  # Only recent matches
                h_id = m["homeTeam"]["id"]
                a_id = m["awayTeam"]["id"]
                for ref in m.get("referees", []):
                    if ref.get("type") == "REFEREE":
                        live_referee_map[(h_id, a_id)] = ref.get("name")
                        break

        next_matches = {}
        if scheduled:
            # L'elenco può arrivare dalla copia salvata (fino a un giorno): una partita
            # già giocata risultava ancora come prossima (Lazio "vs Frosinone" il giorno dopo)
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())  # qui datetime è importato localmente
            for m in sorted(scheduled.get("matches", []), key=lambda m: m.get("utcDate") or ""):
                if (m.get("utcDate") or "") <= now_iso:
                    continue
                h_id, a_id = m["homeTeam"]["id"], m["awayTeam"]["id"]
                h_name, a_name = m["homeTeam"]["name"], m["awayTeam"]["name"]
                # Estrai arbitro dal match schedulato
                match_referee = None
                for ref in m.get("referees", []):
                    if ref.get("type") == "REFEREE":
                        match_referee = ref.get("name")
                        break
                # Fallback: cerca arbitro dalle partite live/in corso (stesso match)
                if not match_referee:
                    match_referee = live_referee_map.get((h_id, a_id))
                if h_id not in next_matches: next_matches[h_id] = {"opponent": a_name, "is_home": True, "date": m["utcDate"], "referee": match_referee}
                if a_id not in next_matches: next_matches[a_id] = {"opponent": h_name, "is_home": False, "date": m["utcDate"], "referee": match_referee}

        # Se non abbiamo partite scheduled (API quota esaurita), usa le live come next_matches
        if not next_matches and today_live:
            for m in under_way(today_live).get("matches", []):
                h_id = m["homeTeam"]["id"]
                a_id = m["awayTeam"]["id"]
                h_name = m["homeTeam"]["name"]
                a_name = m["awayTeam"]["name"]
                match_referee = None
                for ref in m.get("referees", []):
                    if ref.get("type") == "REFEREE":
                        match_referee = ref.get("name")
                        break
                if h_id not in next_matches: next_matches[h_id] = {"opponent": a_name, "is_home": True, "date": m.get("utcDate"), "referee": match_referee}
                if a_id not in next_matches: next_matches[a_id] = {"opponent": h_name, "is_home": False, "date": m.get("utcDate"), "referee": match_referee}

        # Costruisci stats storiche per ogni arbitro — cross-league
        # Prima: stats dalla cache corrente (stessa lega)
        ref_stats_map = {}
        for mid, detail in cache.items():
            ref = detail.get("referee")
            if not ref: continue
            if ref not in ref_stats_map:
                ref_stats_map[ref] = {"matches": 0, "penalties": 0, "yellows": 0, "reds": 0, "fouls": 0, "leagues": set()}
            ref_stats_map[ref]["matches"] += 1
            ref_stats_map[ref]["penalties"] += len(penalties_awarded(detail))
            ref_stats_map[ref]["yellows"] += sum(1 for c in detail.get("cards", []) if c.get("card") == "YELLOW")
            ref_stats_map[ref]["reds"] += sum(1 for c in detail.get("cards", []) if c.get("card") != "YELLOW")
            ref_stats_map[ref]["leagues"].add(league_code)

        # Poi: arricchisci con partite di ALTRE leghe per arbitri con pochi dati
        # (es. Zanotti ha 0 partite SA ma ne ha in B/Coppa/CL)
        refs_needing_more = {r for r, s in ref_stats_map.items() if s["matches"] < 5}
        # Aggiungi anche arbitri che non compaiono affatto nella cache corrente
        # ma potrebbero essere assegnati a partite future
        scheduled_refs = set()
        if next_matches:
            for nm_data in next_matches.values():
                rn = nm_data.get("referee")
                if rn and rn not in ref_stats_map:
                    scheduled_refs.add(rn)
                    refs_needing_more.add(rn)
                    ref_stats_map[rn] = {"matches": 0, "penalties": 0, "yellows": 0, "reds": 0, "fouls": 0, "leagues": set()}

        if refs_needing_more:
            for other_code in LEAGUE_CODES.values():
                if other_code == league_code:
                    continue
                other_cache = self._load_cache(other_code)
                if not other_cache:
                    continue
                for mid2, detail2 in other_cache.items():
                    ref2 = detail2.get("referee")
                    if not ref2 or ref2 not in refs_needing_more:
                        continue
                    ref_stats_map[ref2]["matches"] += 1
                    ref_stats_map[ref2]["penalties"] += len(penalties_awarded(detail2))
                    ref_stats_map[ref2]["yellows"] += sum(1 for c in detail2.get("cards", []) if c.get("card") == "YELLOW")
                    ref_stats_map[ref2]["reds"] += sum(1 for c in detail2.get("cards", []) if c.get("card") != "YELLOW")
                    ref_stats_map[ref2]["leagues"].add(other_code)

        # ── Fallback: Transfermarkt referee stats for refs with 0 FD matches ──
        tm_ref_stats = self._load_tm_referee_stats()
        for rn, rs in ref_stats_map.items():
            if rs["matches"] < 3 and tm_ref_stats:
                tm = tm_ref_stats.get(rn)
                if tm and tm.get("appearances", 0) >= 3:
                    rs["matches"] = tm["appearances"]
                    rs["penalties"] = tm.get("penalties", 0)
                    rs["yellows"] = tm.get("yellows", 0)
                    rs["reds"] = tm.get("reds", 0) + tm.get("second_yellows", 0)
                    rs["leagues"].add("TM")

        results = []
        # ── Model v2: recalibrated weights ──
        # Max weights for factor visualization
        max_weights = {
            "astinenza": 15, "attacco": 12, "difesa_avv": 15, "arbitro": 12,
            "casa": 3, "storico": 8, "area_press": 10, "var": 5,
            "importanza": 5, "h2h": 5, "trend": 5,
        }

        # Build player positions map for faster lookup
        player_positions = self._build_player_positions(cache)

        # ── Pre-compute league-wide referee average (B3 fix) ──
        league_avg_ppm = 0
        ref_ppms = []
        for rn, rs in ref_stats_map.items():
            if rs["matches"] >= 3:
                ref_ppms.append(rs["penalties"] / rs["matches"])
        league_avg_ppm = round(sum(ref_ppms) / len(ref_ppms), 3) if ref_ppms else 0.21

        # ── Pre-compute H2H penalty map (M6) ──
        h2h_penalty_map = self._build_h2h_penalty_map(cache)

        # ── Pre-compute team recent penalty trend (M7) ──
        team_recent_trend = self._build_recent_penalty_trend(season_cache, window=5)

        # ── Load VAR stats (M5) ──
        var_stats_data = self._load_var_stats()

        latest_md = max((d.get("matchday") or 0 for d in season_cache.values()), default=0)

        # ── Modello v3: tassi di rigori (Poisson) ──
        # La probabilità viene da quanti rigori la squadra ottiene a partita, quanti
        # ne concede l'avversario e quanti ne fischia l'arbitro, ognuno avvicinato
        # alla media della lega quando i dati sono pochi. I punteggi dei fattori
        # restano solo come informazione. L'astinenza non conta: i rigori non
        # "spettano" a chi non ne ha da tempo.
        PREV_W = 0.5      # stagione scorsa a metà peso
        K_TEAM = 100      # partite "virtuali" di media lega per squadra (prova: 10 peggio della media)
        K_REF = 200       # arbitro: nelle prove conta pochissimo

        def _team_counts(source):
            out = {}
            for d in source.values():
                h, a = d.get("home_id"), d.get("away_id")
                for t in (h, a):
                    if t is not None:
                        out.setdefault(t, {"m": 0, "for": 0, "against": 0})["m"] += 1
                for g in penalties_awarded(d):
                    gt = g.get("team_id")
                    opp = a if gt == h else h if gt == a else None
                    if gt in out: out[gt]["for"] += 1
                    if opp in out: out[opp]["against"] += 1
            return out

        cnt_cur = _team_counts(season_cache)
        cnt_prev = _team_counts(prev_cache)
        _pens = sum(c["for"] for c in cnt_cur.values())
        _tm = sum(c["m"] for c in cnt_cur.values())
        if _tm < 60:  # inizio stagione: aiuta con la stagione scorsa
            _pens += PREV_W * sum(c["for"] for c in cnt_prev.values())
            _tm += PREV_W * sum(c["m"] for c in cnt_prev.values())
        league_rate = (_pens / _tm) if _tm > 0 else 0.12  # rigori per squadra a partita

        def _team_rate(team_id, key):
            c = cnt_cur.get(team_id, {"m": 0, "for": 0, "against": 0})
            pv = cnt_prev.get(team_id, {"m": 0, "for": 0, "against": 0})
            num = c[key] + PREV_W * pv[key] + league_rate * K_TEAM
            den = c["m"] + PREV_W * pv["m"] + K_TEAM
            return num / den

        for tid, stats in team_stats.items():
            if stats["played"] < 5: continue

            # ── F1. Astinenza (max 15) — B5 fix: plateau con rendimenti decrescenti ──
            # Partite giocate DALLA SQUADRA dopo l'ultimo rigore: 0 = rigore nell'ultima
            last_pen = None
            abstinence = 0
            for mid, detail in sorted(season_cache.items(), key=lambda x: (x[1].get("matchday") or 0), reverse=True):
                if tid not in (detail.get("home_id"), detail.get("away_id")):
                    continue
                if any(g.get("team_id") == tid for g in penalties_awarded(detail)):
                    last_pen = detail
                    break
                abstinence += 1
            # Diminishing returns: first 5 matchdays = 2pt each, then 1pt each, cap 15
            if abstinence <= 5:
                f_ast = abstinence * 2
            else:
                f_ast = 10 + (abstinence - 5)
            f_ast = min(15, f_ast)

            # ── F2. Attacco (max 12) ──
            avg_g = (stats.get("goals_for", 0) / stats["played"]) if stats["played"] > 0 else 0
            f_att = min(12, round(avg_g * 6))

            # ── F3. Vulnerabilità difensiva avversario (max 15) — B4 fix ──
            # Uses opponent's fouls_committed (Sportmonks M3) + goals_against (FD)
            nm = next_matches.get(tid)
            f_dif = 7  # Default (neutral)
            opp_id = None
            opp_sm_team = None
            if nm:
                opp_name = nm["opponent"]
                opp_id = next((sid for sid, s in team_stats.items() if s["team"] == opp_name), None)
                if opp_id and opp_id in team_stats:
                    opp_played = team_stats[opp_id]["played"]
                    # Component 1: goals conceded (max 8)
                    opp_avg_ga = (team_stats[opp_id].get("goals_against", 0) / opp_played) if opp_played > 0 else 1
                    f_dif_goals = min(8, round(opp_avg_ga * 4))
                    # Component 2: opponent fouls committed per game (max 7) — from Sportmonks (M3)
                    f_dif_fouls = 4  # default neutral
                    opp_sm_team = self._team_row(sportmonks_team_stats, opp_name)
                    if opp_sm_team and opp_sm_team.get("total_apps", 0) > 0:
                        opp_fouls_pg = opp_sm_team["fouls_committed"] / opp_sm_team["total_apps"] * 11
                        # Average ~12 fouls/game, scale: 15+ = 7, 12 = 4, <9 = 1
                        if opp_fouls_pg >= 16:
                            f_dif_fouls = 7
                        elif opp_fouls_pg >= 14:
                            f_dif_fouls = 6
                        elif opp_fouls_pg >= 12:
                            f_dif_fouls = 4
                        elif opp_fouls_pg >= 10:
                            f_dif_fouls = 3
                        else:
                            f_dif_fouls = 1
                    # Also factor in penalties conceded by opponent
                    opp_pens_against = team_stats[opp_id].get("penalties_against", 0)
                    opp_pen_bonus = min(3, opp_pens_against)  # up to +3 if they concede many
                    f_dif = min(15, f_dif_goals + f_dif_fouls + opp_pen_bonus)
                    # Clamp to avoid extremes for low-sample
                    if opp_played < 10:
                        f_dif = min(f_dif, 10)

            # ── F4. Arbitro (max 12) — B3 fix: normalized to league average ──
            f_ref = 0
            ref_name = None
            ref_matches = 0
            ref_ppm = 0
            ref_cards_pm = 0
            has_referee = False
            if nm:
                ref_name = nm.get("referee")
                if ref_name and ref_name in ref_stats_map:
                    has_referee = True
                    rs = ref_stats_map[ref_name]
                    ref_matches = rs["matches"]
                    if ref_matches >= 3:
                        ref_ppm = round(rs["penalties"] / ref_matches, 2)
                        ref_cards_pm = round((rs["yellows"] + rs["reds"]) / ref_matches, 1)
                        # Normalized: deviation from league average
                        if league_avg_ppm > 0:
                            ratio = ref_ppm / league_avg_ppm
                            if ratio >= 2.0:
                                f_ref = 12
                            elif ratio >= 1.6:
                                f_ref = 10
                            elif ratio >= 1.3:
                                f_ref = 8
                            elif ratio >= 1.0:
                                f_ref = 6
                            elif ratio >= 0.7:
                                f_ref = 4
                            elif ratio >= 0.4:
                                f_ref = 2
                            else:
                                f_ref = 0
                        else:
                            f_ref = 6  # neutral if no league data

            # ── F5. Casa/Trasferta (max 3) — B1 fix: data shows 49/51 ──
            # Minimal bonus — real data shows almost no home advantage for penalties
            f_casa = 2 if nm and nm.get("is_home") else 1

            # ── F6. Storico rigori (max 8) — B2 note: only scored penalties tracked ──
            pen_rate = (stats["penalties_for"] / stats["played"]) if stats["played"] > 0 else 0
            f_sto = min(8, round(pen_rate * 20))

            # ── F7. Area pressure: fouls drawn + dribbling (max 10) — M1 + M2 ──
            f_area = 0
            sm_team = self._team_row(sportmonks_team_stats, stats["team"])
            team_adv = {}
            if sm_team and sm_team.get("total_apps", 0) > 0:
                total_apps = sm_team["total_apps"] or 1
                fd_pg = round(sm_team["fouls_drawn"] / total_apps * 11, 1)
                drib_pg = round(sm_team["dribbles_success"] / total_apps * 11, 1)
                shots_pg = round(sm_team["shots_total"] / total_apps * 11, 1)
                team_adv = {
                    "fouls_drawn_pg": fd_pg,
                    "dribbles_pg": drib_pg,
                    "shots_pg": shots_pg,
                    "big_chances": sm_team["big_chances_created"],
                    "key_passes_pg": round(sm_team["key_passes"] / total_apps * 11, 1),
                    "fouls_committed_pg": round(sm_team.get("fouls_committed", 0) / total_apps * 11, 1),
                }
                # Fouls drawn score (max 6): >12/g = 6, >10 = 4, >8 = 3, else 1
                if fd_pg >= 12:
                    f_fd = 6
                elif fd_pg >= 10:
                    f_fd = 4
                elif fd_pg >= 8:
                    f_fd = 3
                else:
                    f_fd = 1
                # Dribbling score (max 4): >6/g = 4, >4 = 3, >2 = 2, else 1
                if drib_pg >= 6:
                    f_dr = 4
                elif drib_pg >= 4:
                    f_dr = 3
                elif drib_pg >= 2:
                    f_dr = 2
                else:
                    f_dr = 1
                f_area = min(10, f_fd + f_dr)

            # ── F8. VAR tendency arbitro (max 5) — M5 ──
            f_var = 0
            var_ref_data = None
            if has_referee and ref_name and var_stats_data:
                var_refs_all = var_stats_data.get("referees", {})
                avg_vpm = var_stats_data.get("avg_var_per_match", 0.5)
                # Exact match first, then surname fuzzy
                var_ref_data = var_refs_all.get(ref_name)
                if not var_ref_data and ref_name:
                    ref_surname = ref_name.split()[-1].lower()
                    for vn, vd in var_refs_all.items():
                        if vn.split()[-1].lower() == ref_surname:
                            var_ref_data = vd
                            break
                if var_ref_data and var_ref_data.get("matches", 0) >= 3:
                    vpm = var_ref_data["var_per_match"]
                    var_pen = var_ref_data.get("var_penalty", 0)
                    # Referees who go to VAR often AND have penalty-related reviews
                    if vpm >= avg_vpm * 1.3 and var_pen >= 2:
                        f_var = 5
                    elif vpm >= avg_vpm * 1.0 and var_pen >= 1:
                        f_var = 3
                    elif vpm >= avg_vpm * 0.6:
                        f_var = 2
                    else:
                        f_var = 0

            # ── F9. Importanza partita (max 5) — M4 ──
            f_imp = 0
            if standings and nm:
                team_pos = next((s.get("position", 0) for s in standings if s.get("team_id") == tid), 0)
                opp_pos = next((s.get("position", 0) for s in standings if s.get("team_id") == opp_id), 0) if opp_id else 0
                total_teams = len(standings) or 20
                # Last 5 matchdays → higher importance
                remaining = (total_teams - 1) * 2 - latest_md  # approximate remaining matchdays
                if remaining <= 4:
                    f_imp += 3  # season finale
                elif remaining <= 8:
                    f_imp += 1
                # Relegation/title battle → more intense, more fouls, more penalties
                if team_pos <= 3 or team_pos >= total_teams - 3:
                    f_imp += 1
                if opp_pos <= 3 or opp_pos >= total_teams - 3:
                    f_imp += 1
                f_imp = min(5, f_imp)

            # ── F10. H2H rigori (max 5) — M6 ──
            f_h2h = 0
            h2h_pens_total = 0
            h2h_matches_total = 0
            if opp_id:
                pair = tuple(sorted([tid, opp_id]))
                h2h_info = h2h_penalty_map.get(pair)
                if h2h_info:
                    h2h_pens_total = h2h_info["penalties"]
                    h2h_matches_total = h2h_info["matches"]
                    h2h_rate = h2h_pens_total / h2h_matches_total if h2h_matches_total > 0 else 0
                    if h2h_rate >= 0.8:
                        f_h2h = 5
                    elif h2h_rate >= 0.5:
                        f_h2h = 3
                    elif h2h_pens_total >= 1:
                        f_h2h = 1

            # ── F11. Trend recente rigori (range -5 to +5) — M7 ──
            f_trend = 0
            trend_data = team_recent_trend.get(tid)
            if trend_data:
                recent_pens = trend_data["penalties"]
                recent_matches = trend_data["matches"]
                season_rate = pen_rate  # from F6
                if recent_matches >= 3:
                    recent_rate = recent_pens / recent_matches
                    if season_rate > 0:
                        trend_ratio = recent_rate / season_rate if season_rate > 0 else 1
                    else:
                        trend_ratio = 1 + recent_pens  # if no season pens, any recent is hot
                    if trend_ratio >= 2.0:
                        f_trend = 5
                    elif trend_ratio >= 1.5:
                        f_trend = 3
                    elif trend_ratio >= 1.0:
                        f_trend = 1
                    elif trend_ratio >= 0.5:
                        f_trend = -2
                    else:
                        f_trend = -5  # cold streak

            # ── Penalty takers (B2 note: only scored penalties from FD goals[]) ──
            # Rigoristi della stagione in corso; se quest'anno la squadra non ha
            # ancora segnato rigori, quelli della stagione scorsa (segnalati)
            def _takers_from(source, prev_season):
                found = {}
                for mid, detail in source.items():
                    for g in penalties_awarded(detail):
                        if g.get("team_id") == tid:
                            pid = g.get("scorer_id") or g.get("scorer")
                            if pid:
                                if pid not in found:
                                    found[pid] = {"player": g.get("scorer", "Unknown"), "taken": 0, "scored": 0,
                                                  "prev_season": prev_season}
                                found[pid]["taken"] += 1
                                if g.get("scored", True):
                                    found[pid]["scored"] += 1
                return found
            takers = _takers_from(season_cache, False) or _takers_from(prev_cache, True)

            # ── Probabilità (modello v3) ──
            rate_for = _team_rate(tid, "for")
            opp_against = _team_rate(opp_id, "against") if opp_id else league_rate
            opp_mult = opp_against / league_rate if league_rate > 0 else 1.0
            ref_mult = 1.0
            if has_referee and ref_name in ref_stats_map:
                rs_ = ref_stats_map[ref_name]
                per_match = 2 * league_rate  # rigori a partita (due squadre)
                ref_rate = (rs_["penalties"] + per_match * K_REF) / (rs_["matches"] + K_REF)
                ref_mult = ref_rate / per_match if per_match > 0 else 1.0
            home_mult = 1.05 if nm and nm.get("is_home") else 0.95
            expected = rate_for * opp_mult * ref_mult * home_mult
            prob = round((1.0 - math.exp(-expected)) * 100)
            f_ast = 0  # non usata (vedi sopra); i giorni di astinenza restano in "abstinence"

            results.append({
                "team_id": tid,
                "team": stats["team"],
                "abstinence": abstinence,
                "last_penalty": _penalty_label(last_pen),
                "penalties_total": stats["penalties_for"],
                "penalties_against": stats["penalties_against"],
                "matches_played": stats["played"],
                "next_match": f"vs {nm['opponent']}" if nm else "",
                "has_referee": has_referee,
                "referee": ref_name,
                "referee_matches": ref_matches,
                "referee_ppm": ref_ppm,
                "referee_cards_pm": ref_cards_pm if has_referee else 0,
                "referee_cross_league": len(ref_stats_map.get(ref_name, {}).get("leagues", set())) > 1 if ref_name else False,
                "referee_leagues": len(ref_stats_map.get(ref_name, {}).get("leagues", set())) if ref_name else 0,
                "league_avg_ppm": league_avg_ppm,
                "penalty_takers": sorted(takers.values(), key=lambda x: x["taken"], reverse=True),
                "factors": {
                    "astinenza": f_ast,
                    "attacco": f_att,
                    "difesa_avv": f_dif,
                    "arbitro": f_ref,
                    "casa": f_casa,
                    "storico": f_sto,
                    "area_press": f_area,
                    "var": f_var,
                    "importanza": f_imp,
                    "h2h": f_h2h,
                    "trend": f_trend,
                },
                "max_weights": max_weights,
                "probability_score": max(0, min(95, prob)),
                "expected_penalties": round(expected, 3),
                "pen_rate_for": round(rate_for, 3),
                "opp_rate_against": round(opp_against, 3),
                "referee_mult": round(ref_mult, 2),
                "league_rate": round(league_rate, 3),
                "advanced_stats": team_adv,
                "h2h_penalties": h2h_pens_total,
                "h2h_matches": h2h_matches_total,
                "var_ref": {
                    "var_per_match": var_ref_data["var_per_match"],
                    "var_penalty": var_ref_data.get("var_penalty", 0),
                    "var_overturn_pct": var_ref_data.get("var_overturn_pct", 0),
                } if var_ref_data else None,
                "trend_recent": {
                    "penalties": trend_data["penalties"],
                    "matches": trend_data["matches"],
                } if trend_data else None,
            })
            
        return sorted(results, key=lambda x: x["probability_score"], reverse=True)

    def get_suspended_for_league(self, league_key: str, current_ids: set = None):
        """Squalificati per la PROSSIMA partita: team_id -> [{player, reason}].

        Solo stagione in corso (prima prendeva la giornata più alta della cache,
        cioè la 38ª della stagione scorsa). Per ogni squadra guarda la SUA ultima
        partita giocata: espulsione (rosso o doppio giallo) oppure 5°, 10°, 15°
        giallo stagionale preso proprio in quella partita."""
        league_code = LEAGUE_CODES.get(league_key)
        if not league_code: return {}
        cache = self._load_cache(league_code)
        if not cache: return {}
        if current_ids is None:
            current_ids = self.current_season_ids(league_code)
        season = {k: d for k, d in cache.items() if current_ids is None or str(k) in current_ids}
        if not season:
            return {}
        season = in_calendar_order(season, league_code)

        # Ultima partita di ogni squadra (la più recente per data, non per numero di giornata)
        last_match = {}
        for mid, d in season.items():
            md = d.get("matchday") or 0
            for tid in (d.get("home_id"), d.get("away_id")):
                if tid is not None and md >= last_match.get(tid, (-1, None))[0]:
                    last_match[tid] = (md, mid)

        # Gialli stagionali fino all'ultima partita di ogni squadra, in ordine
        yellows_before = {}
        for mid, d in sorted(season.items(), key=lambda x: x[1].get("matchday") or 0):
            for c in d.get("cards", []):
                if c.get("card") == "YELLOW" and c.get("player_id") is not None:
                    yellows_before.setdefault(c["player_id"], []).append(mid)

        suspensions = {}
        for tid, (md, mid) in last_match.items():
            d = season[mid]
            seen = set()
            for c in d.get("cards", []):
                if c.get("team_id") != tid:
                    continue
                pid, kind = c.get("player_id"), c.get("card")
                reason = None
                if kind in ("RED", "YELLOW_RED", "SECOND_YELLOW"):
                    reason = "Squalifica (Espulsione)"
                elif kind == "YELLOW" and pid is not None:
                    mids = yellows_before.get(pid, [])
                    n = len(mids)
                    # il giallo che porta a 5/10/15 è stato preso in questa partita
                    if n and n % 5 == 0 and mids[-1] == mid:
                        reason = f"Squalifica ({n}ª ammonizione)"
                if reason and (pid, reason) not in seen:
                    seen.add((pid, reason))
                    suspensions.setdefault(tid, []).append({"player": c.get("player"), "reason": reason})
        return suspensions

    @staticmethod
    def _load_sportmonks_team_stats(league_key=None) -> dict:
        """Somme per squadra dei numeri dei giocatori (falli fatti e subiti, dribbling…),
        solo stagione in corso e solo il campionato della partita. Prima sommava tutte le
        righe salvate: stagioni passate, giocatori andati via, doppioni Sportmonks, e coi
        nomi di football-data trovava solo le righe vecchie di Sportmonks.
        Chiave: nome della squadra in minuscolo."""
        import sqlite3
        from db.database import CURRENT_SEASON
        db_league = TEAM_STATS_LEAGUE.get(league_key)
        result = {}
        try:
            conn = sqlite3.connect('data/betanalyzer.db', timeout=30)
            cursor = conn.cursor()
            cursor.execute(f"""
                SELECT pi.team_name,
                       COUNT(*) as num_players,
                       SUM(JSON_EXTRACT(psc.stats_json, '$.appearances')) as total_apps,
                       SUM(JSON_EXTRACT(psc.stats_json, '$.fouls_drawn')) as fouls_drawn,
                       SUM(JSON_EXTRACT(psc.stats_json, '$.fouls_committed')) as fouls_committed,
                       SUM(JSON_EXTRACT(psc.stats_json, '$.dribbles_success')) as dribbles_success,
                       SUM(JSON_EXTRACT(psc.stats_json, '$.shots_total')) as shots_total,
                       SUM(JSON_EXTRACT(psc.stats_json, '$.big_chances_created')) as big_chances,
                       SUM(JSON_EXTRACT(psc.stats_json, '$.key_passes')) as key_passes,
                       SUM(JSON_EXTRACT(psc.stats_json, '$.tackles')) as tackles
                FROM player_info pi
                JOIN {CURRENT_SEASON}
                JOIN player_stats_cache psc ON psc.player_id = pi.player_id AND psc.team_id = pi.team_id
                    AND psc.season_id = cur.sid
                WHERE JSON_EXTRACT(psc.stats_json, '$.appearances') > 0
                  AND (? IS NULL OR pi.league_id = ?)
                GROUP BY pi.team_name
            """, (db_league, db_league))
            for row in cursor.fetchall():
                team_name, n_players, total_apps, fd, fc, drib, shots, bc, kp, tackles = row
                if team_name:
                    result[team_name.lower()] = {
                        "players": int(n_players or 0),
                        "total_apps": int(total_apps or 0),
                        "fouls_drawn": int(fd or 0),
                        "fouls_committed": int(fc or 0),
                        "dribbles_success": int(drib or 0),
                        "shots_total": int(shots or 0),
                        "big_chances_created": int(bc or 0),
                        "key_passes": int(kp or 0),
                        "tackles": int(tackles or 0),
                    }
            conn.close()
        except Exception as e:
            logger.warning("Sportmonks team stats load error: %s", e)
        return result

    @staticmethod
    def _team_row(team_stats: dict, name: str):
        """Numeri della squadra col nome più simile (nomi football-data contro Sofascore)."""
        from logic.market_probs import _similarity
        if not team_stats or not name:
            return None
        if name.lower() in team_stats:
            return team_stats[name.lower()]
        best = max(team_stats, key=lambda k: _similarity(name, k))
        return team_stats[best] if _similarity(name, best) >= 0.8 else None

    @staticmethod
    def _build_h2h_penalty_map(cache: dict) -> dict:
        """Build map of (team_a, team_b) sorted tuple -> {matches, penalties}.
        M6: H2H penalty history for head-to-head matchups."""
        h2h = {}
        for mid, d in cache.items():
            h_id = d.get("home_id")
            a_id = d.get("away_id")
            if not h_id or not a_id:
                continue
            pair = tuple(sorted([h_id, a_id]))
            if pair not in h2h:
                h2h[pair] = {"matches": 0, "penalties": 0}
            h2h[pair]["matches"] += 1
            h2h[pair]["penalties"] += len(penalties_awarded(d))
        return h2h

    @staticmethod
    def _build_recent_penalty_trend(cache: dict, window: int = 5) -> dict:
        """Build per-team recent penalty trend from last N matchdays.
        M7: momentum indicator — hot or cold streak."""
        latest_md = max((d.get("matchday") or 0 for d in cache.values()), default=0)
        cutoff_md = latest_md - window

        team_trend = {}
        for mid, d in cache.items():
            md = d.get("matchday") or 0
            if md <= cutoff_md:
                continue
            h_id = d.get("home_id")
            a_id = d.get("away_id")
            for tid in [h_id, a_id]:
                if not tid:
                    continue
                if tid not in team_trend:
                    team_trend[tid] = {"matches": 0, "penalties": 0}
                team_trend[tid]["matches"] += 1
            for g in penalties_awarded(d):
                if True:
                    gtid = g.get("team_id")
                    if gtid and gtid in team_trend:
                        team_trend[gtid]["penalties"] += 1
        return team_trend

    @staticmethod
    def _load_var_stats() -> dict | None:
        """Load VAR stats from var_stats.json. M5: VAR tendency per referee."""
        try:
            var_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "var_stats.json")
            if os.path.exists(var_path):
                with open(var_path) as f:
                    return json.load(f)
        except Exception as e:
            logger.warning("VAR stats load error: %s", e)
        return None

    @staticmethod
    def _load_tm_referee_stats() -> dict:
        """Load Transfermarkt referee stats fallback from referee_tm_stats.json.
        Returns dict keyed by referee name with season stats."""
        try:
            tm_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "referee_tm_stats.json")
            if os.path.exists(tm_path):
                with open(tm_path) as f:
                    data = json.load(f)
                return data.get("referees", {})
        except Exception as e:
            logger.warning("TM referee stats load error: %s", e)
        return {}

    def _build_player_positions(self, cache):
        """Helper to build a map of player_id -> position from cache."""
        player_positions = {}
        for detail in cache.values():
            for pid, pos in detail.get("player_positions", {}).items():
                if pid not in player_positions:
                    player_positions[int(pid)] = pos
        return player_positions

    def get_score_frequency(self, league_code: str, limit: int = 5) -> list:
        cache = self._load_cache(league_code)
        if not cache: return []
        # Solo quest'anno: prima mescolava le due stagioni della cache
        cache = current_season_only(cache, league_code, self.current_season_ids(league_code))

        scores = {}
        total = 0
        for mid, d in cache.items():
            score_data = d.get("score", {})
            if not score_data: continue
            
            ft = score_data.get("fullTime", {})
            h, a = ft.get("home"), ft.get("away")
            
            if h is not None and a is not None:
                res = f"{h}-{a}"
                scores[res] = scores.get(res, 0) + 1
                total += 1
        
        if total == 0: return []
        
        sorted_scores = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        results = []
        for res, count in sorted_scores[:limit]:
            results.append({
                "score": res,
                "count": count,
                "percentage": round((count / total) * 100, 1)
            })
        return results

    def get_referee_data_for_league(self, league_key: str) -> dict:
        """Restituisce dati arbitro, diffidati e rigoristi per i match imminenti."""
        from .penalties import LEAGUE_CODES
        league_code = LEAGUE_CODES.get(league_key)
        if not league_code: return {}
        
        cache = self._load_cache(league_code)
        if not cache: return {}
        
        standings = self._get_standings(league_code)
        standings_map = {s["team_id"]: s for s in standings}
        
        # Statistiche Arbitri
        ref_stats_map = {} # name -> {matches, yellows, reds, penalties}
        for mid, detail in cache.items():
            for ref in detail.get("referees", []):
                name = ref.get("name")
                if not name: continue
                if name not in ref_stats_map:
                    ref_stats_map[name] = {"matches": 0, "yellows": 0, "reds": 0, "penalties": 0}
                ref_stats_map[name]["matches"] += 1
                ref_stats_map[name]["yellows"] += sum(1 for c in detail.get("cards", []) if c.get("card") == "YELLOW")
                ref_stats_map[name]["reds"] += sum(1 for c in detail.get("cards", []) if c.get("card") != "YELLOW")
                ref_stats_map[name]["penalties"] += len(penalties_awarded(detail))

        # Rigoristi e Diffidati
        current_ids = self.current_season_ids(league_code)
        current_matchday = max((m.get("matchday") or 0 for mid, m in cache.items()
                                if current_ids is None or str(mid) in current_ids), default=30)
        diffidati_map = self._build_diffida_status(cache, league_code, current_matchday, current_ids)
        
        results = {}
        # Cerchiamo i match imminenti per associare l'arbitro
        scheduled = self._get(f"/competitions/{league_code}/matches", params={"status": "SCHEDULED,TIMED"})
        if scheduled:
            for m in scheduled.get("matches", []):
                h_name, a_name = m["homeTeam"]["name"], m["awayTeam"]["name"]
                h_id, a_id = m["homeTeam"]["id"], m["awayTeam"]["id"]
                
                ref_name = None
                for ref in m.get("referees", []):
                    ref_name = ref.get("name")
                    break
                
                stats = {"matches": 0, "cards_per_match": 0, "penalties_per_match": 0}
                if ref_name and ref_name in ref_stats_map:
                    rs = ref_stats_map[ref_name]
                    stats = {
                        "matches": rs["matches"],
                        "cards_per_match": round((rs["yellows"] + rs["reds"]) / rs["matches"], 2),
                        "penalties_per_match": round(rs["penalties"] / rs["matches"], 2)
                    }

                # Diffidati (tentiamo di recuperare i nomi reali)
                h_diff = []
                a_diff = []
                # (Miglioreremo questo punto in seguito con un lookup nomi)

                results[(h_name, a_name)] = {
                    "referee": ref_name or "N/D",
                    "stats": stats,
                    "home_diffidati": [], # Placeholder se non abbiamo nomi
                    "away_diffidati": [],
                    "home_position": standings_map.get(h_id, {}).get("position", 0),
                    "away_position": standings_map.get(a_id, {}).get("position", 0)
                }
        return results

    def upgrade_missed_penalties(self, league_code, limit=800):
        """Aggiunge i rigori sbagliati/parati alle partite salvate da Sofascore
        prima che venissero registrati (ss_version < 2). Una chiamata per
        partita (solo gli eventi), poi la partita non viene più toccata."""
        cache = self._load_cache(league_code)
        todo = [mid for mid, d in cache.items()
                if d.get("source") == "sofascore" and d.get("ss_version", 1) < 2 and d.get("sofascore_event_id")]
        if not todo:
            return 0
        from scraper.sofascore_details import _ss_get, SofascoreUnavailable, penalties_from_incidents
        changed = 0
        for mid in todo[:limit]:
            d = cache[mid]
            try:
                data = _ss_get(f"/event/{d['sofascore_event_id']}/incidents")
            except SofascoreUnavailable:
                logger.warning(f"{league_code}: Sofascore non risponde, rigori sbagliati al prossimo giro")
                break
            names = {}
            for k, v in (d.get("players") or {}).items():
                if isinstance(v, dict) and v.get("name"):
                    try:
                        names[v["name"].lower()] = int(k)
                    except (TypeError, ValueError):
                        pass
            d["penalties"] = penalties_from_incidents(
                (data or {}).get("incidents", []), d.get("home_id"), d.get("away_id"),
                lambda player, is_home: names.get((player.get("name") or "").lower()),
                d.get("goals", []))
            d["ss_version"] = 2
            changed += 1
            time.sleep(0.3)
        if changed:
            self._save_cache(league_code, cache)
            logger.info(f"{league_code}: rigori sbagliati aggiunti a {changed} partite "
                        f"({len(todo) - changed} al prossimo giro)")
        return changed

    def refresh_rosters(self, league_code):
        """Riscarica le rose football-data più vecchie di 7 giorni per le squadre
        del campionato (il nightly_sync lo fa solo per i 5 principali). Servono a
        collegare i giocatori Sofascore agli id football-data."""
        refreshed = 0
        for s in self._get_standings(league_code) or []:
            tid = s.get("team_id")
            path = os.path.join(CACHE_DIR, f"team_{tid}.json")
            if not tid or (os.path.exists(path) and time.time() - os.path.getmtime(path) < 86400 * 7):
                continue
            time.sleep(6.5)  # piano gratuito: 10 richieste al minuto
            if self._get_team_info(tid):
                refreshed += 1
        if refreshed:
            logger.info(f"{league_code}: {refreshed} rose aggiornate")
        return refreshed

    IDS_VERSION = 2  # da quando la data di nascita da sola non basta più a collegare un giocatore

    def repair_swapped_ids(self, league_code, finished=None, limit=120):
        """Partite Sofascore della stagione in corso dove due giocatori sono finiti sullo stesso
        id (nati lo stesso giorno) o lo stesso giocatore ne ha due: si rileggono da Sofascore.
        Ogni partita si rilegge una volta sola. Ritorna quante ne ha corrette."""
        from scraper.sofascore_details import SofascoreDetails, same_person, _norm_person
        cache = self._load_cache(league_code)
        if finished is None:
            finished = (self._get(f"/competitions/{league_code}/matches", params={"status": "FINISHED"}) or {}).get("matches", [])
        current = {str(m["id"]): m for m in finished}
        names, ids = {}, {}
        for d in cache.values():
            for k, v in (d.get("players") or {}).items():
                if isinstance(v, dict) and v.get("name") and str(k).isdigit():
                    names.setdefault(str(k), set()).add(v["name"])
                    ids.setdefault((_norm_person(v["name"]), v.get("team_id")), set()).add(str(k))
        wrong = {k for k, ns in names.items() if any(not same_person(a, b) for a in ns for b in ns)}
        wrong |= {k for ks in ids.values() if len(ks) > 1 for k in ks}
        todo = [mid for mid, d in cache.items() if mid in current and d.get("source") == "sofascore"
                and d.get("ids_version", 1) < self.IDS_VERSION and wrong & set(d.get("players") or {})][:limit]
        if not todo:
            return 0
        ss, fixed = SofascoreDetails(league_code, roster_loader=self._get_team_info), 0
        for mid in todo:
            try:
                entry = ss.build_entry(current[mid])
            except Exception as e:
                logger.warning(f"{league_code}: Sofascore non risponde ({e}), id da correggere al prossimo giro")
                break
            # Mai sostituire una partita completa con una senza formazioni
            if entry and len(entry.get("lineup_ids") or []) >= 22:
                # Come il resto della cache: chiavi testo
                for key in ("players", "player_positions"):
                    entry[key] = {str(k): v for k, v in entry[key].items()}
                cache[mid].update(entry, ids_version=self.IDS_VERSION)
                fixed += 1
        if fixed:
            self._save_cache(league_code, cache)
            logger.info(f"{league_code}: {fixed} partite rilette per giocatori scambiati")
        return fixed

    def remap_fallback_ids(self, league_code, current_ids=None):
        """Partite Sofascore della stagione in corso: sostituisce gli id di riserva
        (negativi, giocatore non trovato nella rosa football-data al momento del
        salvataggio) con l'id football-data, se ora il nome corrisponde in modo
        univoco nella rosa aggiornata. Altrimenti lo stesso giocatore resta
        diviso fra due id e i suoi gialli (e le diffide) si spezzano."""
        from scraper.sofascore_details import match_in_squad, _norm_person
        cache = self._load_cache(league_code)
        # Stesso nome e stessa squadra già collegati in un'altra partita (di solito
        # grazie alla data di nascita, che qui non c'è: "Sorriso", "Ygor Vinhas"...)
        known = {}
        for d in cache.values():
            for k, v in (d.get("players") or {}).items():
                if isinstance(v, dict) and v.get("name") and str(k).isdigit():
                    known.setdefault((_norm_person(v["name"]), v.get("team_id")), set()).add(int(k))
        # Chi cambia squadra dentro lo stesso campionato (Kean, Guðmundsson): vale il nome
        # completo, se in tutto il campionato appartiene a un solo id
        by_name = {}
        for (n, _), ks in known.items():
            if len(n.split()) >= 2:
                by_name.setdefault(n, set()).update(ks)
        # football-data a volte ha due id per la stessa persona ("Vitinha" e "Vitor Oliveira"):
        # stesso nome, stessa squadra, mai insieme nella stessa partita → vale quello con più partite
        seen_in, names_of = {}, {}
        for mid, d in cache.items():
            for k, v in (d.get("players") or {}).items():
                if str(k).isdigit():
                    seen_in.setdefault(int(k), set()).add(mid)
                    names_of.setdefault(int(k), set()).add(_norm_person((v or {}).get("name") if isinstance(v, dict) else ""))
        double = {}
        for ks in known.values():
            keep = max(ks, key=lambda k: (len(seen_in[k]), -k))
            for k in ks - {keep}:
                # un id usato anche da un'altra persona non si tocca: lo sistema repair_swapped_ids
                if not seen_in[k] & seen_in[keep] and len(names_of[k]) == 1:
                    double[k] = keep
        if current_ids is None:
            current_ids = self.current_season_ids(league_code)
        squads = {}

        def squad_of(tid):
            if tid not in squads:
                squads[tid] = ((self._get_team_info(tid) or {}).get("squad") or []) if tid else []
            return squads[tid]

        changed_entries = remapped = still = 0
        still_players = set()
        for mid, d in cache.items():
            if d.get("source") != "sofascore" or (current_ids is not None and str(mid) not in current_ids):
                continue
            # id negativi con nome e squadra
            neg = {}
            for k, v in (d.get("players") or {}).items():
                try:
                    pid = int(k)
                except (TypeError, ValueError):
                    continue
                if pid < 0 and isinstance(v, dict):
                    neg[pid] = (v.get("name"), v.get("team_id"))
            for c in d.get("cards", []):
                if (c.get("player_id") or 0) < 0:
                    neg.setdefault(c["player_id"], (c.get("player"), c.get("team_id")))
            for g in d.get("goals", []) + d.get("penalties", []):
                if (g.get("scorer_id") or 0) < 0:
                    neg.setdefault(g["scorer_id"], (g.get("scorer"), g.get("team_id")))
            present = {int(k) for k in (d.get("players") or {}) if str(k).lstrip("-").isdigit()}
            mapping = {k: double[k] for k in present if k in double and double[k] not in present}
            if not neg and not mapping:
                continue
            for pid, (name, tid) in neg.items():
                found = match_in_squad(name, squad_of(tid)) if name else None
                if not found and name:
                    ids = known.get((_norm_person(name), tid)) or by_name.get(_norm_person(name), set())
                    found = {"id": next(iter(ids))} if len(ids) == 1 else None
                # mai due giocatori sullo stesso id, né un id già presente nella partita
                if found and found.get("id") and found["id"] not in present \
                        and found["id"] not in mapping.values():
                    mapping[pid] = found["id"]
            still += sum(x not in mapping for x in neg)
            still_players.update(x for x in neg if x not in mapping)
            if not mapping:
                continue
            m = lambda x: mapping.get(x, x)
            for c in d.get("cards", []):
                c["player_id"] = m(c.get("player_id"))
            for g in d.get("goals", []) + d.get("penalties", []):
                g["scorer_id"] = m(g.get("scorer_id"))
                if "assist_id" in g:
                    g["assist_id"] = m(g.get("assist_id"))
            for sb in d.get("substitutions", []):
                sb["player_in_id"] = m(sb.get("player_in_id"))
                sb["player_out_id"] = m(sb.get("player_out_id"))
            for key in ("lineup_ids", "player_ids"):
                if isinstance(d.get(key), list):
                    d[key] = [m(x) for x in d[key]]
            for key in ("players", "player_positions"):
                if isinstance(d.get(key), dict):
                    d[key] = {str(m(int(k)) if str(k).lstrip("-").isdigit() else k): v
                              for k, v in d[key].items()}
            remapped += len(mapping)
            changed_entries += 1
        if changed_entries:
            self._save_cache(league_code, cache)
        if remapped or still:
            logger.info(f"{league_code}: id giocatori ricollegati {remapped}, "
                        f"ancora senza collegamento {len(still_players)} giocatori, {still} presenze (in {changed_entries} partite aggiornate)")
        return remapped

    def current_season_ids(self, league_code, finished_data=None):
        """Id (stringhe, come le chiavi della cache) delle partite giocate nella
        stagione in corso. La cache tiene anche la stagione scorsa: chi conta
        gialli "stagionali" o diffide deve guardare solo queste.
        None se football-data non risponde (allora si usa tutta la cache)."""
        data = finished_data
        if data is None:
            # Memo di 10 minuti: la chiedono molte pagine e il piano gratuito ha 10 richieste/min
            hit = _SEASON_IDS_MEMO.get(league_code)
            if hit and time.time() - hit[0] < 600:
                return hit[1]
            data = self._get(f"/competitions/{league_code}/matches", params={"status": "FINISHED"})
        ids = {str(m["id"]) for m in (data or {}).get("matches", []) if m.get("id")}
        if ids:
            _SEASON_IDS_MEMO[league_code] = (time.time(), ids)
        if not ids:
            logger.warning(f"{league_code}: partite della stagione in corso non disponibili, "
                           f"uso tutta la cache (gialli stagionali possono includere la stagione scorsa)")
            return None
        return ids

    def _build_diffida_status(self, cache, league_code, current_matchday, current_ids=None):
        """Builds a map of player_id -> (num_yellows, in_diffida).
        current_ids: solo le partite della stagione in corso (le diffide ripartono ogni anno)."""
        player_yellows = {}
        # Rules for top leagues: 5 yellows = 1 match suspension, then 10, 15...
        # Diffida is when player has 4, 9, 14... yellows.
        for mid, detail in cache.items():
            if current_ids is not None and str(mid) not in current_ids:
                continue
            for card in detail.get("cards", []):
                if card.get("card") == "YELLOW":
                    pid = card.get("player_id")
                    if pid:
                        player_yellows[pid] = player_yellows.get(pid, 0) + 1
        
        diffida_status = {}
        for pid, count in player_yellows.items():
            # A bit simplified: diffida at 4, 9, 14...
            in_diffida = (count % 5 == 4)
            diffida_status[pid] = {"yellows": count, "diffidato": in_diffida}
        return diffida_status
