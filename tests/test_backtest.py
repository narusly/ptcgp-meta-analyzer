"""Backtest et calibration des taux affichés."""

import numpy as np
import pandas as pd
from synthetic import make_data

from ptcgp import backtest, stats


def weekly(weeks: int = 6, seed: int = 0) -> stats.Data:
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


def test_cuts_are_mondays_with_a_full_week_after():
    cuts = backtest.cuts(weekly())
    assert [c.strftime("%Y-%m-%d") for c, _ in cuts] == ["2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]
    assert all(c.weekday() == 0 for c, _ in cuts)


def test_backtest_picks_the_strong_deck_and_beats_chance():
    bt = backtest.run(weekly(), draws=300, min_lists=5)
    assert len(bt.weeks) == 4
    assert (bt.weeks["top1_deck"] == "A").all()
    s = bt.summary.set_index("strategy")
    assert s.loc["top1", "mean"] > s.loc["random", "mean"]
    cal = bt.calibration()
    assert cal["weeks"] == 4 and set(cal["strategies"]) == {"top1", "top5", "popular", "random"}
    assert (cal["slope"], cal["noise"]) == (1.0, 0.0)  # trop peu de couples semaine × deck : pas de correction
    assert any("Backtest" in line for line in backtest.report(bt))


def test_calibration_fit_recovers_the_slope():
    rng = np.random.default_rng(1)
    x = rng.uniform(0.44, 0.58, 400)
    n = np.full(400, 2000.0)
    truth = 0.5 + 0.5 * (x - 0.5) + rng.normal(0, 0.01, 400)  # dérive de 1 pt d'une semaine à l'autre
    pairs = pd.DataFrame({"win_rate": x, "wins": rng.binomial(2000, truth), "n": n, "var": 0.0})
    slope, noise = backtest.fit_calibration(pairs)
    assert abs(slope - 0.5) < 0.05
    assert 0.005 < noise < 0.015


def test_calibrate_shrinks_rates_keeps_the_order_and_finds_the_lead_group():
    data = make_data()
    model, _ = stats.fit(data)
    ranking, matchups = stats.evaluate_matchups(model, data, stats.legal_entries(data, None), min_lists=3, draws=2000)
    cal = stats.Calibration(slope=0.5, noise=0.01)
    out, m = stats.calibrate(ranking, matchups, cal)
    assert list(out["deck"]) == list(ranking["deck"])
    assert np.allclose(out["win_rate"] - 0.5, 0.5 * (ranking["win_rate"] - 0.5))
    assert np.allclose(out["model_rate"], ranking["win_rate"])
    assert abs(out["p_best"].sum() - 1) < 1e-9 and out.loc[0, "lead"]
    assert (out["high"] - out["low"]).min() > 0
    assert m.expected_draws.shape == matchups.expected_draws.shape
    raw, _ = stats.calibrate(ranking, matchups, None)
    assert np.allclose(raw["win_rate"], ranking["win_rate"])  # sans calibration, taux du modèle
