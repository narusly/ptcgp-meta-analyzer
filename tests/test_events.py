from dataclasses import replace
from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from synthetic import make_data, with_event

from ptcgp import events, model, stats

EVENT = events.EVENTS[0]
DURING = datetime.fromisoformat("2027-01-02T12:00:00+00:00")


@pytest.fixture(scope="module")
def data():
    return with_event(make_data())


def same_rules(data, players: int):
    """Le tournoi « C1 seule » devient un tournoi C1 + C2 de ``players`` joueurs du deck Bêta."""
    formats = data.formats.assign(sets="C1|C2")
    rows = data.entries[(data.entries["tournament_id"] == "t2") & (data.entries["deck"] == "beta@c1")].iloc[[0] * players]
    rows = rows.assign(player=[f"x{i}" for i in range(players)])
    return replace(data, formats=formats, entries=pd.concat([data.entries[data.entries["tournament_id"] != "t2"], rows], ignore_index=True))


def test_pool_is_the_sets_the_shop_trainers_and_the_listed_promos(data):
    assert events.extra_cards(EVENT, data.prints) == ["PK_4"]  # PROMO-C n° 2 ; le n° 12 (PK_1) n'est pas permis
    ok = events.event_pool(EVENT, data.prints).available(data.cards)
    assert ok[["PK_2", "PK_3", "PK_4", "TR_7", "TR_8"]].all() and not ok["PK_1"]
    assert not events.event_pool(EVENT, data.prints, removed={"PK_4"}).available(data.cards)["PK_4"]


def test_event_is_offered_only_while_it_runs_and_with_the_data_to_answer(data):
    assert events.current_event(data, DURING) is EVENT
    for moment in ("2027-01-01T05:59:00+00:00", "2027-01-15T06:00:00+00:00"):
        assert events.current_event(data, datetime.fromisoformat(moment)) is None
    assert events.current_event(replace(data, sets=data.sets[data.sets["set"] != "C2"]), DURING) is None
    assert events.current_event(replace(data, formats=data.formats.iloc[:0]), DURING) is None


def test_close_formats_have_a_smaller_or_equal_pool_and_no_other_rule(data):
    row = data.formats.iloc[0].to_dict()
    formats = pd.DataFrame([row, {**row, "format_id": "pareil", "sets": "C1|C2"}, {**row, "format_id": "plus-large", "sets": "B1|C1"},
                            {**row, "format_id": "sans-ex", "no_ex": True}, {**row, "format_id": "unique", "singleton": True},
                            {**row, "format_id": "tout", "sets": np.nan}])
    assert events.close_formats(replace(data, formats=formats), EVENT) == (["pareil"], ["C1"])


def test_permitted_decks_look_at_the_pokemon_of_their_name(data):
    decks = pd.Index(["beta@c1", "alpha@b1", "beta@c1+gamma@c1", "alpha@b1+beta@c1", "delta@p-c", "inconnu@c1"])
    assert events.permitted_decks(decks, data.cards.assign(sets=data.cards["sets"].replace("PROMO-B", "PROMO-C")),
                                  events.event_pool(EVENT, data.prints)).tolist() == [True, False, True, False, True, False]


def test_without_a_tournament_under_these_rules_opponents_are_an_estimate(data):
    a = events.analyze_event(data, EVENT)
    assert not a.exact and list(a.close["tournament_id"]) == ["t2"] and len(a.data.tournaments) == 2
    assert set(a.ranking["deck"]) == {"beta@c1", "gamma@c1"}
    share = dict(zip(a.model.decks, a.model.share))
    assert share["alpha@b1"] == 0 and share["beta@c1"] == pytest.approx(0.5)
    assert a.model.players.sum() == pytest.approx(events.GUESS)
    assert a.ranking["deck"].iloc[0] == "beta@c1"  # B bat C
    best = stats.recommended_list(a.lists("beta@c1"))
    assert a.cards(best["signature"])["available"].all()


def test_tournaments_under_the_same_rules_give_the_real_popularity(data):
    few, many = (events.analyze_event(same_rules(data, n), EVENT) for n in (20, 60))
    assert not few.exact and many.exact
    assert dict(zip(many.model.decks, many.model.share))["beta@c1"] == pytest.approx(1.0)
    assert many.model.players.sum() == 60


def test_lasting_games_do_not_fade(data):
    g = model.prepare(data.tournaments, data.entries, data.matches, data.cards)
    now, i, j = g.day.max() + 400, g.decks.get_loc("beta@c1"), g.decks.get_loc("gamma@c1")
    popularity = np.ones(len(g.decks))
    params = replace(events.EVENT_PARAMS, lookback=1000.0)
    edge = {k: m.logit[m.local[i], m.local[j]] for k, m in (
        ("oubli", model.fit(g, now, params, popularity=popularity)),
        ("plein", model.fit(g, now, params, popularity=popularity, lasting=np.ones(len(g.day), bool))))}
    assert edge["plein"] > 3 * edge["oubli"] > 0
