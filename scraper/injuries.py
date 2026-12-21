"""
Injury scraper using Transfermarkt.
Fetches currently injured players per league from the public injury page.
Caches results for 6 hours to avoid excessive requests.
"""

import json
import logging
import os
import re
import time

import requests

logger = logging.getLogger(__name__)

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "injuries")

TRANSFERMARKT_LEAGUES = {
    "italy_serie_a": "IT1",
    "england_premier_league": "GB1",
    "spain_la_liga": "ES1",
    "germany_bundesliga": "L1",
    "france_ligue_1": "FR1",
    "netherlands_eredivisie": "NL1",
    "england_championship": "GB2",
    "portugal_primeira_liga": "PO1",
    "brazil_serie_a": "BRA1",
    "champions_league": None,   # No injury page for CL
    "world_cup": None,
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.9",
}

CACHE_TTL = 6 * 3600  # 6 hours
# Se Transfermarkt non risponde si usa la copia salvata, ma solo se è recente:
# una lista vecchia segna infortunati giocatori già guariti e non vede i nuovi.
MAX_STALE = 2 * 86400
RETRY_AFTER = 3600   # dopo un rifiuto di Transfermarkt si riprova fra un'ora
_LAST_FAIL: dict[str, float] = {}

# Nomi di Transfermarkt o Sofascore troppo diversi da quelli di football-data: nome esatto di football-data
TM_ALIASES = {
    "inter milan": "FC Internazionale Milano",
    "sporting cp": "Sporting Clube de Portugal",
    "athletic bilbao": "Athletic Club",
    "olympique lyon": "Olympique Lyonnais",
    "az alkmaar": "AZ",
    "excelsior rotterdam": "SBV Excelsior",
    # nomi brevi di Sofascore
    "inter": "FC Internazionale Milano",
    "espanyol": "RCD Espanyol de Barcelona",
    "real racing club": "Real Racing Club de Santander",
    "borussia m'gladbach": "Borussia Mönchengladbach",
}
# Parole comuni a più squadre: da sole non bastano per abbinare due nomi
_COMMON_WORDS = {
    "united", "city", "town", "real", "sporting", "athletic", "atletico", "clube",
    "esporte", "futebol", "foot", "ball", "regatas", "sociedade", "esportiva",
    "associacao", "wanderers", "albion", "hotspur", "rovers", "county", "olympique",
    "stade", "borussia", "racing", "deportivo", "sport", "sporting",
}


def injuries_age(league_key: str):
    """Età in secondi della lista infortuni salvata, None se non c'è."""
    path = os.path.join(CACHE_DIR, f"{league_key}.json")
    return time.time() - os.path.getmtime(path) if os.path.exists(path) else None


def get_injured_players(league_key: str) -> list[dict]:
    """Return list of injured players for a league.

    Each entry: {"player": str, "team": str, "injury": str, "return_date": str}
    Uses disk cache (6h TTL) to avoid hammering Transfermarkt.
    """
    tm_code = TRANSFERMARKT_LEAGUES.get(league_key)
    if not tm_code:
        return []

    os.makedirs(CACHE_DIR, exist_ok=True)

    # Check cache
    cache_path = os.path.join(CACHE_DIR, f"{league_key}.json")
    if os.path.exists(cache_path):
        age = time.time() - os.path.getmtime(cache_path)
        if age < CACHE_TTL:
            try:
                with open(cache_path, "r") as f:
                    data = json.load(f)
                logger.debug("Injuries cache hit for %s (%d players)", league_key, len(data))
                return data
            except Exception:
                pass

    # Se Transfermarkt ha appena rifiutato, non riprovare a ogni apertura di pagina
    if time.time() - _LAST_FAIL.get(league_key, 0) < RETRY_AFTER:
        return _load_stale_cache(cache_path, quiet=True)

    # Fetch from Transfermarkt
    url = f"https://www.transfermarkt.com/wettbewerb/verletztespieler/wettbewerb/{tm_code}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            logger.warning("Transfermarkt %s returned HTTP %d", league_key, r.status_code)
            _LAST_FAIL[league_key] = time.time()
            return _load_stale_cache(cache_path)
    except Exception as e:
        logger.warning("Transfermarkt fetch error for %s: %s", league_key, e)
        _LAST_FAIL[league_key] = time.time()
        return _load_stale_cache(cache_path)

    results = _parse_injury_page(r.text)
    if not results:
        # Pagina anti-bot o cambiata: non sovrascrivere la lista buona con una vuota
        logger.warning("Transfermarkt %s: nessun infortunato letto dalla pagina", league_key)
        _LAST_FAIL[league_key] = time.time()
        return _load_stale_cache(cache_path)
    logger.info("Scraped %d injured players for %s", len(results), league_key)

    # Save cache
    try:
        with open(cache_path, "w") as f:
            json.dump(results, f, ensure_ascii=False)
    except Exception as e:
        logger.warning("Failed to cache injuries: %s", e)

    return results


def _team_words(name: str) -> set[str]:
    from scraper.sofascore_details import _norm_team
    return {w for w in _norm_team(name).split() if len(w) >= 3 and w not in _COMMON_WORDS}


def _team_score(tm_name: str, fd_name: str) -> float:
    """0 se non c'è nessuna parola distintiva in comune, altrimenti parole comuni + somiglianza."""
    import difflib
    from scraper.sofascore_details import _norm_team
    common = _team_words(tm_name) & _team_words(fd_name)
    if not common:
        return 0.0
    return len(common) + difflib.SequenceMatcher(None, _norm_team(tm_name), _norm_team(fd_name)).ratio()


def map_tm_teams(tm_teams, fd_teams) -> dict[str, str]:
    """{nome Transfermarkt: nome football-data}, solo per le coppie che si scelgono
    a vicenda come migliori (così "Inter Milan" non finisce sul Milan)."""
    tm_teams, fd_teams = list(tm_teams), list(fd_teams)

    def best(name, pool, score):
        scored = sorted(((score(name, x), x) for x in pool), reverse=True)
        return scored[0][1] if scored and scored[0][0] > 0 else None

    out = {}
    by_low = {f.lower(): f for f in fd_teams}
    for tm in tm_teams:
        alias = TM_ALIASES.get(tm.lower(), tm).lower()
        if alias in by_low:
            out[tm] = by_low[alias]
            continue
        fd = best(tm, fd_teams, _team_score)
        if fd and best(fd, tm_teams, lambda f, t: _team_score(t, f)) == tm:
            out[tm] = fd
    return out


def get_injured_by_team(league_key: str) -> dict[str, list[dict]]:
    """Return injured players grouped by team name (lowercase).

    {team_name_lower: [{"player": str, "injury": str}, ...]}
    Il nome è quello di football-data quando si riesce ad abbinarlo, così le
    pagine trovano la squadra anche se Transfermarkt la chiama in un altro modo.
    """
    players = get_injured_players(league_key)
    names = {}
    try:
        from scraper.penalties import LEAGUE_CODES
        from scraper.standings import load_standings
        fd_teams = [t["name"] for t in load_standings(LEAGUE_CODES[league_key]).values() if t.get("name")]
        names = map_tm_teams({p["team"] for p in players}, fd_teams)
    except Exception as e:
        logger.debug("Nomi squadre Transfermarkt non abbinati per %s: %s", league_key, e)
    by_team: dict[str, list[dict]] = {}
    for p in players:
        team_low = names.get(p["team"], p["team"]).lower()
        by_team.setdefault(team_low, []).append({
            "player": p["player"],
            "injury": p["injury"],
        })
    return by_team


def _load_stale_cache(cache_path: str, quiet: bool = False) -> list[dict]:
    """Copia salvata se Transfermarkt non risponde, ma solo se ha meno di MAX_STALE."""
    if os.path.exists(cache_path):
        age = time.time() - os.path.getmtime(cache_path)
        if age > MAX_STALE:
            if quiet:
                return []
            logger.warning("Infortuni: copia di Transfermarkt vecchia di %d giorni, non usata (%s)",
                           age // 86400, os.path.basename(cache_path))
            return []
        try:
            with open(cache_path, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return []


def _parse_injury_page(html: str) -> list[dict]:
    """Parse Transfermarkt injury page HTML into structured data."""
    results = []

    # Find the <tbody> of the injury table
    tbody_match = re.search(r"<tbody>(.*?)</tbody>", html, re.DOTALL)
    if not tbody_match:
        return results

    tbody = tbody_match.group(1)

    # Split on top-level TR tags (odd/even class)
    entries = re.split(r'<tr\s+class="(?:odd|even)">', tbody)

    for entry in entries[1:]:  # skip empty first split
        # Player name
        player_m = re.search(r'class="hauptlink">\s*<a\s+title="([^"]+)"', entry)
        if not player_m:
            continue
        player = player_m.group(1)

        # Team (tiny_wappen title attribute)
        team_m = re.search(r'title="([^"]+)"[^>]*class="tiny_wappen"', entry)
        if not team_m:
            team_m = re.search(r'class="tiny_wappen"[^>]*alt="([^"]+)"', entry)
        team = team_m.group(1) if team_m else "?"

        # Injury reason — td with class="links"
        injury_m = re.search(r'class="links">([^<]+)<', entry)
        injury = injury_m.group(1).strip() if injury_m else "Unknown"

        # Return date — td class="zentriert" after the injury td
        return_date = ""
        after_injury = entry[entry.find('class="links"'):] if 'class="links"' in entry else ""
        return_m = re.search(r'class="zentriert"[^>]*>([^<]*)<', after_injury)
        if return_m:
            return_date = return_m.group(1).strip()

        results.append({
            "player": player,
            "team": team,
            "injury": injury,
            "return_date": return_date,
        })

    return results
