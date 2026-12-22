"""Backtest et calibration des taux affichés."""

import numpy as np
import pandas as pd
import pytest
from synthetic import make_data

from ptcgp import backtest, stats


def weekly(weeks: int = 8, seed: int = 0) -> stats.Data:
    """Un tournoi par lundi depuis le 2 novembre 2026 (après la sortie de C1) : A bat B et C à 65 %,
    B et C se valent. 12 joueurs par deck et par tournoi, tous contre tous."""
    base = make_data()
    rng = np.random.default_rng(seed)
    card = {"A": "PK_1", "B": "PK_2", "C": "PK_3"}
    entries, deck_cards, matches, tournaments = [], [], [], []
    for w in range(weeks):
        tid = f"w{w}"
        date = (pd.Timestamp("2026-11-02") + pd.Timedelta(days=7 * w)).strftime("%Y-%m-%dT10:00:00.000Z")
        tournaments.append({"tournament_id": tid, "date": date, "records_ok": 1.0})
        players = [(f"{d}{k}", d) for d in "ABC" for k in range(12)]
        for p, d in players:
            entries.append({"tournament_id": tid, "player": p, "archetype_id": d.lower(), "archetype": f"Deck {d}", "wins": 0,
                            "losses": 0, "ties": 0, "placing": None, "drop": None, "has_decklist": True,
                            "deck": d, "deck_name": f"Deck {d}", "deck_name_fr": f"Deck {d}"})
            deck_cards.append({"tournament_id": tid, "player": p, "card_id": card[d], "set": "B1", "number": 1, "count": 2})
        for i, (p1, d1) in enumerate(players):
            for p2, d2 in players[i + 1:]:
                if d1 == d2:
                    continue
                p = 0.65 if d1 == "A" else 0.35 if d2 == "A" else 0.5
                r = 1 if rng.random() < p else 2
                matches.append({"tournament_id": tid, "phase": 1, "round": 1, "player1": p1, "player2": p2, "result": r,
                                "games1": int(r == 1), "games2": int(r == 2)})
    return stats.Data(base.sets, base.prints, base.cards, pd.DataFrame(tournaments), pd.DataFrame(entries),
                      pd.DataFrame(deck_cards), pd.DataFrame(matches))


def test_backtest_judges_each_day_with_the_past_only_and_picks_the_strong_deck():
    data = weekly()
    bt = backtest.run(data)
    assert list(bt.days["date"]) == ["2026-11-30", "2026-12-07", "2026-12-14", "2026-12-21"]  # 28 jours d'apprentissage
    assert (bt.days["top1_deck"] == "A").all()
    assert bt.days["games"].eq(432).all() and bt.days["average_n"].eq(864).all()  # chaque manche compte pour ses deux decks
    s = bt.summary.set_index("strategy")
    assert s.loc["top1", "mean"] == pytest.approx(0.65, abs=0.04) and s.loc["average", "mean"] == pytest.approx(0.5)
    assert s.loc["top1", "vs_average"] > 3 * s.loc["top1", "se"]
    assert bt.gain > 0
    cal = bt.calibration()
    assert cal["days"] == 4 and set(cal["strategies"]) == set(backtest.STRATEGIES)
    assert (cal["slope"], cal["noise"]) == (1.0, 0.0)  # trop peu de couples semaine × deck : pas de correction
    assert any("Backtest" in line for line in backtest.report(bt))
    # Changer le résultat d'un jour ne change pas le classement de ce jour-là
    last = data.matches["tournament_id"] == "w7"
    data.matches.loc[last, "result"] = 3 - data.matches.loc[last, "result"]
    data.matches.loc[last, ["games1", "games2"]] = data.matches.loc[last, ["games2", "games1"]].to_numpy()
    again = backtest.run(data, first="2026-12-21")
    assert len(again.days) == 1 and again.days["top1_rate"][0] == pytest.approx(bt.days["top1_rate"].iloc[-1])
    assert again.summary.set_index("strategy").loc["top1", "mean"] < 0.4


def test_backtest_without_enough_history_says_so():
    bt = backtest.run(weekly(3))
    assert bt.days.empty and bt.calibration()["days"] == 0 and "Pas assez" in backtest.report(bt)[0]


def test_calibration_fit_recovers_the_slope_and_the_drift():
    rng = np.random.default_rng(1)
    weeks, decks = 40, 25
    x = np.repeat(rng.uniform(0.44, 0.58, (weeks, decks)).ravel(), 2)  # deux jours par semaine et par deck
    truth = 0.5 + 0.5 * (x - 0.5) + np.repeat(rng.normal(0, 0.015, weeks * decks), 2)  # dérive de 1,5 pt d'une semaine à l'autre
    n = rng.integers(1, 1500, len(x))
    pairs = pd.DataFrame({"week": np.repeat(np.repeat(np.arange(weeks), decks), 2), "deck": np.repeat(np.tile(np.arange(decks), weeks), 2),
                          "rate": x, "wins": rng.binomial(n, truth), "n": n, "var": 0.0})
    slope, noise = backtest.fit_calibration(pairs)
    assert abs(slope - 0.5) < 0.06
    assert 0.011 < noise < 0.019


def test_deep_runs_do_not_bias_the_score():
    """Dans un tournoi à élimination, un deck qui gagne joue plus. Sur 50/50, la mesure doit rester à 50 %."""
    rng = np.random.default_rng(0)
    runs = rng.geometric(0.5, 40_000)  # manches jouées jusqu'à la première défaite
    wins = runs - 1
    assert wins.sum() / runs.sum() == pytest.approx(0.5, abs=0.01)  # somme des victoires / somme des manches
    assert (wins / runs)[runs >= 3].mean() > 0.6  # le seuil « assez de manches » aurait gonflé le résultat
