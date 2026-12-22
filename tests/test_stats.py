import numpy as np
import pandas as pd
import pytest
from synthetic import make_data, with_format

from ptcgp import stats
from ptcgp.formats import Pool

# --------------------------------------------------------------------------- classement


def ranked(data, **kwargs):
    return stats.analyze(data, event_promos=True, draws=1000, **kwargs)


def test_ranking_is_the_average_of_the_duels_against_the_current_meta():
    res = ranked(make_data())
    r, m, share = res.ranking, res.matchups, res.meta["share"].to_numpy()
    assert set(r["deck"]) == {"A", "B", "C"} and r["win_rate"].is_monotonic_decreasing
    for row in r.itertuples():
        assert m.mean.loc[row.deck].to_numpy() @ share == pytest.approx(row.win_rate)
        assert row.low <= row.win_rate <= row.high
        assert (m.low.loc[row.deck] <= m.mean.loc[row.deck] + 1e-9).all() and (m.mean.loc[row.deck] <= m.high.loc[row.deck] + 1e-9).all()
    assert r["p_best"].sum() == pytest.approx(1.0)
    assert r.loc[0, "lead"] and r.loc[0, "p_ahead"] == 0


def test_a_deck_needs_enough_recent_playable_lists():
    assert ranked(make_data(players_per_deck=7)).ranking.empty  # 7 listes : pas assez pour conseiller
    assert len(ranked(make_data(players_per_deck=7), min_lists=5).ranking) == 3
    data = make_data()
    later = pd.DataFrame({"tournament_id": ["t9"], "date": ["2026-12-15T10:00:00.000Z"], "records_ok": [1.0]})  # 44 jours après
    data.tournaments = pd.concat([data.tournaments, later], ignore_index=True)
    data.entries = pd.concat([data.entries, data.entries.query("deck == 'A'").assign(tournament_id="t9")], ignore_index=True)
    data.deck_cards = pd.concat([data.deck_cards, data.deck_cards[data.deck_cards["player"].str.startswith("A")].assign(tournament_id="t9")], ignore_index=True)
    assert list(ranked(data).ranking["deck"]) == ["A"]  # B et C n'ont plus été joués depuis six semaines


def test_filter_only_touches_your_own_deck():
    data = make_data()
    res = stats.analyze(data, sets={"C1"}, draws=200)
    assert set(res.ranking["deck"]) == {"B", "C"}  # Alpha n'existe qu'en B1
    assert set(res.model.decks) == {"autres", "A", "B", "C"}  # mais les adversaires le jouent toujours
    assert list(stats.matchup_table(res, "B")["opp"]) == ["A", "C"]  # du pire au meilleur


def test_meta_names_two_versions_of_a_deck_by_their_sets():
    data = make_data()
    data.entries["deck"] = data.entries["deck"].map({"A": "x@b1", "B": "x@c1", "C": "C"})
    data.entries["deck_name"] = data.entries["deck_name_fr"] = data.entries["deck"].map({"x@b1": "X", "x@c1": "X", "C": "C"})
    res = ranked(data)
    assert set(res.meta["name_fr"]) == {"Autres decks", "X (B1)", "X (C1)", "C"}
    assert res.meta["players"].sum() == 36


def test_calibrate_shrinks_rates_keeps_the_order_and_finds_the_lead_group():
    res = ranked(make_data())
    out, m = stats.calibrate(res.ranking, res.matchups, stats.Calibration(slope=0.5, noise=0.01))
    assert list(out["deck"]) == list(res.ranking["deck"])
    assert np.allclose(out["win_rate"] - 0.5, 0.5 * (res.ranking["win_rate"] - 0.5))
    assert np.allclose(out["model_rate"], res.ranking["win_rate"])
    assert abs(out["p_best"].sum() - 1) < 1e-9 and out.loc[0, "lead"]
    assert m.draws.shape == res.matchups.draws.shape
    raw, _ = stats.calibrate(res.ranking, res.matchups, None)
    assert np.allclose(raw["win_rate"], res.ranking["win_rate"])  # sans calibration, taux du modèle


# --------------------------------------------------------------------------- réserve de son deck


def test_legal_entries_with_and_without_tolerance():
    data = make_data()
    allowed = {"C1", "PROMO-A"}  # Alpha (deck A) n'existe qu'en B1, Delta (3 listes C) qu'en PROMO-B
    strict = stats.legal_entries(data, allowed)
    by_deck = data.entries.assign(legal=strict).groupby("deck")["legal"].all()
    assert by_deck.to_dict() == {"A": False, "B": True, "C": False}
    assert stats.legal_entries(data, allowed, max_missing=2).all()
    assert stats.missing_copies(data, allowed).groupby(data.entries["deck"]).max().to_dict() == {"A": 2, "B": 0, "C": 1}


def test_user_pool_keeps_shop_trainers_and_drops_event_promos_by_default():
    data = make_data()
    ok = stats.user_pool(data, {"C1"}).available(data.cards)
    assert ok["TR_7"] and ok["PK_2"]  # dresseur de boutique, carte de C1
    assert not ok["PK_4"] and not ok["PK_1"]  # promo d'événement, carte de B1
    assert stats.user_pool(data, {"C1"}, event_promos=True).available(data.cards)["PK_4"]
    assert not stats.user_pool(data).available(data.cards)["PK_4"]  # toutes les extensions, sans promos d'événement
    assert stats.user_pool(data, None, event_promos=True) is None  # aucune restriction


# --------------------------------------------------------------------------- formats et extensions


def test_select_keeps_only_the_requested_format():
    data = with_format(make_data())
    assert list(stats.select(data).tournaments["tournament_id"]) == ["t1"]
    assert list(stats.select(data, format_id="C1").tournaments["tournament_id"]) == ["t2"]
    assert stats.params_for("C1").half_life > stats.params_for("standard").half_life  # règles fixes : on oublie moins vite


def test_rules_mode_ranks_the_format_and_filters_only_your_deck():
    data = with_format(make_data())
    res = stats.analyze(data, format_id="C1", draws=200)
    assert set(res.ranking["deck"]) == {"B", "C"}  # Alpha (B1) n'est pas dans la réserve du format
    assert set(res.data.tournaments["tournament_id"]) == {"t2"}
    # Retirer la promo permise en plus : les 3 listes C qui la jouent ne comptent plus pour ton deck
    res2 = stats.analyze(data, format_id="C1", draws=200, pool=stats.rules_pool(data, "C1", removed={"PK_4"}))
    assert res2.ranking.set_index("deck").loc["C", "lists"] == 9
    assert set(res2.model.decks) == set(res.model.decks)  # la méta adverse ne change pas


def test_a_brand_new_expansion_is_announced_for_two_weeks():
    data = make_data()  # tournoi du 1er novembre, C1 sortie le 29 octobre
    data.cards["name_fr"] = data.cards["name"]
    fresh = stats.new_set(data)
    assert (fresh.code, fresh.name, fresh.days, fresh.tournaments, fresh.players) == ("C1", "Fusion Double", 3, 1, 36)
    assert fresh.share == pytest.approx(1 / 3)  # seul le deck B joue une carte inédite de C1
    data.tournaments.loc[:, "date"] = "2026-11-20T10:00:00.000Z"
    assert stats.new_set(data) is None


# --------------------------------------------------------------------------- liste conseillée


def test_recommended_list_is_the_most_played_with_its_energy():
    res = ranked(make_data(tech=True))
    lists = res.lists("B")
    assert list(lists["players"]) == [8, 4]
    best = stats.recommended_list(lists)
    assert ("TR_9", 1) in best["signature"] and best["recent"] == 8 and best["last"] == "2026-11-01"
    assert stats.list_difference(lists["signature"][1], best["signature"]) == {"TR_8": 1, "TR_9": -1}
    cards = res.cards(best["signature"])
    assert stats.energy_types(best["energy"], cards) == ["Feu"]  # rien d'indiqué : le type du Pokémon
    assert stats.energy_types(stats.recommended_list(res.lists("C"))["energy"]) == ["Eau", "Feu"]
    assert stats.recommended_list(res.lists("inconnu")) is None


def test_recent_lists_win_over_old_favourites_if_enough_players_use_them():
    lists = pd.DataFrame({"signature": ["neuve", "récente", "ancienne"], "players": [2, 6, 90], "recent": [2, 6, 0], "weight": [2.0, 1.8, 0.0]})
    assert stats.recommended_list(lists)["signature"] == "récente"  # 2 joueurs : pas encore assez éprouvée
    assert stats.recommended_list(lists.iloc[[0, 2]])["signature"] == "neuve"  # à défaut, la plus jouée ces derniers jours


def test_list_cards_merges_alternate_prints_and_flags_missing_cards():
    data = make_data()
    lists = stats.deck_lists(data, stats.legal_entries(data, None), "A")
    assert list(lists["players"]) == [12]  # la liste à 1 + 1 versions est la même que les autres
    table = stats.list_cards(data, lists["signature"][0], allowed={"C1", "PROMO-A"})
    rows = table.set_index("name")
    assert rows.loc["Alpha", "count"] == 2 and not rows.loc["Alpha", "available"]
    assert rows.loc["Alpha", "print"] == "B1-010"  # version la moins rare
    assert rows.loc["Professor's Research", "available"]
    assert rows.loc["Professor's Research", "name_fr"] == "Recherches Professorales"
    assert table["category"][0] == "pokemon"


def test_list_cards_prefers_the_shop_version_of_shop_trainers():
    data = make_data()
    data.prints = pd.concat([data.prints, pd.DataFrame({"card_id": ["TR_7"], "set": ["C1"], "number": [99], "rarity": ["C"]})], ignore_index=True)
    data.cards.loc[data.cards["card_id"] == "TR_7", "sets"] = "PROMO-A|C1"
    pool = Pool(sets=frozenset({"C1"}), always=frozenset({"TR_7"}))
    assert stats.list_cards(data, (("PK_2", 2), ("TR_7", 2)), pool).set_index("name").loc["Professor's Research", "print"] == "P-A-007"


def test_list_text_lists_all_cards_with_versions():
    cards = pd.DataFrame({"count": [2, 1, 2], "name_fr": ["Mentali", "Tylton", "Poké Ball"], "category": ["pokemon", "pokemon", "item"],
                          "print": ["B3a-020", "B1-196", "P-A-005"], "available": [True, True, False]})
    text = stats.list_text("Deck", cards, ["Psy"])
    assert text.startswith("Deck : 5 cartes") and "2× Mentali (B3a-020)" in text and "Dresseurs (2)" in text
    assert text.endswith("Énergie : Psy")
    assert "← hors de ta réserve" in text
