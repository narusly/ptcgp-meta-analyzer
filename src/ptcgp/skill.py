"""Niveau des joueurs, pour juger les decks à joueurs égaux.

Un deck rare, joué surtout par des spécialistes, gagne plus que ce qu'il vaut entre les mains d'un
joueur moyen : son taux mélange la force du deck et le niveau de ceux qui le jouent. Pour séparer
les deux, on suit le niveau de chaque joueur d'un tournoi à l'autre.

Ce calcul a besoin des vrais pseudos Limitless (pour reconnaître un joueur d'un tournoi à l'autre) :
il se fait dans la mise à jour, sur le cache brut privé. Les tables publiées ne gardent, pour chaque
match, que l'écart de niveau entre les deux adversaires avant le tournoi (``skill_diff``), arrondi :
ni pseudo, ni niveau individuel.

Modèle (filtre de Kalman approché, dans l'esprit de Glicko) : pour une manche entre le joueur a
(deck d) et le joueur b (deck e),

    logit P(a gagne) = (θ_d + R_a) − (θ_e + R_b)

où R est le niveau du joueur et θ la force du deck, tous deux en logit par manche. Chaque niveau a
une moyenne et une variance : a priori R ~ N(0, σ²) pour un nouveau joueur, θ ~ N(0, σ_deck²) pour un
nouveau deck. On parcourt les tournois dans l'ordre chronologique ; après chacun, un pas de Newton
avec l'a priori met à jour les decks, puis les joueurs, et la variance de chacun diminue avec
l'information accumulée. Entre deux tournois, la variance remonte lentement (un niveau peut changer).
Le niveau publié pour un match est celui d'avant le tournoi : il n'utilise aucun résultat postérieur.

σ est choisi en prévoyant chaque tournoi avec les niveaux d'avant (perte logarithmique par manche),
et comparé à σ = 0 (aucun niveau, decks seuls) : si connaître les joueurs n'aide pas à prévoir, σ = 0
et aucune correction n'est faite.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

SIGMA_GRID = (0.0, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8)
DECK_SIGMA = 0.3
PLAYER_DRIFT_DAYS = 365  # en un an sans tournoi, la variance d'un joueur regagne σ²
DECK_DRIFT_DAYS = 60  # la force d'un deck bouge plus vite (nouvelles extensions, méta)
BURN_IN_DAYS = 28  # les premières semaines (tout le monde est inconnu) ne comptent pas pour choisir σ
ROUND = 2  # décimales publiées


@dataclass
class SkillFit:
    sigma: float
    skill_diff: np.ndarray  # par match : niveau du joueur 1 − niveau du joueur 2, avant le tournoi
    loss: pd.DataFrame  # par tournoi : manches, perte logarithmique prédictive (σ choisi et σ = 0)
    grid: pd.DataFrame  # perte par manche de chaque σ essayé
    gain: tuple[float, float, float]  # gain de perte par manche face à σ = 0, intervalle à 95 % (bootstrap par tournoi)
    players: int


def games_frame(matches: pd.DataFrame, entries: pd.DataFrame, tournaments: pd.DataFrame) -> pd.DataFrame:
    """Une ligne par match exploitable, dans l'ordre chronologique : joueurs (vrais pseudos), decks,
    manches gagnées par le joueur 1, manches jouées.

    ``entries`` doit avoir une colonne ``deck_key`` (deck fusionné, propre au format) ; ``tournaments``
    les colonnes tournament_id, date, multideck, records_ok. Les tournois Dual Deck (deck inconnu à
    chaque manche) et ceux dont les bilans ne collent pas (tournois par équipes) sont écartés.
    """
    t = tournaments.copy()
    ok = ~t["multideck"].fillna(False).astype(bool) & (t["records_ok"].fillna(0) >= 0.95)
    t = t[ok]
    m = matches[matches["tournament_id"].isin(set(t["tournament_id"]))]
    decks = entries.set_index(["tournament_id", "player"])["deck_key"]
    d1 = decks.reindex(pd.MultiIndex.from_arrays([m["tournament_id"], m["player1"]])).to_numpy()
    d2 = decks.reindex(pd.MultiIndex.from_arrays([m["tournament_id"], m["player2"]])).to_numpy()
    total = (m["games1"] + m["games2"]).to_numpy()
    result = m["result"].to_numpy()
    w1 = np.where(total > 0, m["games1"], np.select([result == 1, result == 0], [1.0, 0.5], 0.0)).astype(float)
    n = np.where(total > 0, total, 1).astype(float)
    start = pd.to_datetime(t.set_index("tournament_id")["date"], utc=True)
    days = (start - pd.Timestamp("2020-01-01", tz="UTC")).dt.total_seconds() / 86400
    out = pd.DataFrame(
        {
            "row": m.index.to_numpy(),
            "tournament_id": m["tournament_id"].to_numpy(),
            "day": m["tournament_id"].map(days).to_numpy(dtype=float),
            "p1": m["player1"].to_numpy(),
            "p2": m["player2"].to_numpy(),
            "d1": d1,
            "d2": d2,
            "w1": w1,
            "n": n,
        }
    )
    out = out.dropna(subset=["d1", "d2"])
    return out.sort_values(["day", "tournament_id"], kind="stable", ignore_index=True)


def rate(games: pd.DataFrame, sigma: float, deck_sigma: float = DECK_SIGMA) -> tuple[np.ndarray, pd.DataFrame]:
    """Parcourt les tournois dans l'ordre ; renvoie, pour chaque ligne de ``games``, l'écart de niveau
    (joueur 1 − joueur 2) avant le tournoi, et la perte logarithmique prédictive de chaque tournoi."""
    players, p1 = np.unique(np.concatenate([games["p1"].to_numpy(), games["p2"].to_numpy()]).astype(str), return_inverse=True)
    p1, p2 = p1[: len(games)], p1[len(games):]
    decks, dk = np.unique(np.concatenate([games["d1"].to_numpy(), games["d2"].to_numpy()]).astype(str), return_inverse=True)
    d1, d2 = dk[: len(games)], dk[len(games):]
    w1, n, day = games["w1"].to_numpy(), games["n"].to_numpy(), games["day"].to_numpy()

    mu_p, var_p, seen_p = np.zeros(len(players)), np.full(len(players), sigma**2), np.full(len(players), np.nan)
    mu_d, var_d, seen_d = np.zeros(len(decks)), np.full(len(decks), deck_sigma**2), np.full(len(decks), np.nan)
    use_players = sigma > 0
    skill_diff = np.zeros(len(games))
    tids = games["tournament_id"].to_numpy()
    starts = np.flatnonzero(np.r_[True, tids[1:] != tids[:-1]])
    bounds = np.r_[starts, len(games)]
    losses = []

    def drift(var, seen, idx, today, prior_var, days):
        """Entre deux tournois, la variance remonte vers l'a priori (le niveau a pu changer)."""
        gap = np.where(np.isnan(seen[idx]), 0.0, today - seen[idx])
        var[idx] = np.minimum(var[idx] + prior_var * gap / days, prior_var)
        seen[idx] = today

    def newton(mu, var, idx_a, idx_b, resid, info, size):
        """Un pas de Newton avec l'a priori N(mu, var) pour chaque entité (a côté +, b côté −)."""
        g = np.bincount(idx_a, resid, size) - np.bincount(idx_b, resid, size)
        h = np.bincount(idx_a, info, size) + np.bincount(idx_b, info, size)
        touched = h > 0
        prec = 1 / var[touched] + h[touched]
        mu[touched] += g[touched] / prec
        var[touched] = 1 / prec

    for a, b in zip(bounds[:-1], bounds[1:]):
        s = slice(a, b)
        today = day[a]
        tp = np.unique(np.r_[p1[s], p2[s]])
        td = np.unique(np.r_[d1[s], d2[s]])
        if use_players:
            drift(var_p, seen_p, tp, today, sigma**2, PLAYER_DRIFT_DAYS)
        drift(var_d, seen_d, td, today, deck_sigma**2, DECK_DRIFT_DAYS)

        skill = mu_p[p1[s]] - mu_p[p2[s]]
        skill_diff[s] = skill
        logit = mu_d[d1[s]] - mu_d[d2[s]] + skill
        p = 1 / (1 + np.exp(-logit))
        q = np.clip(p, 1e-6, 1 - 1e-6)
        losses.append((tids[a], today, n[s].sum(), float(-(w1[s] * np.log(q) + (n[s] - w1[s]) * np.log(1 - q)).sum())))

        # Decks d'abord (miroirs exclus : ils ne disent rien du deck), puis joueurs avec les decks à jour
        mirror = d1[s] == d2[s]
        keep = ~mirror
        resid, info = w1[s] - n[s] * p, n[s] * p * (1 - p)
        newton(mu_d, var_d, d1[s][keep], d2[s][keep], resid[keep], info[keep], len(decks))
        if use_players:
            logit = mu_d[d1[s]] - mu_d[d2[s]] + skill
            p = 1 / (1 + np.exp(-logit))
            newton(mu_p, var_p, p1[s], p2[s], w1[s] - n[s] * p, n[s] * p * (1 - p), len(players))

    loss = pd.DataFrame(losses, columns=["tournament_id", "day", "games", "loss"])
    return skill_diff, loss


def fit(games: pd.DataFrame, grid=SIGMA_GRID, bootstrap: int = 2000, seed: int = 0) -> SkillFit:
    """Essaie chaque σ de la grille et garde celui qui prévoit le mieux les tournois suivants."""
    runs = {s: rate(games, s) for s in grid}
    first = games["day"].min() if len(games) else 0.0
    scored = {s: loss[loss["day"] >= first + BURN_IN_DAYS] for s, (_, loss) in runs.items()}
    per_game = {s: l["loss"].sum() / max(l["games"].sum(), 1) for s, l in scored.items()}
    best = min(per_game, key=per_game.get)
    base = scored[0.0] if 0.0 in scored else scored[best]
    diff = (base["loss"].to_numpy() - scored[best]["loss"].to_numpy())
    games_t = base["games"].to_numpy()
    if len(diff):
        boot = np.random.default_rng(seed).integers(0, len(diff), size=(bootstrap, len(diff)))
        values = diff[boot].sum(axis=1) / games_t[boot].sum(axis=1)
        gain = (float(diff.sum() / games_t.sum()), float(np.quantile(values, 0.025)), float(np.quantile(values, 0.975)))
    else:
        gain = (0.0, 0.0, 0.0)
    loss = runs[best][1].assign(base_loss=runs[0.0][1]["loss"] if 0.0 in runs else np.nan)
    grid_table = pd.DataFrame({"sigma": list(per_game), "loss_per_game": list(per_game.values())})
    players = len(set(games["p1"]) | set(games["p2"]))
    return SkillFit(best, np.round(runs[best][0], ROUND), loss, grid_table, gain, players)
