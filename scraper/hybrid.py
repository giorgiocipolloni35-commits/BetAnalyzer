"""
Modulo ibrido: merge delle quote multi-bookmaker di Odds API
dentro i match Sportmonks (che hanno classifica, forma, assenti).
"""
import logging
from logic.market_probs import find_match
from models.match import Match

logger = logging.getLogger(__name__)


def merge_odds_into_matches(sm_matches: list[Match], odds_matches: list[Match]):
    """
    Sostituisce le quote aggregate di Sportmonks con le quote
    dettagliate per bookmaker di Odds API.
    Mantiene i dati extra di Sportmonks (assenti, IDs, league_id, ecc.)
    """
    merged = 0
    for sm in sm_matches:
        om = find_match(sm.home_team, sm.away_team, sm.commence_time, odds_matches)
        if om and om.odds:
            sm.odds = om.odds
            merged += 1

    logger.info(f"Quote merged: {merged}/{len(sm_matches)} partite arricchite con Odds API")
