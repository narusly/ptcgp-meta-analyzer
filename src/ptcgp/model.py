"""Modèle des duels : quelle chance a le deck i de battre le deck j aujourd'hui ?

Pour une manche entre un joueur du deck i et un joueur du deck j, à niveau connu (voir skill.py),

    logit P(i gagne) = M_ij + (écart de niveau des joueurs)
    M_ij = (θ_i − θ_j) + Σ u_pq + g · (avantage de type) + e_ij

- θ : force générale de chaque deck ;
- u_pq : effet propre au face-à-face des Pokémon p (deck i) et q (deck j). Deux decks bâtis sur le
  même Pokémon partagent ainsi ce qu'on apprend de l'un et de l'autre ;
- avantage de type : le deck attaque-t-il la faiblesse de l'autre ? g est appris sur les données ;
- e_ij : ce que ce duel précis a de particulier.

Chaque terme a un a priori gaussien centré sur 0 : un deck peu joué reste près de 50 % tant qu'il n'a
pas fait ses preuves, au lieu de sauter en tête sur quelques bons tournois. C'est un processus gaussien
sur les duels, de covariance connue ; on le résout par la méthode de Newton (approximation de Laplace)
et par gradient conjugué, avec des produits de matrices decks × decks (jamais duels × duels) : une
fraction de seconde pour 200 decks.

Le passé s'oublie peu à peu (demi-vie ``half_life``) au lieu d'être coupé net à chaque extension : les
decks d'avant gardent leur acquis, les nouveaux entrent dès leurs premiers tournois. La popularité des
adversaires suit la même règle, avec une demi-vie plus courte (``meta_half_life``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .archetypes import slugify

OTHERS = "autres"
OTHERS_NAME = "Autres decks"
MIN_WEIGHT = 5.0  # un deck suivi à part a au moins 5 joueurs (une fois l'oubli appliqué)
MIN_SHARE = 0.005  # ou au moins 0,5 % de la méta actuelle


@dataclass(frozen=True)
class Params:
    """Réglages du modèle, en logit (0,1 ≈ 2,5 points de victoire) et en jours.

    Choisis sur les tournois d'août à décembre 2026, puis vérifiés sur ceux d'avril à août (README)."""

    half_life: float = 60.0  # oubli des résultats
    meta_half_life: float = 14.0  # oubli de la popularité
    lookback: float = 120.0  # au-delà, les résultats ne comptent plus
    strength: float = 0.08  # écart-type de θ
    pokemon: float = 0.30  # écart-type de u
    matchup: float = 0.25  # écart-type de e
    type_edge: float = 0.30  # écart-type de g


STANDARD_PARAMS = Params()
# Formats à règles spéciales : peu de tournois, étalés dans le temps, et des règles qui ne bougent pas
SPECIAL_PARAMS = Params(half_life=365.0, meta_half_life=120.0, lookback=3650.0)


def sigmoid(x):
    return 1 / (1 + np.exp(-x))


def days(dates: pd.Series) -> np.ndarray:
    """Jours (avec décimales) depuis le 1er janvier 2020."""
    return ((pd.to_datetime(dates, utc=True) - pd.Timestamp("2020-01-01", tz="UTC")).dt.total_seconds() / 86400).to_numpy(float)


def day_of(date: str) -> float:
    return float(days(pd.Series([date]))[0])


# --------------------------------------------------------------------------- données


def deck_features(decks: pd.Index, cards: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """(F, avantage de type). F[d, p] : part du Pokémon p dans le nom du deck d (lignes de norme 1).
    avantage[i, j] : part des Pokémon de i dont le type est la faiblesse de ceux de j, moins l'inverse.
    Un Pokémon à deux types (« fire/psychic ») frappe avec l'un comme avec l'autre."""
    info: dict = {}
    if {"element", "weakness"} <= set(cards):
        for c in cards[cards["category"] == "pokemon"].itertuples():
            value = tuple(x.split("/") if isinstance(x, str) else [] for x in (c.element, c.weakness))
            name = slugify(c.name)
            for s in str(c.sets).lower().split("|"):
                info.setdefault((name, s.replace("promo-", "p-")), value)
            info.setdefault(name, value)
    parsed = [[tuple(p.rsplit("@", 1)) if "@" in p else (p, "") for p in str(d).split("+")] for d in decks]
    names = {n: i for i, n in enumerate(sorted({n for d in parsed for n, _ in d}))}
    types = {t: i for i, t in enumerate(sorted({t for v in info.values() for part in v for t in part}))}
    F = np.zeros((len(decks), len(names)))
    attack, weak = np.zeros((len(decks), len(types))), np.zeros((len(decks), len(types)))
    for i, deck in enumerate(parsed):
        for name, s in deck:
            F[i, names[name]] = 1.0
            elements, weaknesses = info.get((name, s)) or info.get(name) or ([], [])
            for t in elements:
                attack[i, types[t]] += 1 / len(deck)
            for t in weaknesses:
                weak[i, types[t]] += 1 / len(deck)
        F[i] /= np.linalg.norm(F[i])
    edge = attack @ weak.T
    return F, edge - edge.T


@dataclass
class Games:
    """Matchs et joueurs d'un format, prêts pour le calcul (une ligne par match, une par joueur inscrit)."""

    decks: pd.Index
    F: np.ndarray  # deck × Pokémon
    edge: np.ndarray  # avantage de type, deck × deck
    d1: np.ndarray
    d2: np.ndarray
    wins: np.ndarray  # manches gagnées par le joueur 1 (un nul vaut une demi-manche)
    n: np.ndarray
    skill: np.ndarray  # niveau du joueur 1 − niveau du joueur 2
    day: np.ndarray
    e_deck: np.ndarray
    e_day: np.ndarray


def prepare(tournaments: pd.DataFrame, entries: pd.DataFrame, matches: pd.DataFrame, cards: pd.DataFrame, skill: bool = True) -> Games:
    """Avec le détail des manches, chaque manche compte ; sinon le match vaut une manche."""
    when = dict(zip(tournaments["tournament_id"], days(tournaments["date"]))) if len(tournaments) else {}
    known = entries.dropna(subset=["deck"])
    known = known[known["tournament_id"].isin(when)]
    decks = pd.Index(sorted(known["deck"].unique()))
    m = matches[matches["tournament_id"].isin(when)]
    deck_of = known.set_index(["tournament_id", "player"])["deck"]
    side = lambda col: decks.get_indexer(deck_of.reindex(pd.MultiIndex.from_arrays([m["tournament_id"], m[col]])).to_numpy())
    d1, d2 = side("player1"), side("player2")
    total, result = (m["games1"] + m["games2"]).to_numpy(), m["result"].to_numpy()
    wins = np.where(total > 0, m["games1"], np.select([result == 1, result == 0], [1.0, 0.5], 0.0)).astype(float)
    n = np.where(total > 0, total, 1).astype(float)
    diff = m["skill_diff"].fillna(0.0).to_numpy(float) if skill and "skill_diff" in m else np.zeros(len(m))
    ok = (d1 >= 0) & (d2 >= 0)
    F, edge = deck_features(decks, cards)
    return Games(decks, F, edge, d1[ok], d2[ok], wins[ok], n[ok], diff[ok], m["tournament_id"].map(when).to_numpy(float)[ok],
                 decks.get_indexer(known["deck"]), known["tournament_id"].map(when).to_numpy(float))


# --------------------------------------------------------------------------- ajustement


@dataclass
class Model:
    """Duels à la date ``now``. L'indice 0 regroupe les decks trop rares (« Autres decks »)."""

    decks: list[str]
    local: np.ndarray  # indice global d'un deck (Games.decks) → indice dans ``decks`` (0 : autres)
    share: np.ndarray  # popularité actuelle
    players: np.ndarray  # joueurs, une fois l'oubli de la popularité appliqué
    logit: np.ndarray  # M, à joueurs égaux
    games: np.ndarray  # manches observées
    params: Params
    now: float
    _S: np.ndarray = field(repr=False, default=None)
    _G: np.ndarray = field(repr=False, default=None)
    _edge: np.ndarray = field(repr=False, default=None)
    _I: np.ndarray = field(repr=False, default=None)
    _J: np.ndarray = field(repr=False, default=None)
    _info: np.ndarray = field(repr=False, default=None)  # information (Fisher) de chaque duel observé
    _alpha: np.ndarray = field(repr=False, default=None)

    @property
    def p(self) -> np.ndarray:
        """p[i, j] = P(i bat j) pour des joueurs de même niveau ; miroir : 50 %."""
        p = sigmoid(self.logit)
        np.fill_diagonal(p, 0.5)
        return p

    @property
    def type_effect(self) -> float:
        """Avantage, en logit, d'un deck dont tous les Pokémon frappent la faiblesse de l'autre."""
        return float(self.params.type_edge**2 * (self._alpha @ self._edge[self._I, self._J]))

    def expected(self) -> np.ndarray:
        """Taux de victoire de chaque deck contre la méta actuelle."""
        return self.p @ self.share

    # Covariance a priori appliquée à une matrice antisymétrique B (poids de chaque duel)
    def _prior(self, B: np.ndarray) -> np.ndarray:
        q = self.params
        t = self._S @ B.sum(axis=1)
        return (t[:, None] - t[None, :] + q.pokemon**2 * (self._G @ B @ self._G)
                + q.type_edge**2 * 0.5 * np.sum(B * self._edge) * self._edge + q.matchup**2 * B)

    def _spread(self, x: np.ndarray) -> np.ndarray:
        B = np.zeros_like(self.logit)
        B[self._I, self._J] = x
        return B - B.T

    def _solve(self, rhs: np.ndarray, start: np.ndarray | None = None, tol: float = 1e-5, iters: int = 400) -> np.ndarray:
        """(covariance a priori des duels observés + bruit)⁻¹ · rhs, par gradient conjugué."""
        I, J, q, G, S = self._I, self._J, self.params, self._G, self._S
        diag = (S[I, I] + S[J, J] - 2 * S[I, J] + q.matchup**2 + q.pokemon**2 * (G[I, I] * G[J, J] - G[I, J] ** 2)
                + q.type_edge**2 * self._edge[I, J] ** 2 + 1 / self._info)
        apply = lambda x: self._prior(self._spread(x))[I, J] + x / self._info
        x = np.zeros(len(rhs)) if start is None else start.copy()
        r = rhs - apply(x) if start is not None else rhs.copy()
        y = r / diag
        d, rz, goal = y.copy(), r @ y, tol**2 * (rhs @ (rhs / diag))
        for _ in range(iters):
            if rz <= goal:
                break
            Ad = apply(d)
            step = rz / (d @ Ad)
            x += step * d
            r -= step * Ad
            y = r / diag
            rz, old = r @ y, rz
            d = y + rz / old * d
        return x

    def covariance(self, rows: np.ndarray) -> np.ndarray:
        """Covariance a posteriori des taux attendus des decks ``rows`` : incertitude des duels (linéarisée),
        plus celle de la popularité des adversaires."""
        p, share = self.p, self.share
        weights = share[None, :] * p[rows] * (1 - p[rows])
        obs, prior = [], np.zeros((len(rows), len(rows)))
        basis = []
        for k, i in enumerate(rows):
            B = np.zeros_like(p)
            B[i] = weights[k]
            B[i, i] = 0.0
            basis.append(B - B.T)
        images = [self._prior(B) for B in basis]
        for a in range(len(rows)):
            for b in range(len(rows)):
                prior[a, b] = np.sum(basis[a][rows[a]] * images[b][rows[a]])
            obs.append(images[a][self._I, self._J])
        R = np.array(obs)
        cov = prior
        if len(self._I):
            cov = prior - R @ np.array([self._solve(r, tol=1e-2) for r in R]).T
        meta = p[rows] - self.expected()[rows][:, None]
        cov = (cov + cov.T) / 2 + (meta * share) @ meta.T / (self.players.sum() + 1)
        return cov

    def duel_sd(self) -> np.ndarray:
        """Écart-type approché de chaque M_ij : ce que l'a priori laisse libre, réduit par les manches
        observées de ce duel (un peu prudent : l'information venue des duels voisins n'est pas déduite)."""
        q, G = self.params, self._G
        g = np.diag(G)
        free = q.matchup**2 + q.pokemon**2 * np.clip(g[:, None] * g[None, :] - G**2, 0, None) + 2 * q.strength**2
        info = np.zeros_like(free)
        info[self._I, self._J] = info[self._J, self._I] = self._info
        return np.sqrt(1 / (1 / free + info))


def decayed_counts(deck: np.ndarray, day: np.ndarray, now: float, half_life: float, lookback: float, size: int,
                   keep: np.ndarray | None = None) -> np.ndarray:
    """Joueurs par deck avant ``now``, chacun pesant 0,5^(âge / demi-vie)."""
    ok = (day < now) & (day >= now - lookback)
    if keep is not None:
        ok &= keep
    return np.bincount(deck[ok], 0.5 ** ((now - day[ok]) / half_life), size)


def fit(g: Games, now: float | None = None, params: Params = STANDARD_PARAMS, steps: int = 3,
        popularity: np.ndarray | None = None, lasting: np.ndarray | None = None) -> Model:
    """Ajuste le modèle avec les seuls tournois commencés avant ``now`` (défaut : tous).

    Pour un événement (events.py) : ``popularity`` impose le nombre de joueurs attendu de chaque deck de
    ``g.decks``, au lieu de le lire dans les tournois ; les matchs marqués ``lasting`` ne s'oublient pas."""
    size = len(g.decks)
    if now is None:
        now = float(g.e_day.max()) + 1e-6 if size else 0.0
    weight = decayed_counts(g.e_deck, g.e_day, now, params.half_life, params.lookback, size)
    current = decayed_counts(g.e_deck, g.e_day, now, params.meta_half_life, min(6 * params.meta_half_life, params.lookback), size)
    enough = max(MIN_SHARE * current.sum(), 3)
    if popularity is not None:  # chaque deck attendu est suivi : les decks rares du standard n'en disent rien
        current, enough = np.asarray(popularity, float), 1e-9
    tracked = np.flatnonzero((weight >= MIN_WEIGHT) | (current >= enough))
    local = np.zeros(size, int)
    local[tracked] = np.arange(1, len(tracked) + 1)
    K = len(tracked) + 1

    ok = (g.day < now) & (g.day >= now - params.lookback)
    a, b = local[g.d1[ok]], local[g.d2[ok]]
    duel = a != b
    a, b = a[duel], b[duel]
    wins, n, skill = (x[ok][duel] for x in (g.wins, g.n, g.skill))
    recency = 0.5 ** ((now - g.day[ok][duel]) / params.half_life)
    if lasting is not None:
        recency = np.where(lasting[ok][duel], 1.0, recency)
    sign = np.where(a < b, 1.0, -1.0)
    pairs, inv = np.unique(np.minimum(a, b) * K + np.maximum(a, b), return_inverse=True)

    F = np.zeros((K, g.F.shape[1]))
    F[1:] = g.F[tracked]
    G = F @ F.T
    G[0, 0] = 1.0
    edge = np.zeros((K, K))
    edge[1:, 1:] = g.edge[np.ix_(tracked, tracked)]
    share = np.r_[max(current.sum() - current[tracked].sum(), 0.0), current[tracked]]
    games = np.bincount(a * K + b, n, K * K).reshape(K, K)
    model = Model([OTHERS, *g.decks[tracked]], local, share / max(share.sum(), 1e-9), share, np.zeros((K, K)), games + games.T, params, now,
                  params.strength**2 * np.eye(K), G, edge, pairs // K, pairs % K, np.ones(len(pairs)), np.zeros(len(pairs)))
    for _ in range(steps if len(pairs) else 0):  # Newton : à chaque pas, un problème gaussien
        logit = model.logit[model._I, model._J]
        p = sigmoid(sign * logit[inv] + skill)
        gradient = np.bincount(inv, recency * sign * (wins - n * p))
        model._info = np.bincount(inv, recency * n * p * (1 - p)) + 1e-9
        model._alpha = model._solve(logit + gradient / model._info, start=model._alpha)
        model.logit = model._prior(model._spread(model._alpha))
    return model
