"""Modèle des duels (processus gaussien) : justesse, prudence, oubli du passé, types, niveau des joueurs."""

import numpy as np
import pandas as pd
from synthetic import BEATS, make_data

from ptcgp import model as mm


def prepared(data, skill=True):
    return mm.prepare(data.tournaments, data.entries, data.matches, data.cards, skill)


def round_robin(rates: dict, games: int = 200, date: str = "2026-11-01", tid: str = "t1", players: int = 10, seed: int = 0, skill: float | None = None):
    """Tournoi fictif : ``rates[(d1, d2)]`` = probabilité que d1 batte d2, ``games`` manches par duel."""
    rng = np.random.default_rng(seed)
    decks = sorted({d for pair in rates for d in pair})
    entries = pd.DataFrame([{"tournament_id": tid, "player": f"{d}/{k}", "deck": d} for d in decks for k in range(players)])
    rows = []
    for (a, b), p in rates.items():
        for k in range(games):
            win = rng.random() < p
            rows.append({"tournament_id": tid, "player1": f"{a}/{k % players}", "player2": f"{b}/{k % players}", "result": 1 if win else 2,
                         "games1": int(win), "games2": int(not win), **({} if skill is None else {"skill_diff": skill})})
    return pd.DataFrame([{"tournament_id": tid, "date": f"{date}T10:00:00.000Z"}]), entries, pd.DataFrame(rows)


CARDS = pd.DataFrame({"card_id": ["PK_1", "PK_2"], "name": ["Flamey", "Leafy"], "category": ["pokemon"] * 2, "sets": ["B1"] * 2,
                      "element": ["fire", "grass"], "weakness": ["water", "fire"]})


def test_fit_learns_the_rock_paper_scissors_matchups():
    m = mm.fit(prepared(make_data()))
    p = pd.DataFrame(m.p, index=m.decks, columns=m.decks)
    for a, b in BEATS:
        assert p.loc[a, b] > 0.58 and p.loc[b, a] < 0.42
    assert np.allclose(m.p + m.p.T, 1.0) and np.allclose(np.diag(m.p), 0.5)
    assert abs(m.share.sum() - 1) < 1e-9
    assert np.allclose(m.expected(), m.p @ m.share)
    i, j = m.decks.index("A"), m.decks.index("B")
    assert m.games[i, j] == m.games[j, i] == 144  # 12 × 12 matchs d'une manche


def test_few_games_stay_close_to_even():
    t, e, g = round_robin({("x", "y"): 1.0}, games=6)
    small = mm.fit(mm.prepare(t, e, g, CARDS)).p.max()
    t, e, g = round_robin({("x", "y"): 1.0}, games=600)
    large = mm.fit(mm.prepare(t, e, g, CARDS)).p.max()
    assert 0.5 < small < 0.62 and large > 0.8  # 6 victoires sur 6 ne font pas un deck imbattable


def test_only_the_past_counts_and_old_results_fade():
    old = round_robin({("x", "y"): 0.9}, date="2026-08-01", tid="old")
    new = round_robin({("x", "y"): 0.1}, date="2026-11-01", tid="new", seed=1)
    g = mm.prepare(*(pd.concat(pair, ignore_index=True) for pair in zip(old, new)), CARDS)
    win = lambda m: m.p[m.decks.index("x"), m.decks.index("y")]
    assert win(mm.fit(g, mm.day_of("2026-09-01"))) > 0.75  # avant le second tournoi
    assert win(mm.fit(g)) < 0.4  # 200 manches de chaque côté, mais les récentes pèsent bien plus


def test_type_advantage_is_learned_and_carries_over_to_unseen_duels():
    m = {("flamey", f"leafy+x{i}"): 0.75 for i in range(8)}
    t, e, g = round_robin(m)
    e = pd.concat([e, pd.DataFrame([{"tournament_id": "t1", "player": f"new{k}", "deck": "flamey+newcomer"} for k in range(10)])], ignore_index=True)
    fit = mm.fit(mm.prepare(t, e, g, CARDS))
    assert fit.type_effect > 0.1
    i, j = fit.decks.index("flamey+newcomer"), fit.decks.index("leafy+x0")
    assert fit.games[i].sum() == 0 and fit.p[i, j] > 0.54  # aucune manche, mais on sait déjà un peu


def test_a_dual_type_pokemon_hits_with_both_types():
    cards = CARDS.assign(element=["fire/psychic", "grass"], weakness=["water", "psychic"])
    _, edge = mm.deck_features(pd.Index(["flamey", "leafy"]), cards)
    assert edge[0, 1] == 1 and edge[1, 0] == -1


def test_player_skill_is_not_credited_to_the_deck():
    rate = 1 / (1 + np.exp(-0.8))  # decks égaux, mais les joueurs de x ont 0,8 logit d'avance
    t, e, g = round_robin({("x", "y"): rate}, games=1500, skill=0.8)
    win = lambda skill: (lambda m: m.p[m.decks.index("x"), m.decks.index("y")])(mm.fit(mm.prepare(t, e, g, CARDS, skill)))
    assert win(False) > 0.62 and abs(win(True) - 0.5) < 0.03


def test_covariance_matches_the_dense_computation():
    data = make_data()
    m = mm.fit(prepared(data))
    q, K = m.params, len(m.decks)
    I, J = np.triu_indices(K, 1)
    cov = lambda i, j, k, l: (m._S[i, k] - m._S[i, l] - m._S[j, k] + m._S[j, l] + q.pokemon**2 * (m._G[i, k] * m._G[j, l] - m._G[i, l] * m._G[j, k])
                              + q.type_edge**2 * m._edge[i, j] * m._edge[k, l] + q.matchup**2 * ((i == k) & (j == l)))
    prior = cov(I[:, None], J[:, None], I[None, :], J[None, :])
    seen = np.array([np.flatnonzero((I == a) & (J == b))[0] for a, b in zip(m._I, m._J)])
    noise = np.diag(1 / m._info)
    post = prior - prior[:, seen] @ np.linalg.solve(prior[np.ix_(seen, seen)] + noise, prior[seen])
    rows = np.arange(1, K)
    w = m.p * (1 - m.p) * m.share[None, :]
    L = np.array([w[i, J] * (I == i) - w[i, I] * (J == i) for i in rows])
    meta = m.p[rows] - m.expected()[rows][:, None]
    dense = L @ post @ L.T + (meta * m.share) @ meta.T / (m.players.sum() + 1)
    assert np.allclose(m.covariance(rows), dense, atol=1e-6)
    assert (m.duel_sd() > 0).all()


def test_no_tournament_gives_an_empty_model():
    data = make_data()
    empty = lambda df: df.iloc[:0]
    m = mm.fit(mm.prepare(empty(data.tournaments), empty(data.entries), empty(data.matches), data.cards))
    assert m.decks == [mm.OTHERS]
