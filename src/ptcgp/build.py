"""Construit les tables de ``data/processed`` à partir du cache brut (cartes et tournois)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Callable

import pandas as pd

from . import cards as cardsmod
from . import formats as formatsmod
from . import skill as skillmod
from .archetypes import Canonicalizer
from .config import KEEP_DAYS
from .limitless import TournamentCache, is_multideck, parse_pairings, parse_standings, records_from_pairings

TOURNAMENT_COLUMNS = [
    "tournament_id", "name", "date", "format", "players", "organizer_id", "decklists", "matches", "records_ok",
    "multideck", "best_of", "banned",
]
ENTRY_COLUMNS = ["tournament_id", "player", "archetype_id", "archetype", "wins", "losses", "ties", "placing", "drop", "has_decklist", "energy"]
DECK_CARD_COLUMNS = ["tournament_id", "player", "card_id", "set", "number", "count"]
MATCH_COLUMNS = [
    "tournament_id", "phase", "round", "player1", "player2", "result", "games1", "games2", "skill_diff", "archetype1", "archetype2",
]


SEEN_DAYS = 45  # decklists récentes où chercher des cartes que la base ne connaît pas encore


def cards_seen(cache: TournamentCache, days: int = SEEN_DAYS) -> dict[tuple[str, int], dict]:
    """Cartes jouées dans les tournois récents : (extension, numéro) → nom, rubrique, première date."""
    metas = {tid: cache.load(tid, "meta") for tid in cache.ids()}
    if not metas:
        return {}
    start = max(pd.Timestamp(m["date"]) for m in metas.values()) - pd.Timedelta(days=days)
    seen: dict = {}
    for tid, meta in sorted(metas.items(), key=lambda x: x[1]["date"]):
        if pd.Timestamp(meta["date"]) < start:
            continue
        for c in parse_standings(tid, cache.load(tid, "standings"))[1]:
            if c["number"] is not None and c["name"]:
                seen.setdefault((c["set"], c["number"]), {"name": c["name"], "section": c["section"], "date": meta["date"][:10]})
    return seen


def build_cards(raw_cards: Path, out: Path, seen: dict | None = None) -> dict[str, pd.DataFrame]:
    """Tables des cartes. ``seen`` : cartes des decklists récentes, pour compléter une base en retard."""
    data = cardsmod.load(raw_cards)
    base, sets_json = cardsmod.add_unknown(data[cardsmod.BASE_FILE], data["sets.json"], seen or {})
    sets = cardsmod.sets_table(sets_json)
    prints = cardsmod.prints_table(
        cardsmod.merge_cards(base, data[cardsmod.EXTRA_FILE], data.get(cardsmod.LIMITLESS_FILE)),
        data.get(cardsmod.FRENCH_FILE), data.get(cardsmod.TCGDEX_DIR), data.get(cardsmod.POKEPEDIA_DIR)
    )
    cards = cardsmod.cards_table(prints, sets)
    out.mkdir(parents=True, exist_ok=True)
    sets.to_csv(out / "sets.csv", index=False)
    prints.to_csv(out / "prints.csv", index=False)
    cards.to_csv(out / "cards.csv", index=False)
    if (raw_cards / "source.json").exists():
        shutil.copyfile(raw_cards / "source.json", out / "cards_source.json")
    return {"sets": sets, "prints": prints, "cards": cards}


def pseudonyms(entries: list[dict], pairings: list[dict]) -> dict[str, str]:
    """Pseudo Limitless → « p0001 », « p0002 »… dans l'ordre du classement, propre à chaque tournoi.

    Les tables n'ont pas besoin des pseudos : on ne les publie pas. Ce n'est pas un anonymat (le
    classement de chaque tournoi reste public sur Limitless), mais on ne recopie pas les pseudos en
    masse, et un joueur ne peut pas être suivi d'un tournoi à l'autre dans nos tables.
    """
    names = [e["player"] for e in entries] + [p.get(k) for p in pairings for k in ("player1", "player2") if p.get(k)]
    return {name: f"p{i:04d}" for i, name in enumerate(dict.fromkeys(names), 1)}


def player_skill(parsed: dict[str, dict], prints: pd.DataFrame) -> tuple[dict, skillmod.SkillFit | None]:
    """Niveau des joueurs sur tout le cache, avec les vrais pseudos (voir skill.py).

    Renvoie {(tournoi, n° du match dans le tournoi): écart de niveau joueur 1 − joueur 2} et
    l'ajustement. La force d'un deck est propre à son format : standard, sans ex, ou chaque tournoi
    CUSTOM à part (ses règles lui sont propres).
    """
    entries = pd.DataFrame([e for p in parsed.values() for e in p["entries"]], columns=ENTRY_COLUMNS)
    matches = pd.DataFrame([dict(m, i=i) for p in parsed.values() for i, m in enumerate(p["matches"])],
                           columns=MATCH_COLUMNS[:-3] + ["i"])
    tournaments = pd.DataFrame([p["meta"] for p in parsed.values()], columns=TOURNAMENT_COLUMNS)
    if entries.empty or matches.empty:
        return {}, None
    names = prints.loc[prints["category"] == "pokemon", "name"].unique() if {"category", "name"} <= set(prints) else []
    canon = Canonicalizer(names)
    keys = entries["archetype_id"].dropna().unique()
    key = entries["archetype_id"].map({a: canon.key(a) for a in keys})
    family = tournaments.set_index("tournament_id").apply(
        lambda t: "" if t["format"] == "STANDARD" else "|NOEX" if t["format"] == "NOEX" else f"|{t.name}", axis=1
    )
    entries["deck_key"] = key.where(key.isna(), key.astype(str) + entries["tournament_id"].map(family))
    games = skillmod.games_frame(matches, entries, tournaments)
    if games.empty:
        return {}, None
    fit = skillmod.fit(games)
    rows = matches.loc[games["row"]]
    return dict(zip(zip(rows["tournament_id"], rows["i"]), fit.skill_diff)), fit


def build_tournaments(cache: TournamentCache, prints: pd.DataFrame, out: Path, keep_days: int = KEEP_DAYS) -> dict[str, pd.DataFrame]:
    """Tables des tournois du cache, sur les ``keep_days`` jours précédant le plus récent.

    Le niveau des joueurs se calcule d'abord sur tout le cache, avec les vrais pseudos ; les tables
    écrites ne gardent ensuite que des pseudonymes propres à chaque tournoi et, par match, l'écart de
    niveau des deux adversaires.
    """
    metas, entries, deck_cards, matches = [], [], [], []
    parsed = {}
    for tid in cache.ids():
        meta = cache.load(tid, "meta")
        pairings = cache.load(tid, "pairings")
        standings = cache.load(tid, "standings")
        details = cache.load_optional(tid, "details") or {}
        t_entries, t_cards = parse_standings(tid, standings)
        t_matches = parse_pairings(tid, pairings)
        # Contrôle qualité : part des joueurs dont le bilan recalculé égale celui affiché par Limitless
        recomputed = records_from_pairings(pairings)
        same = sum(recomputed.get(e["player"], (0, 0, 0)) == (e["wins"], e["losses"], e["ties"]) for e in t_entries)
        parsed[tid] = {
            "meta": {
                "tournament_id": tid,
                "name": meta["name"],
                "date": meta["date"],
                "format": meta.get("format") or "STANDARD",
                "players": meta.get("players"),
                "organizer_id": meta.get("organizerId"),
                "decklists": sum(e["has_decklist"] for e in t_entries),
                "matches": len(t_matches),
                "records_ok": round(same / len(t_entries), 4) if t_entries else None,
                "multideck": is_multideck(standings, details),
                "best_of": max((3 if p.get("mode") == "BO3" else 1 for p in details.get("phases") or []), default=None),
                "banned": "|".join(f"{cardsmod.db_set_code(c.get('set', ''))}-{c.get('number')}" for c in details.get("bannedCards") or []),
            },
            "entries": t_entries,
            "cards": t_cards,
            "matches": t_matches,
            "pairings": pairings,
        }

    skill_diff, skill_fit = player_skill(parsed, prints)

    if parsed:
        latest = max(pd.Timestamp(p["meta"]["date"]) for p in parsed.values())
        parsed = {tid: p for tid, p in parsed.items() if pd.Timestamp(p["meta"]["date"]) >= latest - pd.Timedelta(days=keep_days)}
    for tid, p in parsed.items():
        t_entries, t_cards, t_matches = p["entries"], p["cards"], p["matches"]
        alias = pseudonyms(t_entries, p["pairings"])
        for row in t_entries + t_cards:
            row["player"] = alias[row["player"]]
        for i, row in enumerate(t_matches):
            row["player1"], row["player2"] = alias[row["player1"]], alias[row["player2"]]
            row["skill_diff"] = skill_diff.get((tid, i), 0.0)
        metas.append(p["meta"])
        entries += t_entries
        deck_cards += t_cards
        matches += t_matches

    tournaments = pd.DataFrame(metas, columns=TOURNAMENT_COLUMNS).sort_values("date", ascending=False, ignore_index=True)
    entries_df = pd.DataFrame(entries, columns=ENTRY_COLUMNS).drop_duplicates(["tournament_id", "player"])

    cards_df = pd.DataFrame(deck_cards, columns=["tournament_id", "player", "set", "number", "count", "name", "section"])
    cards_df["number"] = cards_df["number"].astype("Int64")
    keys = prints[["set", "number", "card_id"]].astype({"number": "Int64"})
    cards_df = cards_df.merge(keys, on=["set", "number"], how="left")
    unmapped = cards_df[cards_df["card_id"].isna()]

    matches_df = pd.DataFrame(matches, columns=MATCH_COLUMNS[:-2])
    archetypes = entries_df[["tournament_id", "player", "archetype_id"]]
    for side in ("1", "2"):
        matches_df = matches_df.merge(
            archetypes.rename(columns={"player": f"player{side}", "archetype_id": f"archetype{side}"}),
            on=["tournament_id", f"player{side}"],
            how="left",
        )

    names = (
        entries_df.dropna(subset=["archetype_id"])
        .groupby(["archetype_id", "archetype"]).size().rename("n").reset_index()
        .sort_values("n", ascending=False).drop_duplicates("archetype_id")
        [["archetype_id", "archetype"]].sort_values("archetype_id", ignore_index=True)
    )

    out.mkdir(parents=True, exist_ok=True)
    names.to_csv(out / "archetypes.csv", index=False)
    entries_df.to_csv(out / "entries.csv.gz", index=False)
    cards_df[DECK_CARD_COLUMNS].to_csv(out / "deck_cards.csv.gz", index=False)
    matches_df[MATCH_COLUMNS].to_csv(out / "matches.csv.gz", index=False)
    tournaments.to_csv(out / "tournaments.csv", index=False)  # réécrit avec les formats par build_formats
    return {
        "tournaments": tournaments,
        "archetypes": names,
        "entries": entries_df,
        "deck_cards": cards_df,
        "matches": matches_df,
        "unmapped": unmapped,
        "skill": skill_fit,
    }


def skill_summary(fit: skillmod.SkillFit | None) -> dict:
    """Résumé publié du niveau des joueurs (aucune donnée individuelle)."""
    if fit is None:
        return {"sigma": 0.0}
    gain, low, high = fit.gain
    return {
        "sigma": fit.sigma,
        "players": fit.players,
        "tournaments": int(len(fit.loss)),
        "loss_gain_per_game": round(gain, 5),
        "loss_gain_ci95": [round(low, 5), round(high, 5)],
        "grid": {f"{s:g}": round(v, 5) for s, v in zip(fit.grid["sigma"], fit.grid["loss_per_game"])},
    }


def build_formats(tables: dict[str, pd.DataFrame], out: Path) -> dict[str, pd.DataFrame]:
    """Réserve de chaque tournoi non standard et formats détectés (voir formats.py)."""
    shop = cardsmod.shop_card_ids(tables["prints"])
    columns, formats, extra = formatsmod.detect(
        tables["tournaments"], tables["entries"], tables["deck_cards"], tables["cards"], tables["sets"], shop
    )
    tournaments = tables["tournaments"].merge(columns, on="tournament_id", how="left")
    tournaments.to_csv(out / "tournaments.csv", index=False)
    formats.to_csv(out / "formats.csv", index=False)
    extra.to_csv(out / "format_cards.csv", index=False)
    return {"tournaments": tournaments, "formats": formats, "format_cards": extra}


def summary(tables: dict[str, pd.DataFrame]) -> list[str]:
    t, e, m, u = tables["tournaments"], tables["entries"], tables["matches"], tables["unmapped"]
    by_format = t["format"].fillna("STANDARD").value_counts().to_dict()
    french = tables["cards"]["name_fr"].notna().mean() if "name_fr" in tables["cards"] else 0
    lines = [
        f"Cartes : {len(tables['cards'])} cartes distinctes ({french:.0%} avec un nom français), {len(tables['prints'])} impressions, {len(tables['sets'])} extensions",
        f"Tournois : {len(t)}" + (f" (du {t['date'].min()[:10]} au {t['date'].max()[:10]})" if len(t) else "")
        + (" ; " + ", ".join(f"{k} {v}" for k, v in by_format.items()) if len(t) else ""),
        f"Joueurs inscrits : {len(e)}, dont {int(e['has_decklist'].sum())} avec decklist ; {e['archetype_id'].nunique()} archétypes",
        f"Matchs exploitables : {len(m)}",
    ]
    if len(t):
        weights = t["players"].fillna(0)
        share = (t["records_ok"].fillna(0) * weights).sum() / max(weights.sum(), 1)
        lines.append(f"Bilans recalculés identiques à Limitless : {share:.1%} des joueurs ; tournois à moins de 95 % : {int((t['records_ok'] < 0.95).sum())}")
    if len(u):
        missing = u.groupby(["set", "number", "name"], dropna=False).size().sort_values(ascending=False)
        lines.append(f"ATTENTION : {len(u)} lignes de decklist sans carte correspondante, par ex. {missing.head(5).to_dict()}")
    else:
        lines.append("Toutes les cartes des decklists sont retrouvées dans la base")
    if "multideck" in t:
        lines.append(f"Tournois Dual Deck (écartés des statistiques) : {int(t['multideck'].fillna(False).astype(bool).sum())}")
    if "formats" in tables:
        f = tables["formats"]
        lines.append(f"Formats à réserve restreinte : {len(f)}, sur {int(f['tournaments'].sum())} tournois")
        for r in f.head(8).itertuples():
            lines.append(f"  {r.label:<40} {r.tournaments:>3} tournois {r.players:>5} joueurs  {r.extra_cards:>2} cartes permises en plus")
    fit = tables.get("skill")
    if fit is not None:
        gain, low, high = fit.gain
        lines.append(
            f"Niveau des joueurs : σ = {fit.sigma:g} logit, {fit.players} joueurs suivis sur {len(fit.loss)} tournois ; "
            f"gain de prévision {gain:+.4f} par manche [{low:+.4f} ; {high:+.4f}] face aux decks seuls"
        )
    return lines


def build_all(raw_cards: Path, cache: TournamentCache, out: Path, log: Callable[[str], None] = print) -> dict[str, pd.DataFrame]:
    tables = build_cards(raw_cards, out, cards_seen(cache))
    tables.update(build_tournaments(cache, tables["prints"], out))
    (out / "skill.json").write_text(json.dumps(skill_summary(tables["skill"]), indent=1), encoding="utf-8")
    tables.update(build_formats(tables, out))
    for line in summary(tables):
        log(line)
    return tables
