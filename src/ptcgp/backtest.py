"""Backtest : le deck conseillé une semaine gagne-t-il vraiment la semaine suivante ?

Chaque lundi passé (coupure c), on refait le classement du standard avec les seuls tournois
d'avant c, depuis la sortie de la dernière extension, comme l'app l'aurait fait ce jour-là. Puis on
mesure le taux de victoire réel de chaque deck sur les tournois de la semaine [c, c + 7 j), par
manche, miroirs exclus. Les semaines où sort une extension sont écartées (la méta change d'un coup).

Le taux réel est corrigé du niveau des joueurs (voir skill.py), avec les niveaux connus avant chaque
tournoi : c'est le taux qu'aurait un joueur moyen avec ce deck. Le taux brut est donné à côté.

On compare des façons de choisir son deck : le n° 1 de l'app, la moyenne de son top 5, le deck le plus
joué, et un deck pris au hasard parmi ceux que l'app classe. On en tire aussi la calibration des taux
affichés (voir ``stats.calibrate``) : la pente du taux réel sur le taux prévu (droite passant par
50 %, pondérée par les manches) et l'écart résiduel que l'incertitude du modèle n'explique pas.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from . import stats

MIN_TEST_GAMES = 30  # un deck choisi doit avoir au moins 30 manches la semaine suivante pour être jugé
CAL_MIN_GAMES = 100  # couples (semaine, deck) retenus pour la calibration
TRAIN_MIN_DAYS = stats.NEW_SET_MIN_DAYS  # une semaine de tournois depuis la dernière extension
STRATEGIES = {
    "top1": "N° 1 de l'app",
    "top5": "Top 5 de l'app (moyenne)",
    "popular": "Deck le plus joué",
    "random": "Deck au hasard",
}


@dataclass
class Backtest:
    weeks: pd.DataFrame  # une ligne par semaine testée
    pairs: pd.DataFrame  # une ligne par (semaine, deck classé) : prévu, variance des tirages, réel, manches
    summary: pd.DataFrame  # par stratégie
    slope: float
    noise: float
    skill: bool  # taux réels corrigés du niveau des joueurs ?

    def calibration(self) -> dict:
        """Contenu de calibration.json, lu par l'app et la commande stats."""
        s = self.summary.set_index("strategy")
        strategies = {
            k: {"mean": _num(s.loc[k, "mean"]), "vs_random": _num(s.loc[k, "vs_random"]), "se": _num(s.loc[k, "se"]),
                "weeks": int(s.loc[k, "weeks"]), "beats_random": int(s.loc[k, "beats_random"])}
            for k in s.index
        }
        w = self.weeks
        return {
            "slope": round(self.slope, 4),
            "noise": round(self.noise, 4),
            "skill": self.skill,
            "weeks": int(len(w)),
            "first_cut": w["cut"].min() if len(w) else None,
            "last_cut": w["cut"].max() if len(w) else None,
            "pairs": int((self.pairs["n"] >= CAL_MIN_GAMES).sum()) if len(self.pairs) else 0,
            "top1_predicted": _num(w["top1_predicted"].mean()) if len(w) else None,
            "top1_realized": _num(w["top1"].mean()) if len(w) else None,
            "strategies": strategies,
        }


def _num(x) -> float | None:
    return None if x is None or pd.isna(x) else round(float(x), 4)


def until(data: stats.Data, cut: str) -> stats.Data:
    """Les seuls tournois commencés avant ``cut``."""
    ids = set(data.tournaments.loc[data.tournaments["date"] < cut, "tournament_id"])
    keep = lambda df: df[df["tournament_id"].isin(ids)]
    return replace(data, tournaments=keep(data.tournaments), entries=keep(data.entries), deck_cards=keep(data.deck_cards),
                   matches=keep(data.matches))


def realized(data: stats.Data, start: str, end: str) -> pd.DataFrame:
    """Manches gagnées et jouées par chaque deck dans les tournois standard de [start, end)."""
    window = stats.select(until(data, end), since=start)
    decks = pd.Index(window.entries["deck"].dropna().unique())
    long = stats.games_long(window, pd.Series(True, index=window.entries.index), decks)
    g = long.groupby("deck")[["wins", "n"]].sum()
    return g.assign(rate=g["wins"] / g["n"])


def cuts(data: stats.Data) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """(coupure, début de l'ère) de chaque semaine testable : un lundi, au moins une semaine de données
    depuis la dernière extension, une semaine complète après, et pas de nouvelle extension dedans."""
    t = data.tournaments[stats.format_ids(data.tournaments) == stats.STANDARD]
    if t.empty:
        return []
    dates = pd.to_datetime(t["date"].str[:10])
    first, last = dates.min(), dates.max()
    mains = data.sets[data.sets["set"].str.match(stats.MAIN_SET)]
    releases = sorted(pd.to_datetime(mains["release_date"]).dropna())
    out = []
    cut = first + pd.Timedelta(days=(7 - first.weekday()) % 7 or 7)  # premier lundi après le début
    while cut + pd.Timedelta(days=6) <= last:
        past = [r for r in releases if r <= cut]
        era = max([first, *past[-1:]])
        inside = [r for r in releases if cut < r < cut + pd.Timedelta(days=7)]
        if (cut - era).days >= TRAIN_MIN_DAYS and not inside:
            out.append((cut, era))
        cut += pd.Timedelta(days=7)
    return out


def run(data: stats.Data, draws: int = 1000, min_lists: int = 10, log=None) -> Backtest:
    """Backtest sur toutes les semaines testables (voir le docstring du module)."""
    data = replace(data, calibration=None)
    raw = replace(data, skill=False)
    skill = bool(data.skill and "skill_diff" in data.matches)
    pool = stats.user_pool(data, None, False)
    weeks, pairs = [], []
    for cut, era in cuts(data):
        c, e = cut.strftime("%Y-%m-%d"), (cut + pd.Timedelta(days=7)).strftime("%Y-%m-%d")
        window = stats.select(until(data, c), since=era.strftime("%Y-%m-%d"))
        if window.matches.empty:
            continue
        model, _ = stats.fit(window)
        legal = stats.legal_entries(window, pool, 0)
        ranking, matchups = stats.evaluate_matchups(model, window, legal, min_lists=min_lists, draws=draws)
        if matchups is None or ranking.empty:
            continue
        test, test_raw = realized(data, c, e), realized(raw, c, e)
        if test.empty:
            continue

        def rate(decks, table=test) -> float:
            rows = table.reindex(decks).dropna()
            rows = rows[rows["n"] >= MIN_TEST_GAMES]
            return rows["wins"].sum() / rows["n"].sum() if len(rows) else np.nan

        candidates = list(ranking["deck"])
        observed = test.reindex(candidates).dropna()
        observed = observed[observed["n"] >= MIN_TEST_GAMES]
        top1 = ranking["deck"].iloc[0]
        popular = ranking.sort_values("share", ascending=False)["deck"].iloc[0]
        weeks.append({
            "cut": c,
            "train_tournaments": len(window.tournaments),
            "test_games": float(test["n"].sum() / 2),
            "top1_deck": top1,
            "top1_predicted": float(ranking["win_rate"].iloc[0]),
            "top1": rate([top1]),
            "top1_raw": rate([top1], test_raw),
            "top5": rate(candidates[:5]),
            "top5_raw": rate(candidates[:5], test_raw),
            "popular_deck": popular,
            "popular": rate([popular]),
            "random": float(observed["rate"].mean()) if len(observed) else np.nan,
        })
        var = matchups.expected_draws.var().reindex(candidates).to_numpy()
        joined = ranking[["deck", "win_rate", "share"]].assign(var=var).join(test[["wins", "n"]], on="deck")
        joined = joined.join(test_raw[["wins"]].rename(columns={"wins": "wins_raw"}), on="deck")
        pairs.append(joined.assign(cut=c, rank=np.arange(1, len(joined) + 1)))
        if log:
            log(f"semaine du {c} : n° 1 {top1}, prévu {ranking['win_rate'].iloc[0]:.1%}, réel {weeks[-1]['top1']:.1%}")

    weeks = pd.DataFrame(weeks)
    pairs = pd.concat(pairs, ignore_index=True) if pairs else pd.DataFrame(columns=["deck", "win_rate", "var", "wins", "n", "cut"])
    slope, noise = fit_calibration(pairs)
    return Backtest(weeks, pairs, summarize(weeks), slope, noise, skill)


def summarize(weeks: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for key, label in STRATEGIES.items():
        if weeks.empty or key not in weeks:
            rows.append({"strategy": key, "label": label, "mean": np.nan, "vs_random": np.nan, "se": np.nan, "weeks": 0, "beats_random": 0})
            continue
        values = weeks[key]
        diff = (values - weeks["random"]).dropna()
        rows.append({
            "strategy": key,
            "label": label,
            "mean": values.mean(),
            "vs_random": diff.mean() if len(diff) else np.nan,
            "se": diff.std(ddof=1) / np.sqrt(len(diff)) if len(diff) > 1 else np.nan,
            "weeks": int(values.notna().sum()),
            "beats_random": int((diff > 0).sum()),
        })
    return pd.DataFrame(rows)


def fit_calibration(pairs: pd.DataFrame) -> tuple[float, float]:
    """Pente du taux réel sur le taux prévu (droite passant par 50 %, pondérée par les manches) et
    écart-type résiduel au-delà du bruit d'échantillonnage et de l'incertitude du modèle.

    Sans assez de couples (moins de 20), pas de correction : pente 1, écart 0.
    """
    p = pairs[pairs["n"] >= CAL_MIN_GAMES].dropna(subset=["win_rate", "wins", "n"])
    if len(p) < 20:
        return 1.0, 0.0
    x, y, w = p["win_rate"].to_numpy() - 0.5, (p["wins"] / p["n"]).to_numpy(), p["n"].to_numpy()
    slope = float(np.clip((w * x * (y - 0.5)).sum() / (w * x * x).sum(), 0.0, 1.0))
    resid = y - (0.5 + slope * x)
    sampling = y * (1 - y) / p["n"].to_numpy()
    extra = np.mean(resid**2 - sampling) - slope**2 * np.mean(p["var"].to_numpy())
    return slope, float(np.sqrt(max(extra, 0.0)))


def report(bt: Backtest) -> list[str]:
    """Résumé lisible (commande ``python -m ptcgp backtest``)."""
    w = bt.weeks
    if w.empty:
        return ["Pas assez de semaines pour un backtest."]
    target = "corrigé du niveau des joueurs" if bt.skill else "brut"
    lines = [
        f"Backtest : {len(w)} semaines (coupures du {w['cut'].min()} au {w['cut'].max()}), taux réel de la semaine suivante ({target})",
        "",
        f"{'Stratégie':<28}{'Taux réel':>10}{'Écart au hasard':>18}{'Bat le hasard':>16}",
    ]
    for r in bt.summary.itertuples():
        gap = "" if pd.isna(r.vs_random) else f"{r.vs_random * 100:+.1f} pt ± {r.se * 100:.1f}" if not pd.isna(r.se) else f"{r.vs_random * 100:+.1f} pt"
        beats = "" if r.strategy == "random" else f"{r.beats_random}/{r.weeks}"
        lines.append(f"{r.label:<28}{r.mean * 100:>9.1f} %{gap:>18}{beats:>16}")
    lines += [
        "",
        f"N° 1 : prévu {w['top1_predicted'].mean():.1%} en moyenne, réel {w['top1'].mean():.1%} (brut {w['top1_raw'].mean():.1%})",
        f"Calibration : avance réelle ≈ {bt.slope:.2f} × avance prévue ; écart résiduel {bt.noise * 100:.1f} pt "
        f"({int((bt.pairs['n'] >= CAL_MIN_GAMES).sum())} couples semaine × deck)",
    ]
    return lines
