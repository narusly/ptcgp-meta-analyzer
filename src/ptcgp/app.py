"""Interface Streamlit, en local : ``python -m ptcgp app`` (ou ``streamlit run src/ptcgp/app.py``).

En haut de page, la réponse : le deck conseillé, ses 20 cartes en français, son énergie, et contre
quels decks il gagne ou perd. Les statistiques sont plus bas, dans des onglets.

Trois modes (panneau de gauche) :

- **Classé** : la vraie méta des tournois standard ; les extensions et promos cochées ne s'appliquent
  qu'à ton deck.
- **Règles pour tout le monde** : un format détecté dans les tournois CUSTOM et NOEX (Fusion Double
  seule, A1 à A3b…), dont les tournois donnent la méta. Retirer des extensions ou des cartes ne touche
  que ton deck.
- **Événement en cours** : proposé seulement pendant un événement à cartes restreintes connu de
  events.py ; un bouton en haut de page y mène.
"""

from __future__ import annotations

import hashlib
import math
import os
import tempfile
from datetime import date, datetime
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from ptcgp import events, stats
from ptcgp.config import DATA_URL, OPTIONAL_FILES, PROCESSED, PROCESSED_FILES, VERSION_FILE
from ptcgp.formats import STANDARD, main_sets
from ptcgp.http import HttpClient

SERIES = {"light": "#2a78d6", "dark": "#3987e5"}
MUTED = {"light": "#8c8b86", "dark": "#7d7c76"}
CLASSE, EVENEMENT, REGLES = "Classé", "Événement en cours", "Règles pour tout le monde"
ENERGY_ICON = {"Plante": "🌿", "Feu": "🔥", "Eau": "💧", "Électrique": "⚡", "Psy": "🔮", "Combat": "👊", "Obscurité": "🌑", "Métal": "⚙️"}
CHOICES = 3  # decks proposés en haut de page
COMMON = 0.015  # « contre les decks que tu croiseras souvent » : au moins 1,5 % des joueurs
CREDITS = (
    "Données de tournois : [Limitless TCG](https://play.limitlesstcg.com). Cartes : "
    "[flibustier/pokemon-tcg-pocket-database](https://github.com/flibustier/pokemon-tcg-pocket-database) (MIT), "
    "noms français : [Poképédia](https://www.pokepedia.fr) (CC BY-NC-SA 3.0) et [TCGdex](https://tcgdex.dev). "
    "Projet non officiel, sans lien avec The Pokémon Company, "
    "Creatures, GAME FREAK ou DeNA."
)


# --------------------------------------------------------------------------- calculs mis en cache


def today() -> datetime | None:
    """Maintenant, ou la date imposée par PTCGP_NOW (tests)."""
    fixed = os.environ.get("PTCGP_NOW")
    return datetime.fromisoformat(fixed) if fixed else None


def data_path() -> str:
    return os.environ.get("PTCGP_PROCESSED", str(PROCESSED))


def fetch_processed(url: str, dest: Path) -> Path:
    """Télécharge les tables publiées (branche « data ») dans ``dest``. Les fichiers facultatifs
    (calibration, résumé du niveau des joueurs) peuvent manquer sur une branche plus ancienne."""
    dest.mkdir(parents=True, exist_ok=True)
    client = HttpClient(max_retries=3)
    for name in PROCESSED_FILES:
        (dest / name).write_bytes(client.get_bytes(f"{url}/{name}"))
    once = HttpClient(max_retries=1, log=lambda _: None, sleep=lambda _: None)  # un seul essai, sans attente
    for name in OPTIONAL_FILES:
        try:
            (dest / name).write_bytes(once.get_bytes(f"{url}/{name}"))
        except Exception:  # absent de la branche : l'app s'en passe
            pass
    return dest


@st.cache_data(ttl=600, show_spinner=False)
def remote_version(url: str) -> str:
    """Empreinte de la publication, relue au plus toutes les 10 minutes : version.txt (écrit par la GitHub
    Action à chaque publication), ou à défaut le contenu de tournaments.csv (branche plus ancienne)."""
    once = HttpClient(max_retries=1, log=lambda _: None, sleep=lambda _: None)
    try:
        return once.get_bytes(f"{url}/{VERSION_FILE}").decode().strip()
    except Exception:
        return hashlib.sha1(HttpClient(max_retries=3).get_bytes(f"{url}/tournaments.csv")).hexdigest()


@st.cache_resource
def known_versions() -> dict[str, str]:
    return {}


def published_version(url: str) -> str:
    """Comme remote_version, mais si GitHub ne répond pas, l'app garde les tables déjà chargées."""
    known = known_versions()
    try:
        known[url] = remote_version(url)
    except Exception:
        if url not in known:
            raise
    return known[url]


@st.cache_resource(max_entries=1, show_spinner="Téléchargement des données…")
def remote_data(url: str, version: str) -> str:
    """Tables de la branche « data » (app en ligne), retéléchargées seulement quand la publication change :
    une mise à jour apparaît en 10 minutes, sans redémarrer l'app, et le classement n'est recalculé qu'alors."""
    return str(fetch_processed(url, Path(tempfile.mkdtemp(prefix="ptcgp-"))))


@st.cache_resource(max_entries=2, show_spinner="Chargement des données…")
def load_data(path: str) -> stats.Data:
    return stats.load(Path(path))


@st.cache_resource(max_entries=6, show_spinner="Calcul du meilleur deck…")
def run(
    path: str,
    format_id: str,
    sets: tuple[str, ...] | None,
    event_promos: bool,
    removed: tuple[str, ...],
    tolerance: int,
) -> stats.Analysis:
    data = load_data(path)
    event = next((e for e in events.EVENTS if e.event_id == format_id), None)
    if event is not None:
        return events.analyze_event(data, event, removed=set(removed), max_missing=tolerance)
    pool = None
    if format_id != STANDARD:
        pool = stats.rules_pool(data, format_id, sets=set(sets) if sets is not None else None, removed=set(removed))
    return stats.analyze(
        data, sets=set(sets) if sets is not None else None, event_promos=event_promos, max_missing=tolerance, format_id=format_id, pool=pool
    )


# --------------------------------------------------------------------------- mise en forme


def theme() -> str:
    kind = getattr(getattr(st.context, "theme", None), "type", None)
    return kind if kind in SERIES else "light"


def pct(x: float, digits: int = 1) -> str:
    return f"{x * 100:.{digits}f} %".replace(".", ",")


def set_label(sets: pd.DataFrame) -> dict[str, str]:
    names = sets["name_fr"].where(sets["name_fr"].fillna("") != "", sets["name"])
    return {s: f"{s} · {n}" for s, n in zip(sets["set"], names)}


def card_names(data: stats.Data) -> dict[str, str]:
    cards = data.cards
    french = cards["name_fr"].fillna(cards["name"]) if "name_fr" in cards else cards["name"]
    return dict(zip(cards["card_id"], french))


def ranking_chart(ranking: pd.DataFrame, top: int) -> alt.Chart:
    """Taux de victoire attendu de chaque deck, avec son intervalle à 90 % (une seule série) ; point
    plein pour le groupe de tête, creux pour les autres."""
    mode = theme()
    df = ranking.head(top).assign(
        win=lambda d: d["win_rate"] * 100,
        lo=lambda d: d["low"] * 100,
        hi=lambda d: d["high"] * 100,
        interval=lambda d: [f"{pct(r.low)} – {pct(r.high)}" for r in d.itertuples()],
        best=lambda d: d["p_best"].map(lambda x: pct(x, 0)),
        front=lambda d: [ahead(r) for _, r in d.iterrows()],
        popularity=lambda d: d["share"].map(pct),
        label=lambda d: [f"{i}. {n}" for i, n in enumerate(d["name_fr"], 1)],
    )
    order = list(df["label"])
    y = alt.Y("label:N", sort=order, title=None, axis=alt.Axis(labelLimit=260))
    tooltip = [
        alt.Tooltip("name_fr:N", title="Deck"),
        alt.Tooltip("win:Q", title="Victoire attendue (%)", format=".1f"),
        alt.Tooltip("interval:N", title="Intervalle à 90 %"),
        alt.Tooltip("front:N", title="Devant le n° 1"),
        alt.Tooltip("best:N", title="P(meilleur)"),
        alt.Tooltip("popularity:N", title="Popularité"),
    ]
    scale = alt.Scale(domain=[math.floor(min(df["lo"].min(), 50)) - 1, math.ceil(df["hi"].max()) + 1], nice=False, zero=False)
    axis = alt.Axis(tickMinStep=1, format="d")
    x = alt.X("win:Q", title="Victoire attendue par manche (%)", scale=scale, axis=axis)
    rules = alt.Chart(df).mark_rule(strokeWidth=2, color=SERIES[mode]).encode(x=alt.X("lo:Q", scale=scale, axis=axis), x2="hi:Q", y=y, tooltip=tooltip)
    lead = alt.Chart(df[df["lead"]]).mark_circle(size=90, color=SERIES[mode], opacity=1).encode(x=x, y=y, tooltip=tooltip)
    rest = alt.Chart(df[~df["lead"]]).mark_point(size=80, filled=True, fill=theme_background(mode), stroke=SERIES[mode], strokeWidth=2, opacity=1).encode(
        x=x, y=y, tooltip=tooltip
    )
    # Cible de survol plus large que le point
    hits = alt.Chart(df).mark_bar(opacity=0, height=18).encode(x=alt.X("lo:Q", scale=scale, axis=axis), x2="hi:Q", y=y, tooltip=tooltip)
    half = alt.Chart(pd.DataFrame({"v": [50]})).mark_rule(strokeDash=[4, 4], strokeWidth=1, color=MUTED[mode]).encode(x="v:Q")
    return (half + rules + hits + rest + lead).properties(height=max(160, 28 * len(df)))


def theme_background(mode: str) -> str:
    """Fond de la page (remplissage des points creux, pour masquer le trait de l'intervalle)."""
    return {"light": "#ffffff", "dark": "#0e1117"}[mode]


# --------------------------------------------------------------------------- réglages


def removable_cards(data: stats.Data, card_ids: list[str], key: str, help: str) -> tuple[str, ...]:
    """Liste des cartes permises en plus des extensions ; renvoie celles que le joueur décoche."""
    names, sets_of = card_names(data), dict(zip(data.cards["card_id"], data.cards["sets"]))
    kept = st.sidebar.multiselect(
        "Cartes permises en plus", card_ids, default=card_ids, key=key, help=help,
        format_func=lambda c: f"{names.get(c, c)} ({sets_of.get(c, '').replace('PROMO-', 'P-').replace('|', ', ')})",
    )
    return tuple(sorted(set(card_ids) - set(kept)))


def sidebar(data: stats.Data, event: events.Event | None = None) -> dict:
    """Panneau de gauche (replié au départ) ; renvoie les paramètres du calcul."""
    st.sidebar.header("Réglages")
    modes = {CLASSE: "Toutes les extensions, vraie méta", REGLES: "Formats de tournoi : mêmes règles pour tous"}
    if event is not None:
        modes = {CLASSE: modes[CLASSE], EVENEMENT: event.label, REGLES: modes[REGLES]}
    if st.session_state.get("mode") not in modes:  # premier affichage, ou événement qui vient de finir
        st.session_state["mode"] = CLASSE
    mode = st.sidebar.radio(
        "Mode",
        list(modes),
        captions=list(modes.values()),
        key="mode",
        disabled=data.formats.empty,
        help=None if not data.formats.empty else "Aucun format spécial détecté dans les données.",
    )
    labels = set_label(data.sets)
    params: dict = {"mode": mode, "event_promos": False, "removed": ()}

    if mode == CLASSE:
        params["format_id"] = STANDARD
        if st.sidebar.toggle("Toutes les extensions", value=True, help="Décoche pour ne garder que les extensions que tu possèdes."):
            params["sets"] = None
        else:
            latest = stats.latest_expansion(data.sets)["set"]
            params["sets"] = tuple(
                st.sidebar.multiselect("Extensions de ton deck", list(main_sets(data.sets)["set"]), default=[latest], format_func=labels.get)
            )
        params["event_promos"] = st.sidebar.checkbox(
            "Promos d'événement",
            value=False,
            help="Les dresseurs de boutique (Poké Ball, Recherches Professorales, Vitesse +…) sont toujours permis. "
            "Coche si tu as les promos gagnées lors d'événements passés.",
        )
    elif mode == EVENEMENT:
        params.update(format_id=event.event_id, sets=None)
        params["removed"] = removable_cards(data, events.extra_cards(event, data.prints), f"cards_{event.event_id}",
                                            "Promos permises dans l'événement. Retire celles que tu n'as pas.")
    else:
        info = data.formats.set_index("format_id")
        plural = lambda n, word: f"{n} {word}{'s' if n > 1 else ''}"
        fid = st.sidebar.selectbox(
            "Format",
            list(info.index),
            format_func=lambda f: f"{info.loc[f, 'label']} ({plural(info.loc[f, 'tournaments'], 'tournoi')}, {info.loc[f, 'players']} joueurs)",
        )
        params["format_id"] = fid
        row = info.loc[fid]
        fmt_sets = row["sets"].split("|") if isinstance(row["sets"], str) and row["sets"] else list(main_sets(data.sets)["set"])
        chosen = st.sidebar.multiselect(
            "Extensions de ton deck", fmt_sets, default=fmt_sets, format_func=labels.get, key=f"sets_{fid}",
            help="Celles du format. En retirer une ne touche que ton deck : les adversaires gardent la méta du format.",
        )
        params["sets"] = tuple(chosen) if set(chosen) != set(fmt_sets) else None
        extra = data.format_cards[data.format_cards["format_id"] == fid]
        if len(extra):
            params["removed"] = removable_cards(data, list(extra["card_id"]), f"cards_{fid}",
                                                "Cartes jouées dans ces tournois hors des extensions du format. Retire celles que tu n'as pas.")
        else:
            st.sidebar.caption("Pas d'autre carte permise : seuls les dresseurs de boutique s'ajoutent aux extensions.")
        rules = [r for r, on in (("aucun ex", row["no_ex"]), ("1 exemplaire par carte", row.get("singleton", False))) if on]
        if rules:
            st.sidebar.caption("Règle observée dans les listes : " + ", ".join(rules) + ".")

    params["tolerance"] = st.sidebar.slider(
        "Cartes manquantes acceptées par liste", 0, 6, 0,
        help="Garde les listes auxquelles il manque quelques cartes, signalées « à trouver ou remplacer ». "
        "Le taux affiché reste celui de la liste d'origine.",
    )
    return params


# --------------------------------------------------------------------------- le deck conseillé


def energy_label(types: list[str]) -> str:
    return " + ".join(f"{ENERGY_ICON.get(t, '')} {t}".strip() for t in types) or "–"


def show_cards(cards: pd.DataFrame) -> None:
    """Les cartes en deux colonnes : exemplaires, nom français, version à chercher en jeu."""
    left, right = st.columns(2)
    for col, title, part in ((left, "Pokémon", cards[cards["category"] == "pokemon"]), (right, "Dresseurs", cards[cards["category"] != "pokemon"])):
        lines = [f"**{title} ({int(part['count'].sum())})**", ""]
        for r in part.itertuples():
            lines.append(f"- **{r.count}×** {r.name_fr} :gray[{r.print}]" + ("" if r.available else " :orange[à trouver ou remplacer]"))
        col.markdown("\n".join(lines))


def show_duels(res: stats.Analysis, deck: str) -> None:
    """Les duels les plus favorables et les plus durs, parmi les decks que l'on croise souvent."""
    m = stats.matchup_table(res, deck, min_share=COMMON)
    if m.empty:
        return
    good, bad = m[m["win"] > 0.5].iloc[::-1].head(4), m[m["win"] < 0.5].head(4)
    left, right = st.columns(2)
    for col, title, part in ((left, "🟢 Il gagne souvent contre", good), (right, "🔴 Il souffre contre", bad)):
        lines = [f"**{title}**", ""] + [f"- {r.name_fr} : **{pct(r.win, 0)}**" for r in part.itertuples()]
        col.markdown("\n".join(lines if len(part) else [*lines, "- aucun des decks les plus joués"]))


def recommended(res: stats.Analysis) -> None:
    """La réponse, en haut de page : LE deck, ses cartes, son énergie, ses duels ; et deux solutions de rechange."""
    ranking = res.ranking
    top = ranking.head(CHOICES)
    names = {d: f"{i}. {n}" for i, (d, n) in enumerate(zip(top["deck"], top["name_fr"]), 1)}
    deck = top["deck"].iloc[0]
    if len(top) > 1:
        deck = st.radio("Deck conseillé, et les suivants si tu préfères un autre style", list(names), format_func=names.get, horizontal=True, key="deck")
    row = ranking.set_index("deck").loc[deck]
    best = stats.recommended_list(res.lists(deck))
    if best is None:
        st.info("Pas de liste disponible pour ce deck.")
        return
    cards = res.cards(best["signature"])
    energy = stats.energy_types(best["energy"], cards)
    with st.container(border=True):
        st.subheader(row["name_fr"])
        cols = st.columns(2)
        cols[0].metric("Victoire attendue", pct(row["win_rate"]),
                       help=f"Part des manches gagnées contre les decks joués en ce moment, à niveau égal. Marge : de {pct(row['low'])} à {pct(row['high'])}.")
        cols[1].metric("Énergie à choisir", energy_label(energy))
        show_cards(cards)
        if not cards["available"].all():
            st.caption("« À trouver ou remplacer » : carte absente de tes extensions.")
        with st.expander(f"Copier la liste ({int(cards['count'].sum())} cartes)"):
            st.code(stats.list_text(row["name_fr"], cards, energy), language=None)
        st.divider()
        show_duels(res, deck)
    st.caption(why(res, row, best))


def why(res: stats.Analysis, row: pd.Series, best: pd.Series) -> str:
    """Une ou deux phrases : d'où vient ce choix, et ce qu'il vaut face aux suivants."""
    if best["recent"]:
        text = f"Liste jouée à l'identique par {best['recent']} joueur{'s' if best['recent'] > 1 else ''} de tournoi ces trois dernières semaines"
    else:
        text = f"Liste jouée à l'identique par {best['players']} joueur{'s' if best['players'] > 1 else ''} de tournoi"
    text += f" (dernière fois le {day(best['last'])})."
    lead = int(res.ranking["lead"].sum())
    if row.name == res.ranking["deck"].iloc[0] and lead > 1:
        text += f" {lead} decks se tiennent de très près en tête : entre eux, l'écart est du même ordre que le hasard, prends celui qui te plaît."
    return text


# --------------------------------------------------------------------------- onglets


def day(d: str | None) -> str:
    return date.fromisoformat(d[:10]).strftime("%d/%m/%Y") if d else "?"


def ahead(row: pd.Series) -> str:
    """Chances de faire mieux que le n° 1 (« – » pour le n° 1 lui-même)."""
    return "–" if row.name == 0 else pct(row["p_ahead"], 0)


def ranking_tab(res: stats.Analysis) -> None:
    ranking = res.ranking
    st.dataframe(
        pd.DataFrame(
            {
                "Tête": ranking["lead"].map({True: "●", False: ""}),
                "Deck": ranking["name_fr"],
                "Victoire attendue": ranking["win_rate"] * 100,
                "Marge (90 %)": [f"{pct(r.low)} – {pct(r.high)}" for r in ranking.itertuples()],
                "Devant le n° 1": [ahead(r) for _, r in ranking.iterrows()],
                "Popularité": ranking["share"] * 100,
                "Listes": ranking["lists"],
                "Manches": ranking["games"].round().astype(int),
                "Nom Limitless": ranking["name"],
            }
        ),
        hide_index=True,
        column_config={
            "Victoire attendue": st.column_config.NumberColumn(format="%.1f %%"),
            "Popularité": st.column_config.NumberColumn(format="%.1f %%"),
        },
    )
    st.caption(f"● Groupe de tête : le n° 1 et les decks qui ont au moins 1 chance sur 3 de faire mieux que lui ({int(ranking['lead'].sum())} en tout).")
    st.altair_chart(ranking_chart(ranking, 15), width="stretch")


def duels_tab(res: stats.Analysis, deck: str) -> None:
    m = stats.matchup_table(res, deck)
    if m.empty:
        st.caption("Pas d'adversaire assez joué.")
        return
    st.dataframe(
        pd.DataFrame(
            {
                "Adversaire": m["name_fr"],
                "Victoire": m["win"] * 100,
                "Marge (90 %)": [f"{pct(r.low, 0)} – {pct(r.high, 0)}" for r in m.itertuples()],
                "Popularité": m["share"] * 100,
                "Manches observées": m["games"].round().astype(int),
            }
        ),
        hide_index=True,
        column_config={
            "Victoire": st.column_config.NumberColumn(format="%.0f %%"),
            "Popularité": st.column_config.NumberColumn(format="%.1f %%"),
        },
    )
    st.caption("Du duel le plus dur au plus facile. Quand il y a peu de manches observées, le chiffre s'appuie sur les decks "
               "aux mêmes Pokémon, les types et la force générale des deux decks.")


def lists_tab(res: stats.Analysis, deck: str) -> None:
    lists = res.lists(deck)
    best = stats.recommended_list(lists)
    if best is None:
        return
    others = lists[lists["signature"] != best["signature"]].head(5)
    if others.empty:
        st.caption("Tous les joueurs de ce deck jouent la liste conseillée.")
        return
    names = card_names(res.data)
    changes = [
        ", ".join(f"{'+' if v > 0 else '−'}{abs(v)} {names.get(c, c)}" for c, v in stats.list_difference(r.signature, best["signature"]).items())
        for r in others.itertuples()
    ]
    st.dataframe(
        pd.DataFrame(
            {
                "Changements par rapport à la liste conseillée": changes,
                "Énergie": [" + ".join(stats.energy_types(e)) for e in others["energy"]],
                "Joueurs (3 semaines)": others["recent"],
                "Joueurs (total)": others["players"],
            }
        ),
        hide_index=True,
        column_config={"Changements par rapport à la liste conseillée": st.column_config.TextColumn(width="large")},
    )
    st.caption("La liste conseillée est la plus jouée à l'identique ces derniers jours : sur les tournois passés, elle gagne environ "
               "1 point de plus que les autres listes du même deck.")


def reliability_tab(data: stats.Data) -> None:
    """Ce que valent ces chiffres : le backtest des jours passés (fichier calibration.json)."""
    cal = data.calibration
    s = cal.info.get("strategies", {}) if cal is not None else {}
    if "average" not in s:
        st.caption("Pas encore de backtest pour ces données : les taux affichés sont peut-être trop optimistes.")
        return
    info = cal.info
    games = f"{info.get('games', 0):,}".replace(",", " ")
    st.markdown(
        f"Pour chaque jour du {day(info.get('first_day'))} au {day(info.get('last_day'))}, l'app a refait son classement avec les seuls "
        f"tournois connus la veille, puis on a regardé les manches jouées ce jour-là ({games} manches)."
    )
    labels = {"top1": "le n° 1 de l'app", "top3": "un deck du top 3", "top5": "un deck du top 5", "popular": "le deck le plus joué", "average": "la moyenne des decks classés"}
    signed = lambda x: f"{x * 100:+.1f}".replace(".", ",")
    margin = lambda r: f" (± {r['se'] * 100:.1f})".replace(".", ",") if r.get("se") is not None else ""
    slope = f"{cal.slope:.2f}".replace(".", ",")
    keys = [k for k in labels if s.get(k, {}).get("mean") is not None]
    st.table(
        pd.DataFrame(
            {
                "Si tu avais joué…": [labels[k] for k in keys],
                "Manches gagnées": [pct(s[k]["mean"]) for k in keys],
                "Écart à la moyenne": ["–" if k == "average" else f"{signed(s[k]['vs_average'])} pt{margin(s[k])}" for k in keys],
            }
        ).set_index("Si tu avais joué…")
    )
    st.markdown(
        f"Les taux affichés tiennent compte de ce test : l'avance d'un deck sur 50 % est multipliée par {slope}. "
        f"Le n° 1, choisi parce qu'il est en tête, reste souvent annoncé un peu trop haut : compte plutôt sur {pct(s['top1']['mean'])}. "
        "Aucun deck ne gagne à coup sûr : même le meilleur perd près d'une manche sur deux contre des joueurs de même niveau. "
        "Les chiffres viennent de tournois en ligne ; en classé, les adversaires sont plus variés."
    )


def event_reliability_tab(res: events.EventAnalysis) -> None:
    """D'où viennent les chiffres d'un événement, et ce qu'il faut en attendre."""
    t, close = res.data.tournaments, res.close
    st.markdown(
        f"- **Duels** : {len(close)} tournoi{'s' if len(close) > 1 else ''} aux règles proches ({close['players'].sum()} joueurs), plus "
        f"{len(t) - len(close)} tournois standard récents, où les mêmes decks jouent aussi des cartes interdites ici.\n"
        + ("- **Adversaires** : ceux des tournois joués avec ces règles.\n" if res.exact else
           "- **Adversaires** : une estimation, faute de tournoi joué avec ces règles. Moitié tournois aux règles proches, moitié decks "
           "permis joués depuis la dernière extension. Les marges sont élargies pour en tenir compte.\n")
        + "- **Decks possibles** : ceux qui ont au moins 8 listes sans carte interdite. Un deck tout neuf peut donc manquer, même s'il est bon.\n\n"
        "Le classement passera tout seul aux vrais résultats si des tournois se jouent avec ces règles."
    )


def tournaments_tab(res: stats.Analysis) -> None:
    event = isinstance(res, events.EventAnalysis)
    t = (res.close if event else res.data.tournaments).sort_values("date", ascending=False)
    st.dataframe(
        pd.DataFrame({"Date": t["date"].str[:10], "Tournoi": t["name"], "Joueurs": t["players"], "Decklists": t["decklists"]}),
        hide_index=True,
    )
    if event:
        st.caption(f"Tournois aux règles proches. S'y ajoutent {len(res.data.tournaments) - len(t)} tournois standard récents.")
        return
    q = res.model.params
    st.caption(f"Les tournois récents comptent le plus : un résultat perd la moitié de son poids en {q.half_life:.0f} jours, "
               f"la popularité d'un deck en {q.meta_half_life:.0f} jours.")


# --------------------------------------------------------------------------- page


def new_set_note(data: stats.Data) -> None:
    n = stats.new_set(data)
    if n is None:
        return
    st.info(
        f"**Nouvelle extension : {n.name} ({n.code})**, sortie le {day(n.release)}. Ses cartes sont déjà comptées "
        f"({pct(n.share, 0)} des listes des tournois depuis la sortie en jouent). Le classement peut encore bouger ces prochains jours : "
        "repasse voir avant de jouer.",
        icon="🆕",
    )


def switch_mode(mode: str) -> None:
    st.session_state["mode"] = mode


def event_header(data: stats.Data, event: events.Event, res: events.EventAnalysis) -> None:
    """Dates, cartes permises, et ce que vaut la réponse."""
    st.caption(f"**{event.label}**, du {day(event.start)} au {day(event.end)}. Seules certaines cartes sont permises, pour tout le monde.")
    if not res.exact:
        st.info(
            "Aucun tournoi ne s'est encore joué avec ces règles : ce deck est le meilleur pari d'après les tournois les plus proches, "
            "avec une marge plus large qu'en classé.", icon="🎯",
        )
    names, labels = card_names(data), set_label(data.sets)
    extras = events.extra_cards(event, data.prints)
    shop = sorted(names[c] for c in res.allowed.always)
    with st.expander("Cartes permises dans l'événement"):
        st.markdown(
            "\n".join(
                [f"- Toutes les cartes de **{labels[s]}**" for s in event.sets]
                + [f"- **Boutique** : {', '.join(shop)}", f"- **Promos** : {', '.join(names[c] for c in extras)}"]
            )
            + "\n\nLes autres versions de ces cartes sont permises aussi."
            + (f" Source : [Pokékalos]({event.source})." if event.source else "")
        )


def main() -> None:
    st.set_page_config(page_title="PTCGP : le deck à jouer", page_icon="🃏", layout="centered", initial_sidebar_state="collapsed")
    path = data_path()
    online = not (Path(path) / PROCESSED_FILES[0]).exists()
    if online:  # app en ligne : tables publiées par la GitHub Action
        url = os.environ.get("PTCGP_DATA_URL", DATA_URL)
        try:
            path = remote_data(url, published_version(url))
        except Exception:
            st.error("Les données ne se téléchargent pas pour le moment. Recharge la page dans quelques minutes.")
            st.stop()
    data = load_data(path)
    event = events.current_event(data, today())
    params = sidebar(data, event)
    res = run(path, params["format_id"], params["sets"], params["event_promos"], params["removed"], params["tolerance"])

    ranked, in_event = params["mode"] == CLASSE, params["mode"] == EVENEMENT
    st.title({CLASSE: "Quel deck jouer en classé ?", EVENEMENT: "Quel deck pour l'événement\u00a0?"}.get(params["mode"], "Quel deck jouer dans ce format ?"))
    last = res.data.tournaments["date"].max() if len(res.data.tournaments) else None
    count = f"{len(res.data.tournaments)} tournois"
    if in_event:
        close = len(res.close)
        count = f"{close} tournoi{'s' if close > 1 else ''} aux règles proches et {len(res.data.tournaments) - close} tournois standard"
    st.caption(f"D'après {count}, jusqu'au {day(last)}" + (" · mise à jour chaque jour" if online else ""))
    if ranked:
        if event is not None:
            st.button(f"🎯 Événement en cours : {event.label}. Voir le deck à jouer", on_click=switch_mode, args=(EVENEMENT,), key="to_event")
        new_set_note(data)
    elif in_event:
        st.button("← Revenir au classé", on_click=switch_mode, args=(CLASSE,), key="to_ranked")
        event_header(data, event, res)
    else:
        label = data.formats.set_index("format_id").loc[params["format_id"], "label"]
        st.caption(f"Format « {label} » : les mêmes règles pour tout le monde, d'après ses propres tournois.")
    if res.ranking.empty:
        st.warning("Aucun deck n'a assez de listes jouables avec ces réglages. Dans le panneau de gauche, ajoute des extensions, "
                   f"accepte quelques cartes manquantes, ou passe en mode « {REGLES} ».")
        st.caption(CREDITS)
        return

    recommended(res)
    deck = st.session_state.get("deck") or res.ranking["deck"].iloc[0]
    if deck not in set(res.ranking["deck"]):
        deck = res.ranking["deck"].iloc[0]
    name = res.ranking.set_index("deck").loc[deck, "name_fr"]
    st.subheader("Pour aller plus loin")
    ranking, duels, lists, reliability, tournaments = st.tabs(["Classement", "Tous les duels", "Autres listes", "Fiabilité", "Tournois"])
    with ranking:
        ranking_tab(res)
    with duels:
        st.markdown(f"**{name}**")
        duels_tab(res, deck)
    with lists:
        st.markdown(f"**{name}**")
        lists_tab(res, deck)
    with reliability:
        event_reliability_tab(res) if in_event else reliability_tab(data)
    with tournaments:
        tournaments_tab(res)
    st.caption(CREDITS)


if __name__ == "__main__":  # « streamlit run » exécute le fichier sous ce nom
    main()
