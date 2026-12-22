"""
Dettagli partita da Sofascore nel formato della cache di PenaltyAnalyzer.

Il piano gratuito di football-data.org restituisce risultato e arbitro ma non
gol, cartellini, formazioni e sostituzioni. Questo modulo trova la stessa
partita su Sofascore e ricostruisce quei dati con le stesse chiavi che usano
rigori, cartellini, arbitri e marcatori.

Gli ID dei giocatori vengono convertiti in ID football-data usando le rose
(data/penalties/team_{id}.json, scaricate dal nightly) e la data di nascita;
i giocatori non trovati ricevono l'ID Sofascore col segno meno, così non si
scontrano con quelli di football-data.
"""

import difflib
import json
import logging
import os
import time
import unicodedata
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

SS_BASE = "https://www.sofascore.com/api/v1"
CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "penalties")

# Codice football-data → unique-tournament di Sofascore
SS_TOURNAMENTS = {
    "SA": 23,     # Serie A
    "PL": 17,     # Premier League
    "PD": 8,      # La Liga
    "BL1": 35,    # Bundesliga
    "FL1": 34,    # Ligue 1
    "DED": 37,    # Eredivisie
    "PPL": 238,   # Primeira Liga
    "ELC": 18,    # Championship
    "CL": 7,      # Champions League
    "BSA": 325,   # Brasileirão
}

SS_POSITIONS = {"G": "Goalkeeper", "D": "Defence", "M": "Midfield", "F": "Offence"}

CARD_CLASSES = {"yellow": "YELLOW", "red": "RED", "yellowRed": "YELLOW_RED"}

_NAME_NOISE = {
    "fc", "ac", "as", "ss", "ssc", "us", "acf", "afc", "cf", "bc", "sc", "sv", "vfb",
    "vfl", "tsg", "fsv", "rc", "rcd", "ogc", "losc", "calcio", "club", "de", "del",
    "football", "futbol", "1846", "1848", "1899", "1900", "1901", "1904", "1907",
    "1909", "1913", "1919", "hellas", "cfc", "ud", "ca", "sd", "rb",
}

_PROXIES = None
_login = os.environ.get("DATAIMPULSE_LOGIN", "")
_password = os.environ.get("DATAIMPULSE_PASSWORD", "")
if _login and _password:
    _host = os.environ.get("DATAIMPULSE_HOST", "gw.dataimpulse.com")
    _port = os.environ.get("DATAIMPULSE_PORT", "823")
    _url = f"http://{_login}:{_password}@{_host}:{_port}"
    _PROXIES = {"http": _url, "https": _url}

try:
    # Imita il browser anche a livello TLS: senza, Sofascore risponde spesso 403
    from curl_cffi import requests as _http
    _HTTP_KW = {"impersonate": "chrome"}
except ImportError:  # pragma: no cover
    import requests as _http
    _HTTP_KW = {"headers": {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.sofascore.com/",
        "Origin": "https://www.sofascore.com",
    }}


class SofascoreUnavailable(Exception):
    """Sofascore non ha risposto (blocco o rete): riprovare al giro successivo."""


def _ss_get(endpoint, retries=4):
    """JSON della risposta, None se Sofascore dice che non esiste (404).
    Se dopo tutti i tentativi non risponde, solleva SofascoreUnavailable."""
    for attempt in range(retries):
        try:
            r = _http.get(SS_BASE + endpoint, proxies=_PROXIES, timeout=20, **_HTTP_KW)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return None
            logger.warning(f"Sofascore HTTP {r.status_code} per {endpoint}")
        except Exception as e:
            logger.warning(f"Sofascore errore per {endpoint}: {e}")
        time.sleep(3 * (attempt + 1))
    raise SofascoreUnavailable(endpoint)


def _strip_accents(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))


def _norm_person(name):
    return " ".join(_strip_accents(name).lower().replace("-", " ").replace(".", " ").split())


ROSTER_MAX_AGE = 86400 * 7  # stessa validità di PenaltyAnalyzer._get_team_info


def same_person(a, b):
    """Due modi di scrivere lo stesso nome: "M'bala Nzola" e "Mbala N'Zola", "Kamaldeen" e
    "Kamal Deen Sulemana", "Bremer" e "Gleison Bremer". Il solo cognome uguale non basta."""
    a, b = _norm_person(a), _norm_person(b)
    ta, tb = set(a.split()), set(b.split())
    if not ta or not tb:
        return False
    ca, cb = ("".join(ch for ch in x if ch.isalnum()) for x in (a, b))
    return ta <= tb or tb <= ta or len(ta & tb) >= 2 or difflib.SequenceMatcher(None, ca, cb).ratio() > 0.8


def _name_hint(a, b):
    """Nomi compatibili tra chi è nato lo stesso giorno: una parola in comune o lo stesso
    inizio ("Vitinha" e "Vitor Oliveira")."""
    ta, tb = _norm_person(a).split(), _norm_person(b).split()
    return same_person(a, b) or any(x == y or (len(x) > 2 and len(y) > 2 and x[:3] == y[:3])
                                    for x in ta for y in tb)


def match_in_squad(name, squad, dob=None):
    """Giocatore della rosa football-data che corrisponde a nome (e data di nascita, se c'è).
    La data di nascita da sola non basta: Pellegri è nato lo stesso giorno di Ilić e Fabbian
    lo stesso giorno di Atta, e i loro dati finivano insieme. None se non è sicuro."""
    norm = _norm_person(name)
    surname = norm.split()[-1] if norm else ""
    by_dob = [p for p in squad if dob and p.get("dateOfBirth") == dob and _name_hint(name, p.get("name"))]
    if len(by_dob) == 1:
        return by_dob[0]
    pool = by_dob or squad
    found = next((p for p in pool if _norm_person(p.get("name")) == norm), None)
    if not found and surname:
        same_surname = [p for p in pool if _norm_person(p.get("name")).split()[-1:] == [surname]]
        found = same_surname[0] if len(same_surname) == 1 else None
        # Stesso cognome ma nati in giorni diversi: è un'altra persona (i due Sulemana)
        if found and dob and found.get("dateOfBirth") and found["dateOfBirth"] != dob \
                and not same_person(name, found.get("name")):
            found = None
    return found


def _norm_team(name):
    tokens = _strip_accents(name).lower().replace("-", " ").replace(".", " ").split()
    kept = [t for t in tokens if t not in _NAME_NOISE]
    return " ".join(kept or tokens)


def _team_similarity(a, b):
    a, b = _norm_team(a), _norm_team(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _ts(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


class SofascoreDetails:
    """Una istanza per campionato e per giro di aggiornamento."""

    def __init__(self, league_code, roster_loader=None):
        """roster_loader(team_id) → dati squadra football-data con "squad";
        serve per i campionati di cui il nightly non scarica le rose."""
        self.code = league_code
        self._roster_loader = roster_loader
        self.tournament = SS_TOURNAMENTS.get(league_code)
        self._events = None
        self._down = False
        self._rosters = {}
        self.mapped = 0
        self.unmapped = 0

    # ── Elenco partite giocate della stagione su Sofascore ──
    def _season_events(self):
        if self._events is not None:
            return self._events
        if self._down:
            raise SofascoreUnavailable("elenco partite")
        if not self.tournament:
            self._events = []
            return self._events
        events = []
        try:
            seasons = _ss_get(f"/unique-tournament/{self.tournament}/seasons") or {}
            # Le ultime due stagioni: a cavallo d'anno football-data può ancora
            # restituire partite della stagione precedente
            for season in (seasons.get("seasons") or [])[:2]:
                page = 0
                while page < 30:
                    data = _ss_get(f"/unique-tournament/{self.tournament}/season/{season['id']}/events/last/{page}")
                    if not data:
                        break
                    events.extend(e for e in data.get("events", [])
                                        if (e.get("status") or {}).get("type") == "finished")
                    if not data.get("hasNextPage"):
                        break
                    page += 1
                    time.sleep(0.5)
        except SofascoreUnavailable:
            self._down = True  # non riprovare l'elenco per ogni partita di questo giro
            raise
        self._events = events
        logger.info(f"Sofascore {self.code}: {len(self._events)} partite giocate trovate")
        return self._events

    def find_event(self, fd_detail):
        """La partita Sofascore che corrisponde a una partita football-data."""
        try:
            kickoff = _ts(fd_detail["utcDate"])
        except Exception:
            return None
        home = (fd_detail.get("homeTeam") or {}).get("name", "")
        away = (fd_detail.get("awayTeam") or {}).get("name", "")
        ft = ((fd_detail.get("score") or {}).get("fullTime") or {})

        best, best_score = None, 0.0
        for e in self._season_events():
            if abs((e.get("startTimestamp") or 0) - kickoff) > 3 * 3600:
                continue
            sim = (_team_similarity(home, e["homeTeam"]["name"]) +
                   _team_similarity(away, e["awayTeam"]["name"])) / 2
            same_score = (ft.get("home") == (e.get("homeScore") or {}).get("current") and
                          ft.get("away") == (e.get("awayScore") or {}).get("current"))
            score = sim + (0.3 if same_score else 0)
            if score > best_score:
                best, best_score = e, score
        if best is None or best_score < 0.75:
            return None
        return best

    # ── Conversione ID giocatore Sofascore → football-data ──
    def _roster(self, fd_team_id):
        if fd_team_id in self._rosters:
            return self._rosters[fd_team_id]
        squad = []
        path = os.path.join(CACHE_DIR, f"team_{fd_team_id}.json")
        fresh = os.path.exists(path) and time.time() - os.path.getmtime(path) < ROSTER_MAX_AGE
        if not fresh and self._roster_loader and fd_team_id:
            # Rosa vecchia o mancante: il loader (_get_team_info) la riscarica.
            # Con rose vecchie i nuovi arrivati restavano senza id football-data.
            try:
                squad = (self._roster_loader(fd_team_id) or {}).get("squad", [])
            except Exception as e:
                logger.warning(f"Rosa {fd_team_id} non disponibile: {e}")
        if not squad:
            try:
                with open(path) as f:
                    squad = json.load(f).get("squad", [])
            except Exception:
                pass
        self._rosters[fd_team_id] = squad
        return squad

    def _fd_id(self, ss_player, fd_team_id):
        dob = None
        if ss_player.get("dateOfBirthTimestamp") is not None:
            dob = datetime.fromtimestamp(ss_player["dateOfBirthTimestamp"], timezone.utc).strftime("%Y-%m-%d")
        found = match_in_squad(ss_player.get("name"), self._roster(fd_team_id), dob)
        if found and found.get("id"):
            self.mapped += 1
            return found["id"]
        self.unmapped += 1
        return -int(ss_player["id"])

    # ── Voce di cache completa per una partita ──
    def build_entry(self, fd_detail):
        event = self.find_event(fd_detail)
        if not event:
            return None
        incidents = (_ss_get(f"/event/{event['id']}/incidents") or {}).get("incidents")
        lineups = _ss_get(f"/event/{event['id']}/lineups")
        if incidents is None:
            return None

        home_id = (fd_detail.get("homeTeam") or {}).get("id")
        away_id = (fd_detail.get("awayTeam") or {}).get("id")
        id_cache = {}

        def pid(player, is_home):
            if not player or not player.get("id"):
                return None
            key = player["id"]
            if key not in id_cache:
                id_cache[key] = self._fd_id(player, home_id if is_home else away_id)
            return id_cache[key]

        goals, cards, subs = [], [], []
        for inc in incidents:
            kind = inc.get("incidentType")
            is_home = bool(inc.get("isHome"))
            team_id = home_id if is_home else away_id
            minute = inc.get("time")
            if kind == "goal":
                cls = inc.get("incidentClass")
                scorer = inc.get("player") or {}
                assist = inc.get("assist1") or {}
                goals.append({
                    "team_id": team_id,
                    "scorer": scorer.get("name", "?"),
                    "scorer_id": pid(scorer, is_home),
                    "assist": assist.get("name"),
                    "assist_id": pid(assist, is_home),
                    "minute": minute,
                    "type": "PENALTY" if cls == "penalty" else "OWN" if cls == "ownGoal" else "REGULAR",
                })
            elif kind == "card":
                player = inc.get("player")
                card = CARD_CLASSES.get(inc.get("incidentClass"))
                if not player or not card or inc.get("rescinded"):
                    continue  # cartellini all'allenatore o annullati
                cards.append({
                    "team_id": team_id,
                    "player_id": pid(player, is_home),
                    "player": player.get("name", "?"),
                    "card": card,
                    "minute": minute,
                })
            elif kind == "substitution":
                subs.append({
                    "team_id": team_id,
                    "player_in_id": pid(inc.get("playerIn"), is_home),
                    "player_out_id": pid(inc.get("playerOut"), is_home),
                    "minute": minute,
                })

        lineup_ids, positions, players = [], {}, {}
        for side, is_home in (("home", True), ("away", False)):
            for row in ((lineups or {}).get(side) or {}).get("players", []):
                p = row.get("player") or {}
                fd_pid = pid(p, is_home)
                if fd_pid is None:
                    continue
                position = SS_POSITIONS.get(row.get("position") or p.get("position"))
                positions[fd_pid] = position
                players[fd_pid] = {"name": p.get("name"), "position": position,
                                   "team_id": home_id if is_home else away_id}
                if not row.get("substitute"):
                    lineup_ids.append(fd_pid)

        time.sleep(0.5)
        return {
            "goals": goals,
            "cards": cards,
            "penalties": penalties_from_incidents(incidents, home_id, away_id, pid, goals),
            "ss_version": 2,
            "substitutions": subs,
            "player_positions": positions,
            "players": players,
            "lineup_ids": lineup_ids,
            "player_ids": lineup_ids,
            "source": "sofascore",
            "sofascore_event_id": event["id"],
        }


def penalties_from_incidents(incidents, home_id, away_id, pid_fn, goals) -> list:
    """Rigori assegnati: quelli segnati (dai gol) più quelli sbagliati o parati
    (incidentType "inGamePenalty"), con scored True/False."""
    pens = [dict(g, scored=True) for g in goals if g.get("type") == "PENALTY"]
    for inc in incidents or []:
        if inc.get("incidentType") != "inGamePenalty" or inc.get("incidentClass") == "scored":
            continue
        is_home = bool(inc.get("isHome"))
        player = inc.get("player") or {}
        pens.append({
            "team_id": home_id if is_home else away_id,
            "scorer": player.get("name", "?"),
            "scorer_id": pid_fn(player, is_home) if player else None,
            "minute": inc.get("time"),
            "type": "PENALTY",
            "scored": False,
            "outcome": inc.get("reason") or inc.get("incidentClass"),
        })
    return pens


# ─────────────────────────────────────────────
# Partite in programma e formazioni ufficiali (usate dal worker)
# ─────────────────────────────────────────────
_season_ids = {}  # tournament → (season_id, timestamp)


def current_season_id(tournament):
    cached = _season_ids.get(tournament)
    if cached and time.time() - cached[1] < 6 * 3600:
        return cached[0]
    seasons = (_ss_get(f"/unique-tournament/{tournament}/seasons") or {}).get("seasons") or []
    if not seasons:
        return None
    _season_ids[tournament] = (seasons[0]["id"], time.time())
    return seasons[0]["id"]


def find_upcoming_event(league_code, home, away, kickoff_ts=None):
    """ID dell'evento Sofascore per una partita imminente (o appena giocata)."""
    tournament = SS_TOURNAMENTS.get(league_code)
    if not tournament:
        return None
    season = current_season_id(tournament)
    if not season:
        return None
    best, best_score = None, 0.0
    for page in ("next/0", "last/0"):
        data = _ss_get(f"/unique-tournament/{tournament}/season/{season}/events/{page}") or {}
        for e in data.get("events", []):
            if kickoff_ts and abs((e.get("startTimestamp") or 0) - kickoff_ts) > 3 * 3600:
                continue
            sim = (_team_similarity(home, e["homeTeam"]["name"]) +
                   _team_similarity(away, e["awayTeam"]["name"])) / 2
            if sim > best_score:
                best, best_score = e, sim
        if best_score >= 0.9:
            break
    return best["id"] if best is not None and best_score >= 0.75 else None


def confirmed_lineups(event_id):
    """Formazioni solo se UFFICIALI. Prima dell'annuncio Sofascore pubblica
    formazioni probabili (confirmed = false): quelle non vanno usate."""
    data = _ss_get(f"/event/{event_id}/lineups")
    if not data or data.get("confirmed") is not True:
        return None
    if not (data.get("home") or {}).get("players") or not (data.get("away") or {}).get("players"):
        return None
    return data
