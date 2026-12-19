"""Niveau des joueurs : le filtre retrouve les bons joueurs, et la correction rend à un deck joué par
des experts sa vraie valeur."""

import numpy as np
import pandas as pd

from ptcgp import skill, stats


def league(skilled: bool, tournaments: int = 30, rounds: int = 5, seed: int = 0) -> tuple[pd.DataFrame, dict]:
    """Deux decks de même force ; 40 joueurs, dont 10 experts (+0,8 logit) qui jouent tous le deck X.
    Sans ``skilled``, les experts n'ont aucun avantage. Un tournoi par semaine, ``rounds`` rondes
    d'appariements au hasard."""
    rng = np.random.default_rng(seed)
    level = {f"p{i}": (0.8 if i < 10 and skilled else 0.0) for i in range(40)}
    deck = {p: ("X" if i < 10 or i % 2 else "Y") for i, p in enumerate(level)}
    rows = []
    for t in range(tournaments):
        for _ in range(rounds):
            players = rng.permutation(list(level))
            for a, b in zip(players[::2], players[1::2]):
                p = 1 / (1 + np.exp(-(level[a] - level[b])))
                win = rng.random() < p
                rows.append({"tournament_id": f"t{t:02d}", "day": 7.0 * t, "p1": a, "p2": b, "d1": deck[a], "d2": deck[b],
                             "w1": float(win), "n": 1.0})
    return pd.DataFrame(rows), level


def test_ratings_find_the_skilled_players_and_beat_decks_alone():
    games, level = league(skilled=True)
    fit = skill.fit(games)
    assert fit.sigma > 0
    gain, low, _ = fit.gain
    assert gain > 0 and low > 0  # connaître les joueurs aide à prévoir les tournois suivants
    late = games["tournament_id"] >= "t20"
    true = games["p1"].map(level) - games["p2"].map(level)
    assert np.corrcoef(fit.skill_diff[late], true[late])[0, 1] > 0.5


def test_no_skill_gives_little_or_no_correction():
    games, _ = league(skilled=False)
    fit = skill.fit(games)
    assert fit.sigma <= 0.3
    assert np.abs(fit.skill_diff).mean() < 0.15


def test_skill_adjustment_removes_the_experts_advantage():
    # Deck X et Y se valent, mais les joueurs de X ont 0,8 logit d'avance : X gagne ~69 % des manches brutes
    rng = np.random.default_rng(3)
    n = 4000
    s = np.full(n, 0.8)
    wins = (rng.random(n) < 1 / (1 + np.exp(-s))).astype(float)
    long = pd.DataFrame({"deck": ["X"] * n + ["Y"] * n, "opp": ["Y"] * n + ["X"] * n,
                         "wins": np.r_[wins, 1 - wins], "n": 1.0, "skill": np.r_[s, -s]})
    assert long.loc[long["deck"] == "X", "wins"].mean() > 0.65
    adjusted = stats.skill_adjusted_wins(long)
    x = adjusted[: n].sum() / n
    assert abs(x - 0.5) < 0.03
    assert np.allclose(adjusted[:n] + adjusted[n:], 1.0)  # symétrique : ce que X gagne, Y le perd


def test_games_long_corrects_only_when_asked():
    from synthetic import make_data

    data = make_data()
    m = data.matches.assign(skill_diff=0.5)
    with_skill = stats.games_long(stats.Data(**{**data.__dict__, "matches": m}), stats.legal_entries(data, None), pd.Index(["A", "B", "C"]))
    without = stats.games_long(stats.Data(**{**data.__dict__, "matches": m, "skill": False}), stats.legal_entries(data, None), pd.Index(["A", "B", "C"]))
    assert not np.allclose(with_skill["wins"], without["wins"])
    assert np.allclose(without["wins"], stats.games_long(data, stats.legal_entries(data, None), pd.Index(["A", "B", "C"]))["wins"])
