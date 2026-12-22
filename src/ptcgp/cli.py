"""Ligne de commande : ``python -m ptcgp {cards,fetch,build,update,stats,backtest,formats,figures,app}``."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import cards
from .build import build_all
from .config import PROCESSED, RAW_CARDS, RAW_TOURNAMENTS
from .http import HttpClient
from .limitless import TournamentCache, fetch_tournaments, list_tournaments, select_tournaments

DEFAULT_DAYS = 120  # le modèle n'utilise rien de plus ancien (model.Params.lookback)


def _date(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def _fetch(since: datetime | None, max_new: int | None) -> None:
    now = datetime.now(timezone.utc)
    since = since or now - timedelta(days=DEFAULT_DAYS)
    client = HttpClient(min_interval=0.3)
    listed = list_tournaments(client, since)
    selected = select_tournaments(listed, since, now)
    print(f"{len(listed)} tournois Pocket depuis le {since:%Y-%m-%d}, {len(selected)} terminés (standard, CUSTOM et NOEX)")
    fetch_tournaments(client, TournamentCache(RAW_TOURNAMENTS), selected, max_new=max_new)
    print(f"Requêtes envoyées à Limitless : {client.requests}")


def _formats() -> None:
    from . import stats

    data = stats.load(PROCESSED)
    if data.formats.empty:
        print("Aucun format à réserve restreinte détecté (lancer d'abord « python -m ptcgp build »).")
        return
    names = dict(zip(data.cards["card_id"], data.cards.get("name_fr", data.cards["name"]).fillna(data.cards["name"])))
    for f in data.formats.itertuples():
        extra = data.format_cards[data.format_cards["format_id"] == f.format_id]
        print(f"\n{f.label}  [--format {f.format_id}]")
        print(f"  {f.tournaments} tournoi(s), {f.players} joueurs, du {f.first_date[:10]} au {f.last_date[:10]} ; ex. {f.examples}")
        if len(extra):
            print("  Cartes permises en plus : " + ", ".join(f"{names.get(c, c)} ({k})" for c, k in zip(extra["card_id"], extra["lists"])))


def _stats(args: argparse.Namespace) -> None:
    import pandas as pd

    from . import stats

    data = stats.load(PROCESSED)
    sets = {s.strip() for s in args.sets.split(",")} if args.sets else None
    if sets and sets - set(data.sets["set"]):
        unknown = ", ".join(sorted(sets - set(data.sets["set"])))
        raise SystemExit(f"Extensions inconnues : {unknown}. Codes valides : {', '.join(data.sets['set'])}")
    if args.format != stats.STANDARD and (data.formats.empty or args.format not in set(data.formats["format_id"])):
        raise SystemExit(f"Format inconnu : {args.format}. Voir « python -m ptcgp formats ».")

    pool = None
    if args.format != stats.STANDARD and sets is not None:
        pool = stats.rules_pool(data, args.format, sets=sets)
    res = stats.analyze(data, sets=sets, event_promos=args.event_promos, max_missing=args.tolerance, format_id=args.format, pool=pool)
    window, model = res.data, res.model
    if args.format == stats.STANDARD:
        print("Format standard (classé) : le filtre ne s'applique qu'à ton deck, les adversaires gardent la vraie méta")
    else:
        label = data.formats.set_index("format_id").loc[args.format, "label"]
        print(f"Format « {label} » : règles pour tout le monde, méta de ses tournois")
    if window.tournaments.empty:
        print("Aucun tournoi.")
        return
    dates = window.tournaments["date"].str[:10]
    print(f"{len(window.tournaments)} tournois du {dates.min()} au {dates.max()}, {len(window.entries)} joueurs ; un résultat perd la moitié "
          f"de son poids en {model.params.half_life:.0f} jours, la popularité en {model.params.meta_half_life:.0f}")
    fresh = stats.new_set(data) if args.format == stats.STANDARD else None
    if fresh is not None:
        print(f"Nouvelle extension : {fresh.name} ({fresh.code}), sortie le {fresh.release} ; {fresh.share:.0%} des listes depuis jouent ses cartes")
    print(f"{len(model.decks) - 1} decks suivis ; frapper la faiblesse adverse vaut {model.type_effect:+.2f} logit "
          f"(≈ {100 * model.type_effect / 4:+.0f} points)")
    cal = data.calibration
    if cal is not None:
        print(f"Taux corrigés par le backtest : avance ≈ {cal.slope:.2f} × avance du modèle, écart résiduel {cal.noise * 100:.1f} pt "
              "(taux du modèle seul entre parenthèses)")
    else:
        print("Pas de calibration (lancer « python -m ptcgp backtest ») : taux du modèle, sans correction")
    if args.format == stats.STANDARD and sets is not None:
        tolerance = f" ; jusqu'à {args.tolerance} exemplaire(s) hors réserve toléré(s)" if args.tolerance else ""
        promos = "avec" if args.event_promos else "sans"
        print(f"Extensions de ton deck : {', '.join(sorted(sets))}, dresseurs de boutique, {promos} promos d'événement{tolerance}")
    elif args.format == stats.STANDARD and not args.event_promos:
        print("Ton deck : toutes les extensions et les dresseurs de boutique, sans promos d'événement (--event-promos pour les ajouter)")
    if res.ranking.empty:
        print("Aucun deck n'a assez de listes jouables avec ces règles.")
        return
    top = res.ranking.head(args.top)
    table = pd.DataFrame(
        {
            "": top["lead"].map({True: "●", False: ""}),
            "Deck": top["name_fr"],
            "Victoire attendue [90 %]": [f"{r.win_rate:.1%} [{r.low:.1%} ; {r.high:.1%}]" + (f" ({r.model_rate:.1%})" if cal is not None else "")
                                         for r in top.itertuples()],
            "Devant le n° 1": [("–" if i == 0 else f"{x:.0%}") for i, x in enumerate(top["p_ahead"])],
            "P(meilleur)": top["p_best"].map(lambda x: f"{x:.0%}"),
            "Popularité": top["share"].map(lambda x: f"{x:.1%}"),
            "Listes": top["lists"],
        }
    )
    print(table.to_string(index=False))
    print(f"● Groupe de tête : {int(res.ranking['lead'].sum())} deck(s), le n° 1 et ceux qui ont au moins 1 chance sur 3 de faire mieux que lui.")

    first = res.ranking.iloc[0]
    best = stats.recommended_list(res.lists(first["deck"]))
    cards_ = res.cards(best["signature"])
    print(f"\nListe conseillée de {first['name_fr']} : jouée à l'identique par {best['recent']} joueurs ces trois dernières semaines "
          f"({best['players']} en tout)")
    print(stats.list_text(first["name_fr"], cards_, stats.energy_types(best["energy"], cards_)))
    duels = stats.matchup_table(res, first["deck"], min_share=0.015)
    if len(duels):
        show = lambda part: ", ".join(f"{r.name_fr} {r.win:.0%}" for r in part.itertuples())
        print(f"\nBons duels : {show(duels[duels['win'] > 0.5].iloc[::-1].head(4))}\nMauvais duels : {show(duels[duels['win'] < 0.5].head(4))}")


def _backtest(args: argparse.Namespace) -> None:
    """Backtest des jours passés ; écrit calibration.json (lu par l'app et la commande stats)."""
    import json
    from dataclasses import replace

    from . import backtest, stats

    data = stats.load(PROCESSED)
    bt = backtest.run(data, first=args.first, last=args.last, log=print if args.verbose else None)
    for line in backtest.report(bt):
        print(line)
    if args.compare:
        print("\n--- Même backtest sans tenir compte du niveau des joueurs (ni pour apprendre, ni pour juger) ---")
        for line in backtest.report(backtest.run(replace(data, skill=False), first=args.first, last=args.last)):
            print(line)
    out = Path(args.out) if args.out else PROCESSED / "calibration.json"
    out.write_text(json.dumps(bt.calibration(), indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nCalibration écrite : {out}")


def _app() -> int:
    """Lance l'interface Streamlit en local (http://localhost:8501), dans ce même processus."""
    from streamlit.web import cli as streamlit_cli

    sys.argv = ["streamlit", "run", str(Path(__file__).with_name("app.py"))]
    return streamlit_cli.main()


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    parser = argparse.ArgumentParser(prog="ptcgp", description="Méta Pokémon TCG Pocket (tournois Limitless et base de cartes)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("cards", help="télécharger la base de cartes et les noms français")
    for name, text in (("fetch", "télécharger les tournois Limitless absents du cache"), ("update", "cards, puis fetch, puis build")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--since", type=_date, help=f"date de début AAAA-MM-JJ (défaut : il y a {DEFAULT_DAYS} jours)")
        p.add_argument("--max", type=int, dest="max_new", help="nombre maximal de nouveaux tournois à télécharger")
    sub.add_parser("build", help="construire les tables de data/processed (et détecter les formats)")
    sub.add_parser("formats", help="formats à réserve restreinte détectés dans les tournois CUSTOM et NOEX")
    sub.add_parser("app", help="lancer l'interface Streamlit en local")
    sub.add_parser("figures", help="figure du README (reports/figures/classement.png)")
    p = sub.add_parser("stats", help="classement des decks")
    p.add_argument("--format", default="standard", help="format (défaut : standard, pour le classé ; voir la commande formats)")
    p.add_argument("--sets", help="extensions autorisées pour son deck, séparées par des virgules (défaut : toutes)")
    p.add_argument("--event-promos", action="store_true", help="autoriser les promos d'événement (les dresseurs de boutique le sont toujours)")
    p.add_argument("--tolerance", type=int, default=0, help="exemplaires hors réserve tolérés par liste (défaut : 0)")
    p.add_argument("--top", type=int, default=15, help="nombre de decks affichés")
    p = sub.add_parser("backtest", help="le deck conseillé gagnait-il les tournois du jour ? (écrit calibration.json)")
    p.add_argument("--first", help="premier jour testé AAAA-MM-JJ (défaut : le plus tôt possible)")
    p.add_argument("--last", help="dernier jour testé AAAA-MM-JJ (défaut : le dernier)")
    p.add_argument("--compare", action="store_true", help="refaire le backtest sans le niveau des joueurs, pour comparer")
    p.add_argument("--out", help="fichier de calibration (défaut : data/processed/calibration.json)")
    p.add_argument("--verbose", action="store_true", help="une ligne par jour")
    args = parser.parse_args(argv)

    if args.command == "stats":
        _stats(args)
        return 0
    if args.command == "backtest":
        _backtest(args)
        return 0
    if args.command == "formats":
        _formats()
        return 0
    if args.command == "app":
        return _app()
    if args.command == "figures":
        from . import stats
        from .config import ROOT
        from .figures import ranking_figure

        print(ranking_figure(stats.load(PROCESSED), ROOT / "reports" / "figures" / "classement.png"))
        return 0

    if args.command in ("cards", "update"):
        source = cards.download(HttpClient(), RAW_CARDS)
        print(f"Base de cartes téléchargée : {len(source[cards.BASE_FILE])} impressions")
    if args.command in ("fetch", "update"):
        _fetch(args.since, args.max_new)
    if args.command in ("build", "update"):
        build_all(RAW_CARDS, TournamentCache(RAW_TOURNAMENTS), PROCESSED)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
