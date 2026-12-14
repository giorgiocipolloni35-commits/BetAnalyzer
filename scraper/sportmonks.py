"""
SportmonksClient — Drop-in replacement using Football-Data.org + Sofascore.

Mantiene stessa classe, stessi metodi, stesse firme.
Internamente usa:
  - Football-Data.org (via PenaltyAnalyzer) per fixture, standings, form, H2H, coach
  - Sofascore (via DB + proxy) per lineups e player stats
  - Dict statico + Nominatim per coordinate stadi (meteo)

Zero cambi nei caller (worker.py, app.py, analyzer.py).
"""

import logging
import json
import os
import threading
import time
import requests
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, date
from difflib import SequenceMatcher
from models.match import Match, BookmakerOdds

logger = logging.getLogger(__name__)

# ── Football-Data.org league codes ──
FD_LEAGUE_CODES = {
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
    "denmark_superliga": "DSU",
    "scotland_premiership": "SPL",
    "world_cup": "WC",
}

# ── Sofascore tournament IDs ──
SOFASCORE_TOURNAMENTS = {
    "italy_serie_a": 23,
    "england_premier_league": 17,
    "spain_la_liga": 8,
    "germany_bundesliga": 35,
    "france_ligue_1": 34,
    "netherlands_eredivisie": 37,
    "champions_league": 7,
    "england_championship": 18,
    "portugal_primeira_liga": 238,
    "brazil_serie_a": 325,
    "denmark_superliga": 75,
    "scotland_premiership": 36,
}

# Nomi usati nel resto dell'app. Sofascore usa quelli commerciali ("LaLiga",
# "Liga Portugal Betclic"), che il worker non riconosce e scambia per Serie A.
LEAGUE_NAMES = {
    "italy_serie_a": "Serie A",
    "england_premier_league": "Premier League",
    "spain_la_liga": "La Liga",
    "germany_bundesliga": "Bundesliga",
    "france_ligue_1": "Ligue 1",
    "netherlands_eredivisie": "Eredivisie",
    "champions_league": "Champions League",
    "england_championship": "Championship",
    "portugal_primeira_liga": "Primeira Liga",
    "brazil_serie_a": "Brasileirao",
    "denmark_superliga": "Superliga",
    "scotland_premiership": "Premiership",
}

# Reverse lookup: Sofascore tournament_id → league_key
SS_TOURNAMENT_TO_KEY = {v: k for k, v in SOFASCORE_TOURNAMENTS.items()}

# ── Sofascore HTTP config ──
SS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.sofascore.com/",
    "Origin": "https://www.sofascore.com",
}
SS_BASE = "https://www.sofascore.com/api/v1"

# ── Coordinate stadi (lat, lon) — gli stadi non si spostano ──
VENUE_COORDS = {
    # Serie A
    "Inter Milan": {"lat": 45.4781, "lon": 9.1240, "name": "Stadio Giuseppe Meazza", "city": "Milano"},
    "FC Internazionale Milano": {"lat": 45.4781, "lon": 9.1240, "name": "Stadio Giuseppe Meazza", "city": "Milano"},
    "AC Milan": {"lat": 45.4781, "lon": 9.1240, "name": "Stadio Giuseppe Meazza", "city": "Milano"},
    "Juventus FC": {"lat": 45.1096, "lon": 7.6413, "name": "Allianz Stadium", "city": "Torino"},
    "SSC Napoli": {"lat": 40.8280, "lon": 14.1931, "name": "Stadio Diego Armando Maradona", "city": "Napoli"},
    "AS Roma": {"lat": 41.9340, "lon": 12.4547, "name": "Stadio Olimpico", "city": "Roma"},
    "SS Lazio": {"lat": 41.9340, "lon": 12.4547, "name": "Stadio Olimpico", "city": "Roma"},
    "Atalanta BC": {"lat": 45.7092, "lon": 9.6808, "name": "Gewiss Stadium", "city": "Bergamo"},
    "ACF Fiorentina": {"lat": 43.7808, "lon": 11.2822, "name": "Stadio Artemio Franchi", "city": "Firenze"},
    "Bologna FC 1909": {"lat": 44.4923, "lon": 11.3097, "name": "Stadio Renato Dall'Ara", "city": "Bologna"},
    "Torino FC": {"lat": 45.0419, "lon": 7.6497, "name": "Stadio Olimpico Grande Torino", "city": "Torino"},
    "Udinese Calcio": {"lat": 46.0818, "lon": 13.2000, "name": "Bluenergy Stadium", "city": "Udine"},
    "Genoa CFC": {"lat": 44.4163, "lon": 8.9525, "name": "Stadio Luigi Ferraris", "city": "Genova"},
    "UC Sampdoria": {"lat": 44.4163, "lon": 8.9525, "name": "Stadio Luigi Ferraris", "city": "Genova"},
    "Cagliari Calcio": {"lat": 39.1997, "lon": 9.1370, "name": "Unipol Domus", "city": "Cagliari"},
    "US Lecce": {"lat": 40.3600, "lon": 18.1939, "name": "Stadio Via del Mare", "city": "Lecce"},
    "Empoli FC": {"lat": 43.7263, "lon": 10.9556, "name": "Stadio Carlo Castellani", "city": "Empoli"},
    "Hellas Verona FC": {"lat": 45.4353, "lon": 10.9686, "name": "Stadio Marcantonio Bentegodi", "city": "Verona"},
    "US Sassuolo Calcio": {"lat": 44.7150, "lon": 10.6517, "name": "Mapei Stadium", "city": "Reggio Emilia"},
    "Parma Calcio 1913": {"lat": 44.7952, "lon": 10.3381, "name": "Stadio Ennio Tardini", "city": "Parma"},
    "Venezia FC": {"lat": 45.4466, "lon": 12.3474, "name": "Stadio Pier Luigi Penzo", "city": "Venezia"},
    "AC Monza": {"lat": 45.5850, "lon": 9.2942, "name": "U-Power Stadium", "city": "Monza"},
    "US Salernitana 1919": {"lat": 40.6828, "lon": 14.7953, "name": "Stadio Arechi", "city": "Salerno"},
    "Frosinone Calcio": {"lat": 41.6367, "lon": 13.3331, "name": "Stadio Benito Stirpe", "city": "Frosinone"},
    "Como 1907": {"lat": 45.7709, "lon": 9.0831, "name": "Stadio Giuseppe Sinigaglia", "city": "Como"},
    # Premier League
    "Arsenal FC": {"lat": 51.5549, "lon": -0.1084, "name": "Emirates Stadium", "city": "London"},
    "Manchester City FC": {"lat": 53.4831, "lon": -2.2004, "name": "Etihad Stadium", "city": "Manchester"},
    "Liverpool FC": {"lat": 53.4308, "lon": -2.9608, "name": "Anfield", "city": "Liverpool"},
    "Chelsea FC": {"lat": 51.4817, "lon": -0.1910, "name": "Stamford Bridge", "city": "London"},
    "Manchester United FC": {"lat": 53.4631, "lon": -2.2913, "name": "Old Trafford", "city": "Manchester"},
    "Tottenham Hotspur FC": {"lat": 51.6043, "lon": -0.0664, "name": "Tottenham Hotspur Stadium", "city": "London"},
    "Newcastle United FC": {"lat": 54.9756, "lon": -1.6217, "name": "St James' Park", "city": "Newcastle"},
    "Aston Villa FC": {"lat": 52.5092, "lon": -1.8847, "name": "Villa Park", "city": "Birmingham"},
    "Brighton & Hove Albion FC": {"lat": 50.8616, "lon": -0.0837, "name": "Amex Stadium", "city": "Brighton"},
    "West Ham United FC": {"lat": 51.5387, "lon": -0.0166, "name": "London Stadium", "city": "London"},
    "Crystal Palace FC": {"lat": 51.3983, "lon": -0.0855, "name": "Selhurst Park", "city": "London"},
    "Brentford FC": {"lat": 51.4908, "lon": -0.2887, "name": "Gtech Community Stadium", "city": "London"},
    "Wolverhampton Wanderers FC": {"lat": 52.5903, "lon": -2.1306, "name": "Molineux Stadium", "city": "Wolverhampton"},
    "Everton FC": {"lat": 53.4389, "lon": -2.9664, "name": "Goodison Park", "city": "Liverpool"},
    "Fulham FC": {"lat": 51.4749, "lon": -0.2217, "name": "Craven Cottage", "city": "London"},
    "Nottingham Forest FC": {"lat": 52.9400, "lon": -1.1327, "name": "City Ground", "city": "Nottingham"},
    "AFC Bournemouth": {"lat": 50.7352, "lon": -1.8388, "name": "Vitality Stadium", "city": "Bournemouth"},
    "Ipswich Town FC": {"lat": 52.0545, "lon": 1.1449, "name": "Portman Road", "city": "Ipswich"},
    "Leicester City FC": {"lat": 52.6204, "lon": -1.1422, "name": "King Power Stadium", "city": "Leicester"},
    "Southampton FC": {"lat": 50.9058, "lon": -1.3910, "name": "St Mary's Stadium", "city": "Southampton"},
    # La Liga
    "Real Madrid CF": {"lat": 40.4530, "lon": -3.6884, "name": "Santiago Bernabéu", "city": "Madrid"},
    "FC Barcelona": {"lat": 41.3809, "lon": 2.1228, "name": "Estadi Olímpic Lluís Companys", "city": "Barcelona"},
    "Club Atlético de Madrid": {"lat": 40.4362, "lon": -3.5994, "name": "Cívitas Metropolitano", "city": "Madrid"},
    "Athletic Club": {"lat": 43.2642, "lon": -2.9494, "name": "San Mamés", "city": "Bilbao"},
    "Real Sociedad de Fútbol": {"lat": 43.3013, "lon": -1.9736, "name": "Reale Arena", "city": "San Sebastián"},
    "Real Betis Balompié": {"lat": 37.3564, "lon": -5.9818, "name": "Benito Villamarín", "city": "Sevilla"},
    "Villarreal CF": {"lat": 39.9441, "lon": -0.1036, "name": "Estadio de la Cerámica", "city": "Villarreal"},
    "Sevilla FC": {"lat": 37.3840, "lon": -5.9706, "name": "Ramón Sánchez-Pizjuán", "city": "Sevilla"},
    "Valencia CF": {"lat": 39.4747, "lon": -0.3583, "name": "Mestalla", "city": "Valencia"},
    "RC Celta de Vigo": {"lat": 42.2119, "lon": -8.7393, "name": "Abanca-Balaídos", "city": "Vigo"},
    "RCD Mallorca": {"lat": 39.5903, "lon": 2.6309, "name": "Estadi de Son Moix", "city": "Palma"},
    "Girona FC": {"lat": 41.9610, "lon": 2.8287, "name": "Estadi Montilivi", "city": "Girona"},
    "Getafe CF": {"lat": 40.3256, "lon": -3.7143, "name": "Coliseum", "city": "Getafe"},
    "CA Osasuna": {"lat": 42.7967, "lon": -1.6369, "name": "El Sadar", "city": "Pamplona"},
    "Rayo Vallecano de Madrid": {"lat": 40.3922, "lon": -3.6589, "name": "Estadio de Vallecas", "city": "Madrid"},
    "UD Las Palmas": {"lat": 28.1003, "lon": -15.4569, "name": "Estadio Gran Canaria", "city": "Las Palmas"},
    "Deportivo Alavés": {"lat": 42.8372, "lon": -2.6878, "name": "Mendizorroza", "city": "Vitoria-Gasteiz"},
    "RCD Espanyol de Barcelona": {"lat": 41.3478, "lon": 2.0753, "name": "RCDE Stadium", "city": "Barcelona"},
    "CD Leganés": {"lat": 40.3564, "lon": -3.7606, "name": "Estadio Municipal de Butarque", "city": "Leganés"},
    "Real Valladolid CF": {"lat": 41.6444, "lon": -4.7614, "name": "Estadio José Zorrilla", "city": "Valladolid"},
    # Bundesliga
    "FC Bayern München": {"lat": 48.2188, "lon": 11.6247, "name": "Allianz Arena", "city": "München"},
    "Borussia Dortmund": {"lat": 51.4926, "lon": 7.4519, "name": "Signal Iduna Park", "city": "Dortmund"},
    "RB Leipzig": {"lat": 51.3459, "lon": 12.3485, "name": "Red Bull Arena", "city": "Leipzig"},
    "Bayer 04 Leverkusen": {"lat": 51.0383, "lon": 7.0022, "name": "BayArena", "city": "Leverkusen"},
    "VfB Stuttgart": {"lat": 48.7924, "lon": 9.2320, "name": "MHPArena", "city": "Stuttgart"},
    "Eintracht Frankfurt": {"lat": 50.0685, "lon": 8.6452, "name": "Deutsche Bank Park", "city": "Frankfurt"},
    "SC Freiburg": {"lat": 48.0224, "lon": 7.8302, "name": "Europa-Park Stadion", "city": "Freiburg"},
    "VfL Wolfsburg": {"lat": 52.4319, "lon": 10.8039, "name": "Volkswagen Arena", "city": "Wolfsburg"},
    "1. FC Union Berlin": {"lat": 52.4572, "lon": 13.5681, "name": "Stadion An der Alten Försterei", "city": "Berlin"},
    "TSG 1899 Hoffenheim": {"lat": 49.2383, "lon": 8.8881, "name": "PreZero Arena", "city": "Sinsheim"},
    "SV Werder Bremen": {"lat": 53.0664, "lon": 8.8375, "name": "Weserstadion", "city": "Bremen"},
    "1. FSV Mainz 05": {"lat": 49.9842, "lon": 8.2245, "name": "Mewa Arena", "city": "Mainz"},
    "FC Augsburg": {"lat": 48.3236, "lon": 10.8856, "name": "WWK Arena", "city": "Augsburg"},
    "Borussia Mönchengladbach": {"lat": 51.1747, "lon": 6.3853, "name": "Borussia-Park", "city": "Mönchengladbach"},
    "1. FC Heidenheim 1846": {"lat": 48.6747, "lon": 10.1500, "name": "Voith-Arena", "city": "Heidenheim"},
    "FC St. Pauli 1910": {"lat": 53.5544, "lon": 9.9675, "name": "Millerntor-Stadion", "city": "Hamburg"},
    "Holstein Kiel": {"lat": 54.3489, "lon": 10.1228, "name": "Holstein-Stadion", "city": "Kiel"},
    # Ligue 1
    "Paris Saint-Germain FC": {"lat": 48.8414, "lon": 2.2530, "name": "Parc des Princes", "city": "Paris"},
    "AS Monaco FC": {"lat": 43.7275, "lon": 7.4153, "name": "Stade Louis II", "city": "Monaco"},
    "Olympique de Marseille": {"lat": 43.2697, "lon": 5.3958, "name": "Stade Vélodrome", "city": "Marseille"},
    "Olympique Lyonnais": {"lat": 45.7653, "lon": 4.9822, "name": "Groupama Stadium", "city": "Lyon"},
    "LOSC Lille": {"lat": 50.6119, "lon": 3.1306, "name": "Stade Pierre-Mauroy", "city": "Lille"},
    "OGC Nice": {"lat": 43.7050, "lon": 7.1925, "name": "Allianz Riviera", "city": "Nice"},
    "RC Lens": {"lat": 50.4328, "lon": 2.8153, "name": "Stade Bollaert-Delelis", "city": "Lens"},
    "Stade Rennais FC 1901": {"lat": 48.1075, "lon": -1.7128, "name": "Roazhon Park", "city": "Rennes"},
    "RC Strasbourg Alsace": {"lat": 48.5600, "lon": 7.7550, "name": "Stade de la Meinau", "city": "Strasbourg"},
    "Stade Brestois 29": {"lat": 48.4028, "lon": -4.4614, "name": "Stade Francis-Le Blé", "city": "Brest"},
    "Montpellier HSC": {"lat": 43.6222, "lon": 3.8117, "name": "Stade de la Mosson", "city": "Montpellier"},
    "FC Nantes": {"lat": 47.2561, "lon": -1.5250, "name": "Stade de la Beaujoire", "city": "Nantes"},
    "Toulouse FC": {"lat": 43.5833, "lon": 1.4339, "name": "Stadium de Toulouse", "city": "Toulouse"},
    "Angers SCO": {"lat": 47.4608, "lon": -0.5306, "name": "Stade Raymond Kopa", "city": "Angers"},
    "AJ Auxerre": {"lat": 47.7950, "lon": 3.5908, "name": "Stade de l'Abbé-Deschamps", "city": "Auxerre"},
    "AS Saint-Étienne": {"lat": 45.4608, "lon": 4.3903, "name": "Stade Geoffroy-Guichard", "city": "Saint-Étienne"},
    "Le Havre AC": {"lat": 49.4989, "lon": 0.1622, "name": "Stade Océane", "city": "Le Havre"},
    "Stade de Reims": {"lat": 49.2469, "lon": 3.9631, "name": "Stade Auguste-Delaune", "city": "Reims"},
    # Eredivisie
    "PSV": {"lat": 51.4419, "lon": 5.4678, "name": "Philips Stadion", "city": "Eindhoven"},
    "Feyenoord Rotterdam": {"lat": 51.8939, "lon": 4.5231, "name": "De Kuip", "city": "Rotterdam"},
    "AFC Ajax": {"lat": 52.3142, "lon": 4.9419, "name": "Johan Cruijff Arena", "city": "Amsterdam"},
    "AZ": {"lat": 52.6136, "lon": 4.7408, "name": "AFAS Stadion", "city": "Alkmaar"},
    "FC Twente '65": {"lat": 52.2367, "lon": 6.8375, "name": "De Grolsch Veste", "city": "Enschede"},
    "FC Utrecht": {"lat": 52.0778, "lon": 5.1475, "name": "Stadion Galgenwaard", "city": "Utrecht"},
}

FIXTURES_VERSION = 2  # 2: id squadra di football-data

# ── FD base URL ──
FD_BASE_URL = "https://api.football-data.org/v4"
FD_CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "penalties")


# Squadre con nomi troppo diversi nelle due fonti (Sofascore → football-data)
TEAM_ALIASES = {
    "Inter": "FC Internazionale Milano",
    "Sporting CP": "Sporting Clube de Portugal",
    "Athletico": "CA Paranaense",
}


def fd_team_id(name, teams):
    """Id football-data (stringa) della squadra con quel nome, "" se non è sicuro.
    teams: {id: {"name"}} della classifica del campionato."""
    from scraper.sofascore_details import _norm_team
    words = _norm_team(TEAM_ALIASES.get(name, name))
    scored = []
    for tid, t in teams.items():
        other = _norm_team(t["name"])
        score = SequenceMatcher(None, words, other).ratio()
        shared = set(words.split()) & set(other.split())
        if words == other:
            score = 2.0
        elif shared:
            score += 0.5 * len(shared) / min(len(words.split()), len(other.split()))
        scored.append((score, tid))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < 0.7 or (len(scored) > 1 and scored[0][0] - scored[1][0] < 0.05):
        return ""
    return str(scored[0][1])


class SportmonksClient:
    """Drop-in replacement: same interface, free backends."""

    def __init__(self, api_key: str = None, cache_minutes: int = 30):
        # api_key è ignorato — usiamo Football-Data.org key da env
        self.fd_key = os.getenv("FOOTBALL_DATA_API_KEY", "")
        self.cache_minutes = cache_minutes
        self.cache_dir = Path(__file__).parent.parent / "cache"
        self.cache_dir.mkdir(exist_ok=True)
        # Legacy compat: callers reference self.base_url and self.api_key (weather.py)
        self.base_url = "https://api.sportmonks.com/v3/football"
        self.api_key = api_key or ""

        # ── Proxy residenziale DataImpulse per Sofascore ──
        _proxy_login = os.environ.get("DATAIMPULSE_LOGIN", "")
        _proxy_pass = os.environ.get("DATAIMPULSE_PASSWORD", "")
        _proxy_host = os.environ.get("DATAIMPULSE_HOST", "gw.dataimpulse.com")
        _proxy_port = os.environ.get("DATAIMPULSE_PORT", "823")
        self._ss_proxies = None
        if _proxy_login and _proxy_pass:
            _proxy_url = f"http://{_proxy_login}:{_proxy_pass}@{_proxy_host}:{_proxy_port}"
            self._ss_proxies = {"http": _proxy_url, "https": _proxy_url}
            logger.info("Sofascore proxy attivo: %s:%s", _proxy_host, _proxy_port)

        # SM league_map — kept for caller compatibility
        self.league_map = {
            "italy_serie_a": "384",
            "england_premier_league": "8",
            "spain_la_liga": "564",
            "germany_bundesliga": "82",
            "france_ligue_1": "301",
            "denmark_superliga": "271",
            "scotland_premiership": "501",
            "netherlands_eredivisie": "72",
            "champions_league": "2",
            "england_championship": "9",
            "portugal_primeira_liga": "462",
        }

    # ─────────────────────────────────────────────
    # Internal: Football-Data.org HTTP wrapper
    # ─────────────────────────────────────────────
    def _fd_get(self, endpoint, params=None):
        """HTTP GET to Football-Data.org with rate-limit handling."""
        if not self.fd_key:
            logger.warning("FOOTBALL_DATA_API_KEY non configurata")
            return None
        url = f"{FD_BASE_URL}{endpoint}"
        headers = {"X-Auth-Token": self.fd_key}
        for attempt in range(3):
            try:
                resp = requests.get(url, headers=headers, params=params, timeout=30)
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code == 429:
                    wait = int(resp.headers.get("Retry-After", 60))
                    logger.warning(f"FD rate limited, waiting {wait}s (attempt {attempt+1}/3)")
                    time.sleep(wait + 1)
                    continue
                logger.error(f"FD API Error {resp.status_code} for {endpoint}")
                return None
            except Exception as e:
                logger.error(f"FD request error: {e}")
                time.sleep(5)
        return None

    def _load_fd_cache(self, league_code):
        """Load PenaltyAnalyzer match cache."""
        path = os.path.join(FD_CACHE_DIR, f"{league_code}_matches.json")
        if os.path.exists(path):
            with open(path, 'r') as f:
                return json.load(f)
        return {}

    def _league_key_to_fd(self, league_key):
        """Convert league_key to FD league code."""
        return FD_LEAGUE_CODES.get(league_key)

    # ─────────────────────────────────────────────
    # Sofascore HTTP helper
    # ─────────────────────────────────────────────
    def _ss_get(self, endpoint, retries=2):
        """GET Sofascore API with retries. Uses residential proxy if configured."""
        url = f"{SS_BASE}{endpoint}"
        for attempt in range(retries):
            try:
                try:
                    from curl_cffi import requests as _cffi
                    # Con requests semplice Sofascore risponde 403 anche via proxy
                    r = _cffi.get(url, proxies=self._ss_proxies, timeout=15, impersonate="chrome")
                except ImportError:
                    r = requests.get(url, headers=SS_HEADERS, proxies=self._ss_proxies, timeout=15)
                if r.status_code == 200:
                    return r.json()
                if r.status_code == 429:
                    time.sleep(10 * (attempt + 1))
                    continue
                if r.status_code == 404:
                    return None
                logger.warning(f"SS HTTP {r.status_code} for {endpoint}")
            except Exception as e:
                logger.warning(f"SS request error: {e}")
                time.sleep(3)
        return None

    @staticmethod
    def _frac_to_decimal(frac_str):
        """Convert fractional odds '9/10' to decimal 1.90."""
        try:
            if '/' in str(frac_str):
                n, d = str(frac_str).split('/')
                return round(1 + int(n) / int(d), 2)
            return round(float(frac_str), 2)
        except (ValueError, ZeroDivisionError):
            return None

    def _fetch_sofascore_odds(self, event_id: int) -> BookmakerOdds | None:
        """Fetch odds from Sofascore for a single event."""
        data = self._ss_get(f"/event/{event_id}/odds/1/all")
        if not data:
            return None

        markets = data.get("markets", [])
        if not markets:
            return None

        home, draw, away = None, None, None
        over25, under25 = None, None
        over15, under15 = None, None
        over35, under35 = None, None
        gg, ng = None, None

        # "Match goals" appare N volte, ordinato per linea: 0.5, 1.5, 2.5, 3.5...
        # Linee standard: indice 0=0.5, 1=1.5, 2=2.5, 3=3.5, 4=4.5, 5=5.5, 6=6.5
        goals_market_idx = 0

        for m in markets:
            mname = (m.get("marketName") or "").lower()
            choices = m.get("choices", [])

            if mname == "full time":
                for c in choices:
                    val = self._frac_to_decimal(c.get("fractionalValue", ""))
                    if c.get("name") == "1":
                        home = val
                    elif c.get("name") == "X":
                        draw = val
                    elif c.get("name") == "2":
                        away = val

            elif mname == "both teams to score":
                for c in choices:
                    val = self._frac_to_decimal(c.get("fractionalValue", ""))
                    if c.get("name") == "Yes":
                        gg = val
                    elif c.get("name") == "No":
                        ng = val

            elif mname == "match goals":
                over_val, under_val = None, None
                for c in choices:
                    val = self._frac_to_decimal(c.get("fractionalValue", ""))
                    if c.get("name") == "Over":
                        over_val = val
                    elif c.get("name") == "Under":
                        under_val = val

                # Assegna in base all'indice (ordine crescente delle linee)
                if goals_market_idx == 1:  # 1.5
                    over15, under15 = over_val, under_val
                elif goals_market_idx == 2:  # 2.5
                    over25, under25 = over_val, under_val
                elif goals_market_idx == 3:  # 3.5
                    over35, under35 = over_val, under_val

                goals_market_idx += 1

        if not home and not draw:
            return None

        return BookmakerOdds(
            bookmaker="Sofascore",
            home=home, draw=draw, away=away,
            over25=over25, under25=under25,
            over15=over15, under15=under15,
            over35=over35, under35=under35,
            gg=gg, ng=ng,
        )

    # ─────────────────────────────────────────────
    # get_all_matches — Sofascore scheduled events + odds
    # ─────────────────────────────────────────────
    def get_all_matches(self, league_keys: list[str] = None, with_odds: bool = True) -> list[Match]:
        """Partite dei prossimi 7 giorni (Sofascore + quote) dei soli campionati richiesti.

        Ogni campionato ha la sua cache: con un unico file per tutti, dopo aver
        aggiunto un campionato si rileggeva per mezz'ora l'elenco di quelli vecchi.
        Con with_odds=False non scarica le quote (più veloce) e non scrive la cache.
        """
        if not league_keys:
            logger.warning("Nessuna lega selezionata")
            return []

        matches = []
        refreshed = False
        for lk in dict.fromkeys(league_keys):
            tid = SOFASCORE_TOURNAMENTS.get(lk)
            if not tid:
                continue
            cached, age = self._load_league_fixtures(lk)
            if cached is not None and age < self.cache_minutes * 60:
                matches.extend(cached)
                continue

            found = self._fetch_league_fixtures(tid)
            if found is None:
                # Sofascore non ha risposto: meglio l'elenco di qualche ora fa che niente
                if cached is not None and age < 24 * 3600:
                    logger.warning(f"Sofascore non risponde per {lk}: uso l'elenco salvato")
                    matches.extend(cached)
                continue
            if with_odds:
                self._add_sofascore_odds(found)
                self._write_json(self.cache_dir / f"fixtures_{lk}.json",
                                 {"ts": time.time(), "v": FIXTURES_VERSION, "matches": [m.to_dict() for m in found]})
                refreshed = True
            matches.extend(found)

        if refreshed:
            self._write_fixtures_union()
        return matches

    @staticmethod
    def _write_json(path: Path, data):
        """Scrittura atomica: web e worker condividono la cartella cache."""
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)

    def _load_league_fixtures(self, league_key):
        """(partite salvate, età in secondi) di un campionato, o (None, None)."""
        try:
            with open(self.cache_dir / f"fixtures_{league_key}.json") as f:
                data = json.load(f)
            if data.get("v") != FIXTURES_VERSION:
                return None, None
            return [Match.from_dict(m) for m in data["matches"]], time.time() - data["ts"]
        except FileNotFoundError:
            return None, None
        except Exception as e:
            logger.warning(f"Cache partite di {league_key} illeggibile: {e}")
            return None, None

    def _write_fixtures_union(self):
        """Elenco unico di tutti i campionati, letto da dashboard e martingala."""
        since = (datetime.utcnow() - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        union = []
        for lk in SOFASCORE_TOURNAMENTS:
            cached, age = self._load_league_fixtures(lk)
            if cached and age < 24 * 3600:
                union.extend(m.to_dict() for m in cached if m.commence_time >= since)
        self._write_json(self.cache_dir / "sportmonks_matches.json", union)

    def _fetch_league_fixtures(self, tid) -> list[Match] | None:
        """Prossime partite (7 giorni) di un torneo; None se Sofascore non risponde."""
        # L'endpoint "scheduled-events/{giorno}" di Sofascore non esiste più: risponde 404
        from scraper.sofascore_details import current_season_id
        try:
            season_id = current_season_id(tid)
        except Exception as e:
            logger.warning(f"Sofascore: stagione non disponibile per torneo {tid}: {e}")
            return None
        if not season_id:
            return None

        matches = []
        seen_ids = set()
        horizon = time.time() + 7 * 86400
        for page in range(3):
            data = self._ss_get(f"/unique-tournament/{tid}/season/{season_id}/events/next/{page}")
            if not data:
                if page == 0:
                    return None
                break
            events = data.get("events", [])
            for e in events:
                eid = e.get("id")
                if eid in seen_ids:
                    continue
                seen_ids.add(eid)

                status = e.get("status", {}).get("type", "")
                if status not in ("notstarted", "inprogress"):
                    continue
                ts = e.get("startTimestamp", 0)
                if ts > horizon:
                    continue

                home_team = e.get("homeTeam", {})
                away_team = e.get("awayTeam", {})
                tournament = e.get("tournament", {})
                season = e.get("season", {})
                try:
                    commence = datetime.utcfromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ")
                except (OSError, ValueError):
                    commence = ""

                matches.append(Match(
                    id=f"ss_{eid}",
                    league=LEAGUE_NAMES.get(SS_TOURNAMENT_TO_KEY.get(tid)) or tournament.get("name", ""),
                    league_id=str(tid),
                    season_id=str(season.get("id", "")),
                    home_team=home_team.get("name", "?"),
                    away_team=away_team.get("name", "?"),
                    commence_time=commence,
                    home_id=str(home_team.get("id", "")),
                    away_id=str(away_team.get("id", "")),
                    matchday=e.get("roundInfo", {}).get("round"),
                ))
            # Le pagine sono in ordine di data: se l'ultima è già oltre 7 giorni basta così
            if not data.get("hasNextPage") or not events or (events[-1].get("startTimestamp") or 0) > horizon:
                break
            time.sleep(0.5)

        self._set_fd_team_ids(matches, SS_TOURNAMENT_TO_KEY.get(tid))
        logger.info(f"Trovati {len(matches)} fixture da Sofascore per torneo {tid}")
        return matches

    @staticmethod
    def _set_fd_team_ids(matches, league_key):
        """home_id/away_id nel resto dell'app (forma, scontri diretti, allenatore, meteo)
        sono id football-data. Gli id Sofascore indicano altre squadre: il 44 è il
        Liverpool per uno e l'Heidenheim per l'altro. Senza corrispondenza: vuoto."""
        from scraper.standings import load_standings
        teams = load_standings(FD_LEAGUE_CODES.get(league_key)) if matches and league_key else {}
        for m in matches:
            m.home_id = fd_team_id(m.home_team, teams)
            m.away_id = fd_team_id(m.away_team, teams)

    def _add_sofascore_odds(self, matches: list[Match]):
        def fetch(match):
            try:
                odds = self._fetch_sofascore_odds(int(match.id.replace("ss_", "")))
                if odds:
                    match.odds = [odds]
            except Exception as e:
                logger.warning(f"Odds error event {match.id}: {e}")
            time.sleep(0.5)  # 3 alla volta con una pausa: Sofascore blocca chi chiede troppo in fretta

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(fetch, matches))
        logger.info(f"Quote recuperate per {sum(bool(m.odds) for m in matches)}/{len(matches)} partite")

    # ─────────────────────────────────────────────
    # get_standings — FD standings
    # ─────────────────────────────────────────────
    def get_standings(self, league_id: str, season_id: str = None) -> list[dict]:
        """Recupera classifica da Football-Data.org."""
        try:
            # league_id è il torneo Sofascore (8 = Liga), oppure già un codice football-data
            fd_code = str(league_id)
            if fd_code.isdigit():
                fd_code = FD_LEAGUE_CODES.get(SS_TOURNAMENT_TO_KEY.get(int(fd_code)))
            if not fd_code:
                return []

            from scraper.penalties import PenaltyAnalyzer
            resp = PenaltyAnalyzer(self.fd_key)._get(f"/competitions/{fd_code}/standings")
            if not resp:
                return []

            standings = []
            for table in resp.get("standings", []):
                if table.get("type") == "TOTAL":
                    for entry in table.get("table", []):
                        team = entry.get("team", {})
                        standings.append({
                            "team_id": str(team.get("id")),
                            "team_name": team.get("name"),
                            "position": entry.get("position"),
                            "points": entry.get("points", 0),
                            "played": entry.get("playedGames", 0),
                            "goals_diff": entry.get("goalDifference", 0),
                        })

            logger.info(f"Recuperate {len(standings)} posizioni in classifica FD ({fd_code})")
            return standings
        except Exception as e:
            logger.error(f"Errore recupero classifica FD: {e}")
            return []

    # ─────────────────────────────────────────────
    # get_last_results — elenco partite football-data
    # ─────────────────────────────────────────────
    def get_last_results(self, team_id: str, limit: int = 3) -> list:
        """Ultimi N risultati in campionato, dal più recente.

        Dall'elenco partite con le date: la cache dei dettagli ha due stagioni e, in
        ordine di giornata, la 38ª dell'anno scorso veniva prima di quelle di adesso."""
        try:
            team_id_int = int(str(team_id).replace("sm_", "").replace("fd_", ""))
        except (ValueError, TypeError):
            return []
        from scraper.penalties import PenaltyAnalyzer
        from scraper.standings import saved_league_of
        code = saved_league_of(team_id_int)
        if not code:
            return []
        data = PenaltyAnalyzer(self.fd_key)._get(f"/competitions/{code}/matches",
                                                 params={"status": "FINISHED"}) or {}
        played = [m for m in data.get("matches", [])
                  if team_id_int in (m["homeTeam"].get("id"), m["awayTeam"].get("id"))
                  and (m.get("score") or {}).get("fullTime", {}).get("home") is not None]
        played.sort(key=lambda m: m.get("utcDate") or "", reverse=True)

        results = []
        for m in played[:limit]:
            ft = m["score"]["fullTime"]
            is_home = m["homeTeam"]["id"] == team_id_int
            mine, theirs = (ft["home"], ft["away"]) if is_home else (ft["away"], ft["home"])
            results.append({
                "text": f"{m['homeTeam']['name']} {ft['home']}-{ft['away']} {m['awayTeam']['name']}",
                "outcome": "W" if mine > theirs else "L" if mine < theirs else "D",
                "date": m.get("utcDate"),
            })
        return results

    def _resolve_team_name(self, team_id) -> str:
        """Nome di una squadra dal suo id football-data."""
        team_file = os.path.join(FD_CACHE_DIR, f"team_{team_id}.json")
        if os.path.exists(team_file):
            try:
                with open(team_file) as f:
                    data = json.load(f)
                    return data.get("shortName") or data.get("name") or str(team_id)
            except Exception:
                pass
        from scraper.standings import saved_team_name
        return saved_team_name(team_id) or str(team_id)

    # ─────────────────────────────────────────────
    # get_head_to_head — FD match cache (zero API)
    # ─────────────────────────────────────────────
    def get_head_to_head(self, team1_id: str, team2_id: str, limit: int = 10) -> list[dict]:
        """Recupera H2H dalla cache FD. Zero API call."""
        if not team1_id or not team2_id:
            return []
        try:
            t1 = int(str(team1_id).replace("sm_", "").replace("fd_", ""))
            t2 = int(str(team2_id).replace("sm_", "").replace("fd_", ""))
        except (ValueError, TypeError):
            return []

        h2h = []
        for fname in os.listdir(FD_CACHE_DIR):
            if fname.endswith("_matches.json") and not fname.startswith("player_") and not fname.startswith("team_"):
                cache = self._load_fd_cache(fname.replace("_matches.json", ""))
                for mid, detail in cache.items():
                    h_id = detail.get("home_id")
                    a_id = detail.get("away_id")
                    if (h_id == t1 and a_id == t2) or (h_id == t2 and a_id == t1):
                        score = detail.get("score", {})
                        ft = score.get("fullTime", {})
                        if ft.get("home") is not None:
                            h_name = self._resolve_team_name(h_id)
                            a_name = self._resolve_team_name(a_id)
                            h2h.append({
                                "date": "",
                                "home": h_name,
                                "away": a_name,
                                "home_goals": ft["home"],
                                "away_goals": ft["away"],
                                "score": f"{ft['home']}-{ft['away']}",
                                "matchday": detail.get("matchday", 0),
                            })

        h2h.sort(key=lambda x: x.get("matchday", 0), reverse=True)
        results = h2h[:limit]

        logger.info(f"H2H {team1_id} vs {team2_id}: {len(results)} scontri diretti (da cache FD)")
        return results

    # ─────────────────────────────────────────────
    # get_coach_info — FD /teams/{id}
    # ─────────────────────────────────────────────
    def get_coach_info(self, team_id: str) -> dict | None:
        """Recupera info coach da Football-Data.org."""
        if not team_id:
            return None
        try:
            clean_id = str(team_id).replace("sm_", "").replace("fd_", "")

            # Prova cache locale prima
            team_file = os.path.join(FD_CACHE_DIR, f"team_{clean_id}.json")
            data = None
            if os.path.exists(team_file):
                if time.time() - os.path.getmtime(team_file) < 86400 * 7:
                    try:
                        with open(team_file) as f:
                            data = json.load(f)
                    except:
                        pass

            if not data:
                data = self._fd_get(f"/teams/{clean_id}")
                if data:
                    try:
                        with open(team_file, 'w') as f:
                            json.dump(data, f)
                    except:
                        pass

            if not data:
                return None

            coach = data.get("coach", {})
            if not coach:
                return None

            coach_name = coach.get("name", "Sconosciuto")
            contract = coach.get("contract", {})
            start_str = contract.get("start", "")

            days_in_charge = 0
            if start_str:
                try:
                    # FD usa formati vari: "2025-06-01", "2025-06", "2025"
                    if len(start_str) == 10:
                        start_date = datetime.strptime(start_str, "%Y-%m-%d").date()
                    elif len(start_str) == 7:
                        start_date = datetime.strptime(start_str + "-01", "%Y-%m-%d").date()
                    elif len(start_str) == 4:
                        start_date = datetime.strptime(start_str + "-01-01", "%Y-%m-%d").date()
                    else:
                        start_date = datetime.strptime(start_str[:10], "%Y-%m-%d").date()
                    days_in_charge = (date.today() - start_date).days
                except Exception:
                    pass

            return {
                "coach_name": coach_name,
                "coach_id": coach.get("id"),
                "start_date": start_str,
                "days_in_charge": days_in_charge,
                "temporary": False,
                "previous_coaches": 0,  # Non disponibile da FD, impatto minimo
            }
        except Exception as e:
            logger.error(f"Errore recupero coach FD team {team_id}: {e}")
            return None

    # ─────────────────────────────────────────────
    # get_squad — FD /teams/{id} squad
    # ─────────────────────────────────────────────
    def get_squad(self, team_id: str) -> list[dict]:
        """Recupera rosa da Football-Data.org."""
        if not team_id:
            return []
        try:
            clean_id = str(team_id).replace("sm_", "").replace("fd_", "")
            data = self._fd_get(f"/teams/{clean_id}")
            if not data:
                return []

            players = []
            for p in data.get("squad", []):
                # Map FD position to simple role
                pos = (p.get("position") or "").upper()
                if pos == "GOALKEEPER":
                    role = "Goalkeeper"
                elif pos == "DEFENCE":
                    role = "Defence"
                elif pos == "MIDFIELD":
                    role = "Midfield"
                elif pos in ("OFFENCE", "FORWARD"):
                    role = "Offence"
                else:
                    role = "Unknown"

                players.append({
                    "id": p.get("id"),
                    "name": p.get("name"),
                    "position": role,
                    "team_id": team_id,
                    "position_id": {"Goalkeeper": 24, "Defence": 25, "Midfield": 26, "Offence": 27}.get(role, 0),
                })
            return players
        except Exception as e:
            logger.error(f"Errore recupero squad FD team {team_id}: {e}")
            return []

    # ─────────────────────────────────────────────
    # get_official_lineups — Sofascore via proxy
    # ─────────────────────────────────────────────
    def get_official_lineups(self, fixture_id: str) -> dict:
        """Recupera formazioni ufficiali da Sofascore (disponibili ~45min prima)."""
        if not fixture_id:
            return {}
        try:
            # fixture_id è "fd_12345" o "sm_12345" o plain number
            clean_id = str(fixture_id).replace("fd_", "").replace("sm_", "")

            # Per Sofascore servono gli event IDs, non i FD match IDs
            # Proviamo a trovare il match su Sofascore cercando per squadre
            # Per ora, restituiamo vuoto — le lineups sono gestite dal worker
            # che ha il suo fallback Sofascore
            logger.info(f"Lineups richieste per fixture {fixture_id} — delegata a Sofascore worker")
            return {}
        except Exception as e:
            logger.error(f"Errore recupero lineups fixture {fixture_id}: {e}")
            return {}

    # ─────────────────────────────────────────────
    # get_team_formation_stats — Non disponibile
    # ─────────────────────────────────────────────
    def get_team_formation_stats(self, sm_team_id: int, season_start: str = "2025-08-01",
                                  season_end: str = "2026-06-30") -> list[dict]:
        """Formation stats — non più disponibile senza Sportmonks. Ritorna vuoto."""
        logger.info(f"Formation stats non disponibili (migrazione da Sportmonks)")
        return []

    # ─────────────────────────────────────────────
    # get_venue_coords — Dict statico + Nominatim
    # ─────────────────────────────────────────────
    def get_venue_coords(self, team_id: str) -> dict | None:
        """Coordinate stadio da dict statico + fallback Nominatim."""
        if not team_id:
            return None
        try:
            clean_id = str(team_id).replace("sm_", "").replace("fd_", "")
            # Nome intero: con quello corto ("Man City") la ricerca finiva su uno stadio di New York
            from scraper.standings import saved_team_name
            team_name = saved_team_name(int(clean_id)) or self._resolve_team_name(int(clean_id))

            # Cerca nel dict statico
            venue = VENUE_COORDS.get(team_name)
            if venue:
                return {
                    "lat": venue["lat"],
                    "lon": venue["lon"],
                    "name": venue.get("name", ""),
                    "city": venue.get("city", ""),
                    "surface": "grass",
                    "capacity": 0,
                }

            # Fuzzy match nel dict
            team_lower = team_name.lower()
            for name, coords in VENUE_COORDS.items():
                if team_lower in name.lower() or name.lower() in team_lower:
                    return {
                        "lat": coords["lat"],
                        "lon": coords["lon"],
                        "name": coords.get("name", ""),
                        "city": coords.get("city", ""),
                        "surface": "grass",
                        "capacity": 0,
                    }

            # Fallback: Nominatim geocoding (OpenStreetMap, gratuito)
            return self._nominatim_geocode(team_name)

        except Exception as e:
            logger.warning(f"Errore venue coords team {team_id}: {e}")
            return None

    def _nominatim_geocode(self, team_name: str) -> dict | None:
        """Geocoding fallback con Nominatim (OpenStreetMap)."""
        try:
            # Cerca "stadio <team_name>"
            query = f"stadium {team_name}"
            resp = requests.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": query, "format": "json", "limit": 1},
                headers={"User-Agent": "BetAnalyzer/1.0"},
                timeout=10,
            )
            if resp.status_code == 200:
                results = resp.json()
                if results:
                    return {
                        "lat": float(results[0]["lat"]),
                        "lon": float(results[0]["lon"]),
                        "name": results[0].get("display_name", "").split(",")[0],
                        "city": "",
                        "surface": "grass",
                        "capacity": 0,
                    }
        except Exception as e:
            logger.warning(f"Nominatim geocode fallito per {team_name}: {e}")
        return None

    # ─────────────────────────────────────────────
    # Legacy methods — kept for compatibility
    # ─────────────────────────────────────────────
    def search_team(self, name: str) -> list[dict]:
        """Search team — usa FD. Ritorna lista compatibile."""
        return []

    def search_player(self, name: str, dob: str = None) -> list[dict]:
        """Search player — non necessario, i giocatori vengono da Sofascore DB."""
        return []

    def get_player_stats(self, player_id: int, season_id: int, team_id: int = None,
                         team_name: str = None) -> dict:
        """Player stats — non necessario, tutto da Sofascore DB."""
        return {}

    def get_quota_usage(self) -> dict:
        return {"remaining": "Free tier (FD)", "used": "N/A"}

    def _make_request(self, endpoint, params=None):
        """Legacy compat — redirect a FD."""
        return self._fd_get(f"/{endpoint}", params)
