"""L'interface Streamlit, exécutée sans navigateur sur le jeu de données synthétique."""

from pathlib import Path

import pytest
from synthetic import make_data, with_format, write_processed

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "src" / "ptcgp" / "app.py"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("PTCGP_PROCESSED", str(write_processed(with_format(make_data()), tmp_path / "processed")))
    at = AppTest.from_file(str(APP), default_timeout=120)
    at.run()
    at.sidebar.expander[0]  # réglages avancés présents
    at.sidebar.slider[1].set_value(3).run()  # 3 listes jouables suffisent sur ce petit jeu
    return at


def table(at, column: str, nth: int = 0):
    """Le n-ième tableau de la page qui a cette colonne."""
    return [d.value for d in at.dataframe if column in d.value.columns][nth]


def test_ranked_mode_shows_the_recommended_deck_ranking_matchups_and_lists(app):
    assert not app.exception
    assert [s.value for s in app.subheader] == ["Groupe de tête", "Classement", "Détail d'un deck"]
    ranking = table(app, "Listes jouables")
    assert set(ranking["Deck"]) == {"Deck A", "Deck B", "Deck C"}
    assert ranking["Victoire attendue"].between(0, 100).all()
    top_list = table(app, "Carte")  # liste complète du deck recommandé, en haut de page
    assert "Recherches Professorales" in set(top_list["Carte"]) and top_list["Nb"].sum() == 4
    assert any("cartes" in c.value and "×" in c.value for c in app.code)  # liste à copier
    assert len(table(app, "Adversaire")) == 2  # matchups contre les deux autres decks
    labels = [t.label for t in app.tabs]
    assert labels[0] == "Liste conseillée" and labels[1] in ("Meilleure estimée", "La plus jouée") and labels[2] == "Effet des cartes"
    assert any("Limitless" in c.value for c in app.caption)  # crédits sur la page


def test_lead_group_lets_you_pick_which_deck_list_to_show(app):
    ranking = table(app, "Listes jouables")
    lead = ranking[ranking["Tête"] == "●"]
    assert len(lead) >= 1 and ranking.iloc[0]["Tête"] == "●" and ranking.iloc[0]["Devant le n° 1"] == "–"
    picker = [s for s in app.selectbox if s.label == "Deck à afficher"]
    if len(lead) > 1:  # sur ce jeu « pierre-feuille-ciseaux », les trois decks se valent
        last = picker[0].options[-1]  # libellé affiché, « Deck A » ; la valeur est la clé du deck, « a »
        picker[0].set_value(last.split()[-1].lower()).run()
        assert not app.exception
        assert any(m.value == f"#### {last}" for m in app.markdown)
    else:
        assert not picker


def test_backtest_note_appears_with_a_calibration(tmp_path, monkeypatch):
    out = write_processed(with_format(make_data()), tmp_path / "processed")
    (out / "calibration.json").write_text(
        '{"slope": 0.5, "noise": 0.01, "skill": true, "weeks": 9, "first_cut": "2026-09-07", "last_cut": "2026-11-30", '
        '"top1_predicted": 0.57, "top1_realized": 0.532, "strategies": {"top1": {"mean": 0.532, "vs_random": 0.028, "se": 0.009, '
        '"weeks": 8, "beats_random": 7}, "random": {"mean": 0.503, "vs_random": 0.0, "se": 0.0, "weeks": 9, "beats_random": 0}}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("PTCGP_PROCESSED", str(out))
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    at.sidebar.slider[1].set_value(3).run()
    assert not at.exception
    note = table(at, "Si tu avais pris…")
    assert note.iloc[0]["Taux réel la semaine suivante"] == "53,2 %" and note.iloc[0]["Mieux qu'un deck au hasard"] == "7 semaines sur 8"
    ranking = table(at, "Listes jouables")
    assert ranking["Victoire attendue"].between(40, 60).all()  # avance divisée par deux


def test_ranked_mode_with_a_single_set_filters_your_deck_only(app):
    app.sidebar.toggle[0].set_value(False).run()
    app.sidebar.multiselect[0].set_value(["C1"]).run()
    assert not app.exception
    decks = set(table(app, "Listes jouables")["Deck"])
    assert "Deck A" not in decks and "Deck B" in decks  # Alpha n'existe qu'en B1


def test_rules_mode_uses_the_format_and_its_permitted_cards(app):
    app.sidebar.radio[0].set_value("Règles pour tout le monde").run()
    assert not app.exception
    assert app.sidebar.selectbox[0].value == "C1"
    assert any("Fusion Double (C1) seule" in c.value for c in app.caption)
    cards = app.sidebar.multiselect[1]
    assert cards.value == ["PK_4"]  # la promo d'événement jouée dans ce format
    cards.set_value([]).run()  # retirer la carte : seules les listes C sans elle comptent
    assert not app.exception
    ranking = table(app, "Listes jouables").set_index("Deck")
    assert ranking.loc["Deck C", "Listes jouables"] == 9


def test_online_app_downloads_the_published_tables(tmp_path, monkeypatch):
    published = write_processed(with_format(make_data()), tmp_path / "branche-data" / "processed")
    monkeypatch.setenv("PTCGP_PROCESSED", str(tmp_path / "absent"))  # comme sur Streamlit Cloud
    monkeypatch.setenv("PTCGP_DATA_URL", published.as_uri())
    at = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not at.exception and not at.error
    assert any("mise à jour chaque semaine" in c.value for c in at.caption)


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
