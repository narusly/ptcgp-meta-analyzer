"""L'interface Streamlit, exécutée sans navigateur sur le jeu de données synthétique."""

import json
from pathlib import Path

import pytest
from synthetic import make_data, with_event, with_format, write_processed

pytest.importorskip("streamlit")
import streamlit as st  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "src" / "ptcgp" / "app.py"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("PTCGP_PROCESSED", str(write_processed(with_format(make_data(tech=True)), tmp_path / "processed")))
    return AppTest.from_file(str(APP), default_timeout=120).run()


def table(at, column: str, nth: int = 0):
    """Le n-ième tableau de la page qui a cette colonne."""
    return [d.value for d in at.dataframe if column in d.value.columns][nth]


def shown(at) -> str:
    return "\n".join(m.value for m in at.markdown)


def test_the_page_opens_on_one_playable_deck(app):
    assert not app.exception
    assert app.title[0].value == "Quel deck jouer en classé ?"
    best = table(app, "Victoire attendue").iloc[0]["Deck"]
    assert app.subheader[0].value == best
    assert [m.label for m in app.metric] == ["Victoire attendue", "Énergie à choisir"]
    assert app.metric[1].value.split()[-1] in ("Psy", "Feu", "Eau")
    assert "Pokémon (2" in shown(app) and "**2×** Recherches Professorales :gray[P-A-007]" in shown(app)
    assert "Énergie : " in app.code[0].value and "×" in app.code[0].value  # liste à copier
    assert "Il gagne souvent contre" in shown(app) and "Il souffre contre" in shown(app)
    assert any("Nouvelle extension : Fusion Double (C1)" in i.value for i in app.info)
    assert any("Limitless" in c.value for c in app.caption)  # crédits sur la page


def test_another_deck_can_be_picked_and_the_tabs_follow(app):
    decks = app.radio(key="deck")
    assert len(decks.options) == 3 and decks.options[0].startswith("1. ")
    pick = next(o for o in decks.options if o.endswith("Deck B"))
    decks.set_value("b").run()
    assert not app.exception and pick
    assert app.subheader[0].value == "Deck B" and app.metric[1].value.endswith("Feu")
    duels = table(app, "Adversaire")
    assert list(duels["Adversaire"]) == ["Deck A", "Deck C"] and duels["Victoire"].is_monotonic_increasing
    others = table(app, "Joueurs (total)")
    assert others.iloc[0, 0] == "+1 Tech Plus, −1 Tech Moins"


def test_ranking_tab_marks_the_lead_group(app):
    ranking = table(app, "Victoire attendue")
    assert set(ranking["Deck"]) == {"Deck A", "Deck B", "Deck C"}
    assert ranking["Victoire attendue"].between(0, 100).all()
    assert ranking.iloc[0]["Tête"] == "●" and ranking.iloc[0]["Devant le n° 1"] == "–"


def test_reliability_tab_shows_the_backtest(tmp_path, monkeypatch):
    out = write_processed(with_format(make_data()), tmp_path / "processed")
    monkeypatch.setenv("PTCGP_PROCESSED", str(out))
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert any("Pas encore de backtest" in c.value for c in at.caption)
    before = table(at, "Victoire attendue")["Victoire attendue"]
    results = {"top1": {"mean": 0.532, "vs_average": 0.021, "se": 0.004, "games": 900}, "average": {"mean": 0.511, "vs_average": 0.0, "se": None, "games": 9000}}
    (out / "calibration.json").write_text(json.dumps({"slope": 0.5, "noise": 0.0, "skill": True, "days": 80, "first_day": "2026-09-21",
                                                      "last_day": "2026-12-20", "games": 56819, "strategies": results}), encoding="utf-8")
    st.cache_resource.clear()
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not at.exception
    note = at.table[0].value
    assert note.loc["le n° 1 de l'app", "Manches gagnées"] == "53,2 %" and note.loc["le n° 1 de l'app", "Écart à la moyenne"] == "+2,1 pt (± 0,4)"
    assert "21/09/2026" in shown(at) and "56 819 manches" in shown(at) and "multipliée par 0,50" in shown(at)
    assert table(at, "Victoire attendue")["Victoire attendue"].tolist() == pytest.approx((50 + (before - 50) / 2).tolist())


def test_old_published_tables_still_work(tmp_path, monkeypatch):
    """Juste après un changement de code, l'app lit encore les tables de la version précédente."""
    data = with_format(make_data())
    data.entries = data.entries.drop(columns="energy")
    out = write_processed(data, tmp_path / "processed")
    (out / "calibration.json").write_text('{"slope": 0.48, "noise": 0.02, "weeks": 9, "strategies": {"random": {"mean": 0.5}}}', encoding="utf-8")
    monkeypatch.setenv("PTCGP_PROCESSED", str(out))
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not at.exception and len(at.metric) == 2


def test_ranked_mode_with_a_single_set_filters_your_deck_only(app):
    app.sidebar.toggle[0].set_value(False).run()
    app.sidebar.multiselect[0].set_value(["C1"]).run()
    assert not app.exception
    decks = set(table(app, "Victoire attendue")["Deck"])
    assert "Deck A" not in decks and "Deck B" in decks  # Alpha n'existe qu'en B1
    app.sidebar.multiselect[0].set_value([]).run()
    assert not app.exception and any("Aucun deck" in w.value for w in app.warning)


def test_rules_mode_uses_the_format_and_its_permitted_cards(app):
    app.sidebar.radio[0].set_value("Règles pour tout le monde").run()
    assert not app.exception
    assert app.sidebar.selectbox[0].value == "C1"
    assert any("Fusion Double (C1) seule" in c.value for c in app.caption)
    cards = app.sidebar.multiselect[1]
    assert cards.value == ["PK_4"]  # la promo d'événement jouée dans ce format
    cards.set_value([]).run()  # retirer la carte : seules les listes C sans elle comptent
    assert not app.exception
    assert table(app, "Victoire attendue").set_index("Deck").loc["Deck C", "Listes"] == 9


def test_the_running_event_is_one_click_away(tmp_path, monkeypatch):
    monkeypatch.setenv("PTCGP_PROCESSED", str(write_processed(with_event(make_data()), tmp_path / "processed")))
    monkeypatch.setenv("PTCGP_NOW", "2027-01-02T12:00:00+00:00")
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not at.exception and at.title[0].value == "Quel deck jouer en classé ?"  # le classé reste l'accueil
    at.button(key="to_event").click().run()
    assert not at.exception and at.title[0].value == "Quel deck pour l'événement\u00a0?"
    assert at.sidebar.radio[0].value == "Événement en cours"
    assert any("du 01/01/2027 au 15/01/2027" in c.value for c in at.caption)
    assert any("1 tournoi aux règles proches et 1 tournois standard" in c.value for c in at.caption)
    assert any("Aucun tournoi ne s'est encore joué avec ces règles" in i.value for i in at.info)
    assert "**C2 · Océans d'Argent**" in shown(at) and "**Boutique** : Recherches Professorales" in shown(at) and "**Promos** : Delta-fr" in shown(at)
    assert set(table(at, "Victoire attendue")["Deck"]) == {"Bêta", "Gamma-fr"}  # Alpha n'est pas permis
    assert "1 tournoi aux règles proches (24 joueurs)" in shown(at)
    at.sidebar.multiselect[0].set_value([]).run()  # sans la promo : 3 listes Gamma en moins par tournoi
    assert not at.exception and table(at, "Victoire attendue").set_index("Deck").loc["Gamma-fr", "Listes"] == 18
    at.button(key="to_ranked").click().run()
    assert not at.exception and at.title[0].value == "Quel deck jouer en classé ?"


def test_a_finished_event_disappears(tmp_path, monkeypatch):
    monkeypatch.setenv("PTCGP_PROCESSED", str(write_processed(with_event(make_data()), tmp_path / "processed")))
    monkeypatch.setenv("PTCGP_NOW", "2027-01-15T07:00:00+00:00")
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not at.exception and not at.button
    assert at.sidebar.radio[0].options == ["Classé", "Règles pour tout le monde"]


def test_online_app_downloads_the_published_tables(tmp_path, monkeypatch):
    published = write_processed(with_format(make_data()), tmp_path / "branche-data" / "processed")
    monkeypatch.setenv("PTCGP_PROCESSED", str(tmp_path / "absent"))  # comme sur Streamlit Cloud
    monkeypatch.setenv("PTCGP_DATA_URL", published.as_uri())
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not at.exception and not at.error
    assert any("mise à jour chaque jour" in c.value for c in at.caption)


def test_online_app_reloads_only_when_the_published_version_changes(tmp_path, monkeypatch):
    from ptcgp import app as online

    published = write_processed(make_data(), tmp_path / "branche-data" / "processed")
    url = published.as_uri()
    without_stamp = online.remote_version.__wrapped__(url)  # branche ancienne : empreinte de tournaments.csv
    assert len(without_stamp) == 40
    (published / "version.txt").write_text("2026-12-19T12:00:00Z 42\n", encoding="utf-8")
    assert online.remote_version.__wrapped__(url) == "2026-12-19T12:00:00Z 42"

    online.known_versions.clear()
    monkeypatch.setattr(online, "remote_version", lambda _: "v1")
    assert online.published_version(url) == "v1"

    def offline(_):
        raise OSError("GitHub injoignable")

    monkeypatch.setattr(online, "remote_version", offline)
    assert online.published_version(url) == "v1"  # garde les tables déjà chargées
    online.known_versions.clear()
    with pytest.raises(OSError):
        online.published_version(url)  # rien de chargé : l'erreur remonte
