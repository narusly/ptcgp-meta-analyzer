"""Événements du jeu à cartes restreintes (« Combats restreints ») : quel deck jouer, même avant le
premier tournoi joué avec ces règles ?

Le jeu annonce la réserve de cartes de l'événement : elle est écrite ici, dans ``EVENTS``. Limitless n'a
pas forcément de tournoi aux mêmes règles. On part alors des tournois les plus proches :

1. **Duels.** Les tournois spéciaux dont la réserve tient dans celle de l'événement (Fusion Double seule
   pour un événement C1 + C2) comptent en plein, sans oubli. Les tournois standard joués depuis la sortie
   de la plus ancienne extension de l'événement s'y ajoutent, avec l'oubli habituel : leurs duels
   annoncent un peu ceux d'un format restreint (README).
2. **Adversaires.** Tant qu'aucun tournoi n'a la réserve exacte, leur popularité est une estimation :
   pour moitié celle des tournois spéciaux proches, pour moitié celle des decks joués en standard depuis
   la dernière extension de l'événement dont tous les Pokémon principaux sont permis. Elle ne pèse que
   ``GUESS`` joueurs, ce qui élargit les marges.
3. **Deck conseillé.** Il doit avoir au moins 8 listes entièrement permises : un deck à l'aise en standard
   grâce à des cartes interdites ici n'est pas proposé.

Dès que des tournois ont la réserve exacte (``EXACT_PLAYERS`` joueurs), eux seuls donnent la popularité.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import model as modelmod
from . import stats
from .archetypes import slugify
from .cards import shop_card_ids
from .formats import STANDARD, Pool

GUESS = 50.0  # poids, en joueurs, d'une popularité estimée
EXACT_PLAYERS = 50  # joueurs qu'il faut dans des tournois aux mêmes règles pour se fier à leur popularité
# Aucun oubli des listes : la fenêtre ne remonte déjà qu'à la plus ancienne extension de l'événement
EVENT_PARAMS = replace(modelmod.STANDARD_PARAMS, meta_half_life=float("inf"))


@dataclass(frozen=True)
class Event:
    event_id: str
    label: str
    start: str  # UTC
    end: str
    sets: tuple[str, ...]
    promos: dict[str, tuple[int, ...]] = field(default_factory=dict)  # numéros permis de chaque série promo
    source: str = ""

    def active(self, now: datetime) -> bool:
        return datetime.fromisoformat(self.start) <= now < datetime.fromisoformat(self.end)


EVENTS = [
    Event(
        "combats-c1-c2",
        "Combats restreints C1 & Légende des Océans d'Argent (C2)",
        "2027-01-01T06:00:00+00:00",
        "2027-01-15T06:00:00+00:00",
        ("C1", "C2"),
        # Boosters promo série C, volumes 1 (événement de novembre) et 2
        {"PROMO-C": (*range(2, 10), *range(14, 24))},
        "https://www.pokekalos.fr/wiki/articles-combats-restreints-fusion-double-et-legende-des-oceans-d-argent-8759.html",
    ),
]


def extra_cards(event: Event, prints: pd.DataFrame) -> list[str]:
    """Cartes promo permises en plus des extensions, dans l'ordre de leur numéro."""
    keys = {(s, n) for s, numbers in event.promos.items() for n in numbers}
    rows = prints.sort_values(["set", "number"])
    return list(dict.fromkeys(c for c, key in zip(rows["card_id"], zip(rows["set"], rows["number"])) if key in keys))


def event_pool(event: Event, prints: pd.DataFrame, removed: set[str] | None = None) -> Pool:
    """Réserve de l'événement, dresseurs de boutique compris, moins les cartes qu'on n'a pas."""
    return Pool(sets=frozenset(event.sets), cards=frozenset(extra_cards(event, prints)), removed=frozenset(removed or ()),
                always=frozenset(shop_card_ids(prints)))


def close_formats(data: stats.Data, event: Event) -> tuple[list[str], list[str]]:
    """(formats à la réserve exacte, formats à la réserve plus petite), sans autre règle particulière."""
    exact, smaller = [], []
    for r in data.formats.itertuples():
        sets = set(r.sets.split("|")) if isinstance(r.sets, str) and r.sets else set()
        if sets and sets <= set(event.sets) and not r.no_ex and not getattr(r, "singleton", False):
            (exact if sets == set(event.sets) else smaller).append(r.format_id)
    return exact, smaller


def current_event(data: stats.Data, now: datetime | None = None) -> Event | None:
    """L'événement en cours, si les données permettent d'y répondre : extensions connues, et au moins un
    tournoi spécial proche."""
    now = now or datetime.now(timezone.utc)
    for event in EVENTS:
        if event.active(now) and set(event.sets) <= set(data.sets["set"]) and not data.formats.empty and any(close_formats(data, event)):
            return event
    return None


def permitted_decks(decks: pd.Index, cards: pd.DataFrame, pool: Pool) -> np.ndarray:
    """True pour les decks dont tous les Pokémon principaux (ceux de leur nom) sont permis."""
    ok = pool.available(cards)
    known: dict = {}
    for c in cards[cards["category"] == "pokemon"].itertuples():
        for s in str(c.sets).lower().split("|"):
            known[f"{slugify(c.name)}@{s.replace('promo-', 'p-')}"] = bool(ok[c.card_id])
    return np.array([all(known.get(p, False) for p in str(d).split("+")) for d in decks], dtype=bool)


@dataclass
class EventAnalysis(stats.Analysis):
    event: Event | None = None
    close: pd.DataFrame = field(default_factory=pd.DataFrame)  # tournois spéciaux utilisés
    exact: bool = False  # popularité lue dans des tournois aux mêmes règles


def analyze_event(data: stats.Data, event: Event, removed: set[str] | None = None, max_missing: int = 0, min_lists: float | None = None,
                  draws: int = 4000, seed: int = 0) -> EventAnalysis:
    """Comme ``stats.analyze``, pour un événement (voir l'en-tête du module)."""
    release = data.sets.set_index("set").loc[list(event.sets), "release_date"]
    exact, smaller = close_formats(data, event)
    part = lambda formats: [stats.select(data, f).tournaments for f in formats] or [data.tournaments.iloc[:0]]
    same, close = pd.concat(part(exact)), pd.concat(part(exact + smaller))
    window = pd.concat([stats.select(data, STANDARD, since=release.min()).tournaments, close])
    inside = lambda df: df[df["tournament_id"].isin(set(window["tournament_id"]))]
    window = replace(data, tournaments=window, entries=inside(data.entries), deck_cards=inside(data.deck_cards), matches=inside(data.matches))
    games = modelmod.prepare(window.tournaments, window.entries, window.matches, window.cards, data.skill)

    known = window.entries.dropna(subset=["deck"])
    count = lambda ids: np.bincount(games.decks.get_indexer(known.loc[known["tournament_id"].isin(set(ids)), "deck"]), minlength=len(games.decks)).astype(float)
    popularity = count(same["tournament_id"])
    is_exact = popularity.sum() >= EXACT_PLAYERS
    if not is_exact:
        t = window.tournaments
        recent = t[(stats.format_ids(t) == STANDARD) & (t["date"] >= release.max())]
        allowed = permitted_decks(games.decks, data.cards, event_pool(event, data.prints))
        sources = [x / x.sum() for x in (count(close["tournament_id"]), np.where(allowed, count(recent["tournament_id"]), 0.0)) if x.sum()]
        popularity = GUESS * np.mean(sources, axis=0)
    lasting = np.isin(games.day, modelmod.days(close["date"]))
    model = modelmod.fit(games, params=EVENT_PARAMS, popularity=popularity, lasting=lasting)

    pool = event_pool(event, data.prints, removed)
    legal = stats.legal_entries(window, pool, max_missing)
    ranking, matchups, meta = stats.rank_decks(model, window, legal, stats.MIN_LISTS if min_lists is None else min_lists, draws, seed)
    if matchups is not None:
        ranking, matchups = stats.calibrate(ranking, matchups, data.calibration)
    return EventAnalysis(window, model, meta, legal, pool, ranking, matchups, event.event_id, event=event, close=close, exact=is_exact)
