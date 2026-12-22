"""Classement des decks : de la popularité et des duels (model.py) au deck conseillé et à sa liste.

1. ``model.fit`` estime chaque duel à partir des tournois, les plus récents comptant davantage.
2. Taux de victoire attendu d'un deck : moyenne de ses duels, pondérée par la popularité actuelle des
   decks adverses (miroir compté à 50 %).
3. ``calibrate`` corrige ces taux de ce que le backtest a mesuré (backtest.py), et en tire les
   intervalles, P(meilleur) et le groupe de tête.
4. Liste conseillée d'un deck : la plus jouée à l'identique ces derniers jours (``recommended_list``),
   avec les énergies choisies par ses joueurs.

Deux modes :

- **Classé** (format standard) : le filtre (extensions, promos) ne s'applique qu'à son propre deck, qui
  doit avoir assez de listes jouables ; ses adversaires gardent la vraie méta.
- **Règles pour tout le monde** : on se place dans un format détecté (voir formats.py), dont les
  tournois donnent la méta. Retirer des cartes de la réserve du format ne touche que son deck.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import pandas as pd

from . import model as modelmod
from .archetypes import add_decks
from .cards import shop_card_ids
from .formats import STANDARD, Pool, as_pool, format_pool
from .model import OTHERS, OTHERS_NAME, Model

MAIN_SET = re.compile(r"^[A-Z]\d+[a-z]?$")
RARITY_ORDER = ["C", "U", "R", "RR", "AR", "SR", "SAR", "IM", "S", "SSR", "UR", "AN"]
MIN_RECORDS_OK = 0.95  # tournois dont les bilans recalculés collent avec Limitless
MIN_LISTS = 8.0  # un deck conseillé a au moins 8 listes jouables récentes (une liste de 14 jours compte pour moitié)
MIN_PLAYERS = 5
NEW_SET_DAYS = 14  # pendant deux semaines, l'app signale qu'une extension vient de sortir
ENERGY_FR = {
    "grass": "Plante", "fire": "Feu", "water": "Eau", "lightning": "Électrique", "psychic": "Psy",
    "fighting": "Combat", "darkness": "Obscurité", "metal": "Métal",
}


# --------------------------------------------------------------------------- données


@dataclass
class Data:
    sets: pd.DataFrame
    prints: pd.DataFrame
    cards: pd.DataFrame
    tournaments: pd.DataFrame
    entries: pd.DataFrame
    deck_cards: pd.DataFrame
    matches: pd.DataFrame
    formats: pd.DataFrame = field(default_factory=pd.DataFrame)
    format_cards: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["format_id", "card_id", "lists", "share"]))
    skill: bool = True  # tenir compte du niveau des joueurs (colonne skill_diff des matchs)
    calibration: Calibration | None = None  # correction des taux affichés, mesurée par le backtest


@dataclass
class Calibration:
    """Ce que le backtest a mesuré (voir backtest.py) : sur les semaines suivantes, l'avance réelle d'un
    deck sur 50 % ne vaut que ``slope`` fois l'avance prévue, et les taux réels s'écartent encore des
    prévisions corrigées de ``noise`` (écart-type, en proportion) au-delà de l'incertitude du modèle."""

    slope: float = 1.0
    noise: float = 0.0
    info: dict = field(default_factory=dict)  # le reste du fichier calibration.json

    @classmethod
    def read(cls, path: Path) -> "Calibration | None":
        if not path.exists():
            return None
        info = json.loads(path.read_text(encoding="utf-8"))
        return cls(float(info["slope"]), float(info["noise"]), info)


def load(processed: Path) -> Data:
    cards = pd.read_csv(processed / "cards.csv")
    entries = pd.read_csv(processed / "entries.csv.gz")
    pokemon = cards[cards["category"] == "pokemon"]
    french = dict(zip(pokemon["name"], pokemon["name_fr"])) if "name_fr" in cards else None
    optional = {name: processed / f"{name}.csv" for name in ("formats", "format_cards")}
    return Data(
        sets=pd.read_csv(processed / "sets.csv"),
        prints=pd.read_csv(processed / "prints.csv"),
        cards=cards,
        tournaments=pd.read_csv(processed / "tournaments.csv"),
        entries=add_decks(entries, pokemon["name"], french),
        deck_cards=pd.read_csv(processed / "deck_cards.csv.gz"),
        matches=pd.read_csv(processed / "matches.csv.gz"),
        **{name: pd.read_csv(path) for name, path in optional.items() if path.exists()},
        calibration=Calibration.read(processed / "calibration.json"),
    )


def latest_expansion(sets: pd.DataFrame) -> pd.Series:
    """Dernière extension principale sortie (les promos et packs spéciaux sont ignorés)."""
    main = sets[sets["set"].str.match(MAIN_SET)]
    return main.sort_values("release_date").iloc[-1]


def format_ids(tournaments: pd.DataFrame) -> pd.Series:
    """Format de chaque tournoi ; sans colonne ``format_id`` (anciennes tables), tout est standard."""
    if "format_id" in tournaments:
        return tournaments["format_id"]
    return pd.Series(STANDARD, index=tournaments.index)


def select(data: Data, format_id: str = STANDARD, since: str | None = None, until: str | None = None) -> Data:
    """Tournois d'un format (par défaut le standard) au résultat fiable, dans [since, until).

    Les tournois dont les bilans recalculés ne collent pas sont écartés : ce sont des tournois par
    équipes que l'API classe en format standard. Les Dual Deck n'ont pas de format (voir formats.detect).
    """
    t = data.tournaments
    kept = t[(format_ids(t) == format_id) & (t["records_ok"] >= MIN_RECORDS_OK)]
    if since:
        kept = kept[kept["date"] >= since]
    if until:
        kept = kept[kept["date"] < until]
    ids = set(kept["tournament_id"])
    inside = lambda df: df[df["tournament_id"].isin(ids)]
    return replace(data, tournaments=kept, entries=inside(data.entries), deck_cards=inside(data.deck_cards), matches=inside(data.matches))


def params_for(format_id: str) -> modelmod.Params:
    return modelmod.STANDARD_PARAMS if format_id == STANDARD else modelmod.SPECIAL_PARAMS


@dataclass
class NewSet:
    """Extension sortie depuis moins de ``NEW_SET_DAYS`` jours (à la date du dernier tournoi)."""

    code: str
    name: str
    release: str
    days: int
    tournaments: int
    players: int
    share: float  # part des decklists standard récentes qui jouent au moins une de ses cartes


def new_set(data: Data) -> NewSet | None:
    latest = latest_expansion(data.sets)
    window = select(data)
    if window.tournaments.empty or not isinstance(latest["release_date"], str):
        return None
    last = window.tournaments["date"].max()[:10]
    age = (pd.Timestamp(last) - pd.Timestamp(latest["release_date"])).days
    if not 0 <= age < NEW_SET_DAYS:
        return None
    recent = select(data, since=latest["release_date"])
    lists = int(recent.entries["has_decklist"].astype(bool).sum())
    fresh = set(data.cards.loc[data.cards["sets"].fillna("") == latest["set"], "card_id"])  # cartes inédites
    using = recent.deck_cards[recent.deck_cards["card_id"].isin(fresh)].groupby(["tournament_id", "player"]).ngroups
    name = latest["name_fr"] if isinstance(latest.get("name_fr"), str) and latest["name_fr"] else latest["name"]
    return NewSet(latest["set"], name, latest["release_date"], age, len(recent.tournaments), len(recent.entries), using / max(lists, 1))


# --------------------------------------------------------------------------- réserve de son deck


def promo_sets(sets: pd.DataFrame) -> set[str]:
    return {s for s in sets["set"] if s.startswith("PROMO")}


def user_pool(data: Data, sets: set[str] | None = None, event_promos: bool = False) -> Pool | None:
    """Réserve de son deck en classé : extensions cochées (défaut : toutes), dresseurs de boutique
    toujours, promos d'événement seulement si ``event_promos``. None : aucune restriction."""
    if sets is None and event_promos:
        return None
    main = set(data.sets["set"]) - promo_sets(data.sets) if sets is None else set(sets)
    allowed = main | (promo_sets(data.sets) if event_promos else set())
    return Pool(sets=frozenset(allowed), always=frozenset(shop_card_ids(data.prints)))


def rules_pool(data: Data, format_id: str, sets: set[str] | None = None, removed: set[str] | None = None) -> Pool:
    """Réserve de son deck dans un format : celle du format, moins les extensions et cartes retirées."""
    row = data.formats.set_index("format_id").loc[format_id].copy()
    row["format_id"] = format_id
    pool = format_pool(row, data.format_cards, shop_card_ids(data.prints))
    if sets is not None:
        base = pool.sets if pool.sets is not None else frozenset(data.sets["set"])
        pool = replace(pool, sets=frozenset(base & set(sets)))
    return replace(pool, removed=frozenset(removed or ()))


def available_cards(cards: pd.DataFrame, allowed) -> pd.Series:
    """True pour les cartes jouables avec ``allowed`` (réserve, ensemble d'extensions ou None)."""
    pool = as_pool(allowed)
    if pool is None:
        return pd.Series(True, index=cards["card_id"])
    return pool.available(cards)


def missing_copies(data: Data, allowed) -> pd.Series:
    """Nombre d'exemplaires de la decklist introuvables dans la réserve (0 si tout est jouable)."""
    ok = available_cards(data.cards, allowed)
    dc = data.deck_cards
    missing = dc["count"].where(~dc["card_id"].map(ok).fillna(False).astype(bool), 0)
    per_entry = missing.groupby([dc["tournament_id"], dc["player"]]).sum()
    keys = pd.MultiIndex.from_frame(data.entries[["tournament_id", "player"]])
    return pd.Series(per_entry.reindex(keys).fillna(0).to_numpy(), index=data.entries.index)


def legal_entries(data: Data, allowed, max_missing: int = 0) -> pd.Series:
    """True pour les joueurs dont la decklist est jouable avec la réserve ``allowed``.

    ``max_missing`` tolère quelques exemplaires hors réserve (à trouver ou à remplacer) : les decks de
    méta mélangent beaucoup d'extensions, et un filtre strict sur une ou deux extensions ne laisse
    souvent aucun deck. ``allowed=None`` : toutes les cartes.
    """
    has_list = data.entries["has_decklist"].astype(bool)
    if as_pool(allowed) is None:
        return has_list
    return has_list & (missing_copies(data, allowed) <= max_missing)


# --------------------------------------------------------------------------- méta


def versions(deck: str) -> str:
    """Extensions des Pokémon d'un deck, d'après sa clé : « vivillon@b2+butterfree@a3 » → « A3, B2 »."""
    parts = [p.rsplit("@", 1)[1].upper() for p in deck.split("+") if "@" in p]
    return ", ".join(dict.fromkeys(parts)) if parts else deck


def meta_table(entries: pd.DataFrame, model: Model) -> pd.DataFrame:
    """Decks suivis par le modèle, dans son ordre : noms, joueurs inscrits, popularité actuelle."""
    known = entries.dropna(subset=["deck"])
    if "deck_name_fr" not in known:
        known = known.assign(deck_name_fr=known["deck_name"])
    counts = known.groupby("deck").agg(name=("deck_name", "first"), name_fr=("deck_name_fr", "first"), players=("player", "size"))
    meta = counts.reindex(model.decks)
    for col in ("name", "name_fr"):  # deux versions d'un même deck : on précise les extensions
        twins = meta[col].duplicated(keep=False) & meta[col].notna()
        meta.loc[twins, col] = [f"{n} ({versions(d)})" for n, d in zip(meta.loc[twins, col], meta.index[twins])]
    meta.loc[OTHERS, ["name", "name_fr", "players"]] = [OTHERS_NAME, OTHERS_NAME, len(known) - meta["players"].sum()]
    return meta.assign(players=meta["players"].astype(int), share=model.share)


# --------------------------------------------------------------------------- classement


@dataclass
class Matchups:
    """Pour chaque deck candidat (lignes) contre chaque deck de la méta (colonnes)."""

    mean: pd.DataFrame  # probabilité de gagner une manche
    low: pd.DataFrame  # intervalle à 90 %
    high: pd.DataFrame
    games: pd.DataFrame  # manches observées
    draws: pd.DataFrame  # tirages du taux attendu contre la méta (tirages × candidats)


def recent_weight(entries: pd.DataFrame, tournaments: pd.DataFrame, now: float, half_life: float) -> np.ndarray:
    """Poids 0,5^(âge / demi-vie) de chaque joueur inscrit, selon la date de son tournoi."""
    when = dict(zip(tournaments["tournament_id"], modelmod.days(tournaments["date"]))) if len(tournaments) else {}
    day = entries["tournament_id"].map(when).to_numpy(float)
    return np.where(day < now, 0.5 ** ((now - day) / half_life), 0.0)


def rank_decks(model: Model, data: Data, legal: pd.Series, min_lists: float = MIN_LISTS, draws: int = 4000, seed: int = 0) -> tuple[pd.DataFrame, Matchups | None, pd.DataFrame]:
    """Taux de victoire attendu de chaque deck qui a assez de listes jouables récentes, du meilleur au
    moins bon. Renvoie (classement, duels, méta)."""
    meta = meta_table(data.entries, model)
    entries = data.entries[legal.to_numpy()]
    weight = pd.Series(recent_weight(entries, data.tournaments, model.now, model.params.meta_half_life), index=entries.index)
    recent = weight.groupby(entries["deck"]).sum().reindex(model.decks, fill_value=0.0)
    lists = entries.groupby("deck").size().reindex(model.decks, fill_value=0)
    rows = np.flatnonzero((recent.to_numpy() >= min_lists) & (np.arange(len(model.decks)) > 0))
    if not len(rows):
        return pd.DataFrame(), None, meta
    p = model.p
    rate = (p @ model.share)[rows]
    order = np.argsort(-rate, kind="stable")
    rows, rate = rows[order], rate[order]
    candidates = [model.decks[i] for i in rows]
    sample = np.random.default_rng(seed).multivariate_normal(rate, model.covariance(rows), size=draws, method="eigh")
    sd = model.duel_sd()[rows]
    low, high = modelmod.sigmoid(model.logit[rows] - 1.645 * sd), modelmod.sigmoid(model.logit[rows] + 1.645 * sd)
    low[np.arange(len(rows)), rows] = high[np.arange(len(rows)), rows] = 0.5
    ranking = pd.DataFrame(
        {
            "deck": candidates,
            "name": meta["name"].to_numpy()[rows],
            "name_fr": meta["name_fr"].to_numpy()[rows],
            "share": model.share[rows],
            "lists": lists.to_numpy()[rows],
            "games": model.games[rows].sum(axis=1),
            "win_rate": rate,
            "low": np.quantile(sample, 0.05, axis=0),
            "high": np.quantile(sample, 0.95, axis=0),
            "p_best": np.bincount(sample.argmax(axis=1), minlength=len(rows)) / draws,
        }
    )
    frame = lambda x: pd.DataFrame(x, index=pd.Index(candidates, name="deck"), columns=pd.Index(model.decks, name="opp"))
    return ranking, Matchups(frame(p[rows]), frame(low), frame(high), frame(model.games[rows]), pd.DataFrame(sample, columns=candidates)), meta


LEAD_CHANCE = 1 / 3  # groupe de tête : au moins 1 chance sur 3 de faire mieux que le n° 1


def calibrate(ranking: pd.DataFrame, matchups: Matchups, cal: Calibration | None, seed: int = 2) -> tuple[pd.DataFrame, Matchups]:
    """Taux attendus pour les jours suivants, corrigés de ce que le backtest a mesuré, et groupe de tête.

    Sur des semaines que le modèle n'avait pas vues, l'avance d'un deck sur 50 % ne vaut qu'une
    fraction ``slope`` de l'avance prévue : le deck en tête l'est en partie par chance, et la méta
    réagit. Chaque tirage du taux attendu devient 50 % + slope · (tirage − 50 %), plus un écart
    N(0, noise²) que l'incertitude du modèle n'explique pas. Le classement ne change pas (la correction
    est la même pour tous) ; les intervalles et P(meilleur) en tiennent compte. Sans calibration
    (``cal=None``), les tirages restent ceux du modèle.

    ``p_ahead`` : part des tirages où le deck fait mieux que le n° 1. ``lead`` : groupe de tête, le n° 1
    et les decks qui ont au moins ``LEAD_CHANCE`` de faire mieux que lui.
    """
    ranking = ranking.reset_index(drop=True).assign(model_rate=ranking["win_rate"].to_numpy())
    draws = matchups.draws[list(ranking["deck"])].to_numpy()
    if cal is not None:
        rng = np.random.default_rng(seed)
        draws = 0.5 + cal.slope * (draws - 0.5) + rng.standard_normal(draws.shape) * cal.noise
        ranking["win_rate"] = 0.5 + cal.slope * (ranking["win_rate"] - 0.5)
        ranking["low"], ranking["high"] = np.quantile(draws, [0.05, 0.95], axis=0)
        ranking["p_best"] = np.bincount(draws.argmax(axis=1), minlength=len(ranking)) / len(draws)
    ranking["p_ahead"] = (draws > draws[:, [0]]).mean(axis=0)
    ranking["lead"] = (ranking.index == 0) | (ranking["p_ahead"] >= LEAD_CHANCE)
    return ranking, replace(matchups, draws=pd.DataFrame(draws, columns=list(ranking["deck"])))


# --------------------------------------------------------------------------- listes exactes

LIST_HALF_LIFE = 5.0  # la liste la plus jouée ces derniers jours fait mieux que la plus jouée de toujours (README)
LIST_LOOKBACK = 21.0


def signatures(data: Data, keys: pd.DataFrame) -> pd.Series:
    """Liste exacte de chaque joueur de ``keys`` : tuple trié (card_id, exemplaires). Les versions d'une
    même carte sont fusionnées (1 normale + 1 alternative = 2 exemplaires)."""
    dc = data.deck_cards.merge(keys[["tournament_id", "player"]], on=["tournament_id", "player"])
    dc = dc.groupby(["tournament_id", "player", "card_id"], as_index=False)["count"].sum().sort_values("card_id")
    dc["pair"] = list(zip(dc["card_id"], dc["count"]))
    return dc.groupby(["tournament_id", "player"])["pair"].agg(tuple)


def deck_lists(data: Data, legal: pd.Series, deck: str, now: float | None = None) -> pd.DataFrame:
    """Listes exactes jouables d'un deck : joueurs, joueurs récents, poids récent, énergies, dernière
    date ; de la plus jouée ces derniers jours à la moins jouée."""
    entries = data.entries[legal.to_numpy() & (data.entries["deck"] == deck).to_numpy()]
    columns = ["signature", "players", "recent", "weight", "energy", "last"]
    if entries.empty:
        return pd.DataFrame(columns=columns)
    dates = data.tournaments.set_index("tournament_id")["date"]
    if now is None:
        now = float(modelmod.days(data.tournaments["date"]).max()) + 1e-6
    rows = entries.set_index(["tournament_id", "player"]).join(signatures(data, entries).rename("signature"), how="inner").reset_index()
    rows["weight"] = recent_weight(rows, data.tournaments, now, LIST_HALF_LIFE)
    rows["recent"] = rows["weight"] >= 0.5 ** (LIST_LOOKBACK / LIST_HALF_LIFE)
    rows["weight"] = rows["weight"].where(rows["recent"], 0.0)
    rows["date"] = rows["tournament_id"].map(dates).str[:10]
    rows["energy"] = rows["energy"].fillna("") if "energy" in rows else ""
    top = lambda s: next(iter(s[s != ""].mode()), "")
    usual = top(rows["energy"])
    out = rows.groupby("signature").agg(players=("player", "size"), recent=("recent", "sum"), weight=("weight", "sum"),
                                        energy=("energy", top), last=("date", "max")).reset_index()
    out["energy"] = out["energy"].where(out["energy"] != "", usual)
    return out.sort_values(["weight", "players", "last"], ascending=False, ignore_index=True)[columns]


def recommended_list(lists: pd.DataFrame) -> pd.Series | None:
    """La liste la plus jouée ces derniers jours, parmi celles d'au moins ``MIN_PLAYERS`` joueurs récents
    (à défaut, la plus jouée)."""
    if lists.empty:
        return None
    proven = lists[lists["recent"] >= MIN_PLAYERS]
    return (proven if len(proven) else lists).iloc[0]


def energy_types(energy: str, cards: pd.DataFrame | None = None) -> list[str]:
    """Énergies à choisir en jeu, en français. Sans indication des joueurs : le type des Pokémon de la liste."""
    types = [e for e in str(energy or "").split("+") if e in ENERGY_FR]
    if not types and cards is not None and "element" in cards:
        split = cards.assign(element=cards["element"].fillna("").str.split("/")).explode("element")
        found = split[split["element"].isin(list(ENERGY_FR))].groupby("element")["count"].sum().sort_values(ascending=False)
        types = list(found.index[:1])
    return [ENERGY_FR[t] for t in dict.fromkeys(types)]


def list_difference(a: tuple, b: tuple) -> dict[str, int]:
    """Exemplaires de chaque carte dans la liste a moins ceux de la liste b (cartes qui diffèrent)."""
    ca, cb = dict(a), dict(b)
    return {c: ca.get(c, 0) - cb.get(c, 0) for c in sorted(set(ca) | set(cb)) if ca.get(c, 0) != cb.get(c, 0)}


def print_code(set_code: str, number) -> str:
    """Code d'une impression à la manière de Limitless : « C1-060 », « P-A-005 »."""
    short = set_code.replace("PROMO-", "P-") if isinstance(set_code, str) else set_code
    return f"{short}-{int(number):03d}"


def list_cards(data: Data, signature: tuple, allowed=None) -> pd.DataFrame:
    """Cartes d'une liste exacte : nombre, noms, catégorie, version proposée, jouable ou non.

    La version proposée vient d'une extension permise (à défaut, la promo d'une carte permise en plus),
    puis la moins rare, puis la plus ancienne ; à date égale, une extension normale passe avant une
    promo (souvent une récompense d'événement passé).
    """
    pool = as_pool(allowed)
    wanted = [cid for cid, _ in signature]
    prints = data.prints[data.prints["card_id"].isin(wanted)]
    rank = {r: i for i, r in enumerate(RARITY_ORDER)}
    release = dict(zip(data.sets["set"], data.sets["release_date"]))
    prints = prints.assign(
        _outside=pool.print_rank(prints) if pool is not None else 0,
        _promo=prints["set"].str.startswith("PROMO"),
        _rank=prints["rarity"].map(rank).fillna(99),
        _release=prints["set"].map(release),
    )
    suggested = prints.sort_values(["_outside", "_rank", "_release", "_promo", "number"]).drop_duplicates("card_id").set_index("card_id")
    cards = data.cards.set_index("card_id")
    names = cards["name_fr"].fillna(cards["name"]) if "name_fr" in cards else cards["name"]
    ok = available_cards(data.cards, pool)
    table = pd.DataFrame(
        [
            {
                "count": n,
                "name": cards.loc[cid, "name"],
                "name_fr": names[cid],
                "category": cards.loc[cid, "category"],
                "element": cards.loc[cid, "element"] if "element" in cards else None,
                "print": print_code(suggested.loc[cid, "set"], suggested.loc[cid, "number"]) if cid in suggested.index else "",
                "set": suggested.loc[cid, "set"] if cid in suggested.index else "",
                "available": bool(ok.get(cid, False)),
                "card_id": cid,
            }
            for cid, n in signature
        ]
    )
    table["_pokemon"] = table["category"] != "pokemon"
    return table.sort_values(["_pokemon", "count", "name"], ascending=[True, False, True]).drop(columns="_pokemon").reset_index(drop=True)


def list_text(title: str, cards: pd.DataFrame, energy: list[str] | None = None) -> str:
    """Liste à copier : « 2× Méga-Altaria-ex (B1-102) », Pokémon puis Dresseurs, énergies à la fin."""
    lines = [f"{title} : {int(cards['count'].sum())} cartes"]
    for label, part in (("Pokémon", cards[cards["category"] == "pokemon"]), ("Dresseurs", cards[cards["category"] != "pokemon"])):
        if len(part):
            lines += ["", f"{label} ({int(part['count'].sum())})"]
            lines += [f"{r.count}× {r.name_fr} ({r.print})" + ("" if r.available else "  ← hors de ta réserve") for r in part.itertuples()]
    if energy:
        lines += ["", "Énergie : " + " + ".join(energy)]
    return "\n".join(lines)


# --------------------------------------------------------------------------- tout-en-un


@dataclass
class Analysis:
    data: Data  # tournois du format
    model: Model
    meta: pd.DataFrame
    legal: pd.Series
    allowed: Pool | None
    ranking: pd.DataFrame
    matchups: Matchups | None = None
    format_id: str = STANDARD
    _lists: dict = field(default_factory=dict, repr=False)

    def lists(self, deck: str) -> pd.DataFrame:
        """Listes exactes d'un deck (voir ``deck_lists``), calculées une seule fois."""
        if deck not in self._lists:
            self._lists[deck] = deck_lists(self.data, self.legal, deck, self.model.now)
        return self._lists[deck]

    def cards(self, signature: tuple) -> pd.DataFrame:
        return list_cards(self.data, signature, self.allowed)


def matchup_table(analysis: Analysis, deck: str, min_share: float = modelmod.MIN_SHARE) -> pd.DataFrame:
    """Duels d'un deck candidat contre chaque deck de la méta, du pire au meilleur."""
    m, meta = analysis.matchups, analysis.meta
    if m is None or deck not in m.mean.index:
        return pd.DataFrame()
    rows = pd.DataFrame(
        {
            "opp": m.mean.columns,
            "name": meta["name"].to_numpy(),
            "name_fr": meta["name_fr"].to_numpy(),
            "share": meta["share"].to_numpy(),
            "win": m.mean.loc[deck].to_numpy(),
            "low": m.low.loc[deck].to_numpy(),
            "high": m.high.loc[deck].to_numpy(),
            "games": m.games.loc[deck].to_numpy(),
        }
    )
    rows = rows[(rows["opp"] != deck) & (rows["opp"] != OTHERS) & (rows["share"] >= min_share)]
    return rows.sort_values("win", ignore_index=True)


def analyze(
    data: Data,
    sets: set[str] | None = None,
    event_promos: bool = False,
    max_missing: int = 0,
    min_lists: float | None = None,
    draws: int = 4000,
    seed: int = 0,
    format_id: str = STANDARD,
    pool: Pool | None = None,
) -> Analysis:
    """Classement des decks d'un format (par défaut le standard, pour le classé).

    La réserve de son deck est ``pool`` si elle est donnée ; sinon, en standard, les extensions
    ``sets`` (None : toutes), les dresseurs de boutique, et les promos d'événement si ``event_promos`` ;
    dans un autre format, la réserve du format. ``max_missing`` : exemplaires hors réserve tolérés dans
    une liste (à trouver ou remplacer). Les taux sont corrigés par ``data.calibration`` (mesurée sur
    le standard, appliquée telle quelle aux autres formats) quand elle existe.
    """
    window = select(data, format_id)
    model = modelmod.fit(
        modelmod.prepare(window.tournaments, window.entries, window.matches, window.cards, data.skill), params=params_for(format_id)
    )
    if pool is None:
        pool = user_pool(data, sets, event_promos) if format_id == STANDARD else rules_pool(data, format_id)
    legal = legal_entries(window, pool, max_missing)
    ranking, matchups, meta = rank_decks(model, window, legal, MIN_LISTS if min_lists is None else min_lists, draws, seed)
    if matchups is not None:
        ranking, matchups = calibrate(ranking, matchups, data.calibration)
    return Analysis(window, model, meta, legal, pool, ranking, matchups, format_id)
