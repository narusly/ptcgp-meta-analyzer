"""Backtest : le deck conseillé un jour donné gagne-t-il vraiment les tournois de ce jour-là ?

Pour chaque jour passé, on refait le classement du standard avec les seuls tournois connus la veille,
comme l'app l'aurait fait, puis on regarde les manches jouées ce jour-là (miroirs exclus). Chaque
manche ne sert donc de test qu'une fois, avec un classement qui ne l'a jamais vue. Les jours qui
suivent la sortie d'une extension comptent comme les autres.

Le taux réel est corrigé du niveau des joueurs (voir skill.py), avec les niveaux connus avant chaque
tournoi : c'est le taux qu'aurait un joueur moyen avec ce deck.

**Pas de seuil sur les manches de test.** Un deck qui gagne avance dans le tableau et joue donc plus de
manches ; ne juger que les decks « assez joués » ce jour-là reviendrait à garder ceux qui ont gagné.
On additionne tout : manches gagnées / manches jouées, sur l'ensemble des jours.

On en tire la calibration des taux affichés (voir ``stats.calibrate``) : la pente de l'avance réelle sur
l'avance prévue, et l'écart résiduel que l'incertitude du modèle n'explique pas. Les marges d'erreur
viennent d'un bootstrap par semaine (les jours d'une même semaine se ressemblent).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import model as modelmod
from . import stats

TRAIN_DAYS = 28  # jours de tournois avant le premier test
LAG_DAYS = 1.0  # l'app du jour connaît les tournois commencés au plus tard la veille
MIN_PAIRS = 20  # couples (semaine, deck) nécessaires pour calibrer
BOOTSTRAP = 1000
STRATEGIES = {
    "top1": "N° 1 de l'app",
    "top3": "Top 3 de l'app",
    "top5": "Top 5 de l'app",
    "popular": "Deck le plus joué",
    "average": "Moyenne des decks classés",
}


@dataclass
class Backtest:
    days: pd.DataFrame  # une ligne par jour testé : manches et victoires de chaque stratégie, perte logarithmique
    pairs: pd.DataFrame  # une ligne par (jour, deck classé) : prévu, variance, victoires, manches
    summary: pd.DataFrame  # par stratégie
    slope: float
    noise: float
    gain: float  # perte logarithmique gagnée par manche face à « les deux decks se valent »
    skill: bool  # taux réels corrigés du niveau des joueurs ?

    def calibration(self) -> dict:
        """Contenu de calibration.json, lu par l'app et la commande stats."""
        d = self.days
        strategies = {
            r.strategy: {"mean": _num(r.mean), "vs_average": _num(r.vs_average), "se": _num(r.se), "games": int(r.games)}
            for r in self.summary.itertuples()
        }
        return {
            "slope": round(self.slope, 4),
            "noise": round(self.noise, 4),
            "skill": self.skill,
            "days": int(len(d)),
            "first_day": d["date"].min() if len(d) else None,
            "last_day": d["date"].max() if len(d) else None,
            "games": int(d["games"].sum()) if len(d) else 0,
            "gain": _num(self.gain),
            "top1_predicted": _num(_pooled(d["top1_rate"] * d["top1_n"], d["top1_n"])) if len(d) else None,
            "strategies": strategies,
        }


def _num(x) -> float | None:
    return None if x is None or pd.isna(x) else round(float(x), 4)


def _pooled(wins: pd.Series, n: pd.Series) -> float:
    return float(wins.sum() / n.sum()) if n.sum() > 0 else np.nan


def run(data: stats.Data, params: modelmod.Params = modelmod.STANDARD_PARAMS, min_lists: float = stats.MIN_LISTS,
        lag: float = LAG_DAYS, first: str | None = None, last: str | None = None, log=None) -> Backtest:
    """Backtest jour par jour, de ``first`` à ``last`` inclus (défaut : tous les jours possibles)."""
    window = stats.select(data)
    skill = bool(data.skill and "skill_diff" in data.matches)
    g = modelmod.prepare(window.tournaments, window.entries, window.matches, window.cards, data.skill)
    legal = stats.legal_entries(window, stats.user_pool(data), 0).to_numpy()[window.entries["deck"].notna().to_numpy()]
    day = np.floor(g.day)
    days = np.unique(day)
    if len(g.e_day):
        days = days[days >= np.floor(g.e_day.min()) + TRAIN_DAYS]
    if first:
        days = days[days >= modelmod.day_of(first)]
    if last:
        days = days[days <= modelmod.day_of(last)]

    rows, pairs = [], []
    variance, computed = {}, -np.inf  # la covariance bouge peu : recalculée une fois par semaine
    for c in days:
        now = c - lag + 1.0  # tournois commencés avant la fin de la veille (lag = 1)
        m = modelmod.fit(g, now, params)
        size = len(m.decks)
        lists = modelmod.decayed_counts(g.e_deck, g.e_day, now, params.meta_half_life, params.lookback, len(g.decks), legal)
        recent = np.bincount(m.local, lists, size)
        candidates = np.flatnonzero((recent >= min_lists) & (np.arange(size) > 0))
        if not len(candidates):
            continue
        rate = m.expected()
        order = candidates[np.argsort(-rate[candidates], kind="stable")]

        k = day == c
        a, b = m.local[g.d1[k]], m.local[g.d2[k]]
        other = g.d1[k] != g.d2[k]
        a, b, w, n, s = a[other], b[other], g.wins[k][other], g.n[k][other], g.skill[k][other]
        if not len(a):
            continue
        fair = w - n * (modelmod.sigmoid(s) - 0.5)  # victoires, une fois l'écart de niveau retiré
        wins = np.bincount(a, fair, size) + np.bincount(b, n - fair, size)
        games = np.bincount(a, n, size) + np.bincount(b, n, size)
        loss = lambda q: -(w * np.log(q) + (n - w) * np.log(1 - q)).sum()
        guess = np.where(a == b, 0.0, m.logit[a, b])

        chosen = {"top1": order[:1], "top3": order[:3], "top5": order[:5],
                  "popular": candidates[[np.argmax(m.share[candidates])]], "average": candidates}
        date = (pd.Timestamp("2020-01-01") + pd.Timedelta(days=float(c))).strftime("%Y-%m-%d")
        row = {"date": date, "week": int((c - days[0]) // 7), "games": n.sum(), "top1_deck": m.decks[order[0]], "top1_rate": rate[order[0]],
               "loss": loss(modelmod.sigmoid(guess + s)), "loss_equal": loss(modelmod.sigmoid(s))}
        for key, picked in chosen.items():
            row[f"{key}_w"], row[f"{key}_n"] = wins[picked].sum(), games[picked].sum()
        rows.append(row)
        if c >= computed + 7:
            variance, computed = dict(zip((m.decks[i] for i in order), np.diag(m.covariance(order)))), c
        usual = float(np.median(list(variance.values())))
        pairs.append(pd.DataFrame({"date": date, "week": row["week"], "deck": [m.decks[i] for i in order], "rank": np.arange(1, len(order) + 1),
                                   "rate": rate[order], "var": [variance.get(m.decks[i], usual) for i in order], "wins": wins[order], "n": games[order]}))
        if log:
            log(f"{date} : n° 1 {row['top1_deck']}, prévu {row['top1_rate']:.1%}, {row['top1_w']:.0f} manches gagnées sur {row['top1_n']:.0f}")

    table = pd.DataFrame(rows)
    pairs = pd.concat(pairs, ignore_index=True) if pairs else pd.DataFrame(columns=["date", "week", "deck", "rank", "rate", "var", "wins", "n"])
    slope, noise = fit_calibration(pairs)
    gain = float((table["loss_equal"].sum() - table["loss"].sum()) / table["games"].sum()) if len(table) else np.nan
    return Backtest(table, pairs, summarize(table), slope, noise, gain, skill)


def summarize(days: pd.DataFrame, seed: int = 0) -> pd.DataFrame:
    """Taux réel de chaque stratégie, écart à la moyenne des decks classés et son erreur (bootstrap par semaine)."""
    if days.empty:
        return pd.DataFrame([{"strategy": k, "label": v, "mean": np.nan, "vs_average": np.nan, "se": np.nan, "games": 0} for k, v in STRATEGIES.items()])
    weekly = days.groupby("week")[[f"{k}_{x}" for k in STRATEGIES for x in "wn"]].sum()
    picks = np.random.default_rng(seed).integers(0, len(weekly), (BOOTSTRAP, len(weekly)))

    def ratio(key: str, idx=None) -> np.ndarray:
        w, n = weekly[f"{key}_w"].to_numpy(), weekly[f"{key}_n"].to_numpy()
        if idx is None:
            return w.sum() / n.sum() if n.sum() else np.nan
        with np.errstate(invalid="ignore", divide="ignore"):
            return w[idx].sum(axis=1) / n[idx].sum(axis=1)

    rows = []
    for key, label in STRATEGIES.items():
        spread = np.nanstd(ratio(key, picks) - ratio("average", picks)) if len(weekly) > 1 and key != "average" else np.nan
        rows.append({"strategy": key, "label": label, "mean": ratio(key), "vs_average": ratio(key) - ratio("average"), "se": spread,
                     "games": days[f"{key}_n"].sum()})
    return pd.DataFrame(rows)


def fit_calibration(pairs: pd.DataFrame) -> tuple[float, float]:
    """Pente de l'avance réelle sur l'avance prévue (droite passant par 50 %) et écart-type résiduel, par
    semaine et par deck, au-delà du hasard des manches et de l'incertitude du modèle.

    Sans assez de données, pas de correction : pente 1, écart 0.
    """
    p = pairs[pairs["n"] > 0]
    if len(p.drop_duplicates(["week", "deck"])) < MIN_PAIRS:
        return 1.0, 0.0
    x, n = p["rate"].to_numpy(float) - 0.5, p["n"].to_numpy(float)
    lead = p["wins"].to_numpy(float) - 0.5 * n
    slope = float(np.clip((x * lead).sum() / (n * x * x).sum(), 0.0, 1.0))
    weekly = p.assign(resid=lead - slope * x * n, spread=p["var"].to_numpy(float) * n).groupby(["week", "deck"])[["resid", "n", "spread"]].sum()
    resid, n, var = weekly["resid"].to_numpy(), weekly["n"].to_numpy(), (weekly["spread"] / weekly["n"]).to_numpy()
    extra = (resid**2 - n / 4 - slope**2 * var * n**2).sum() / (n**2).sum()
    return slope, float(np.sqrt(max(extra, 0.0)))


def report(bt: Backtest) -> list[str]:
    """Résumé lisible (commande ``python -m ptcgp backtest``)."""
    d = bt.days
    if d.empty:
        return ["Pas assez de tournois pour un backtest."]
    target = "à joueurs égaux" if bt.skill else "brut"
    lines = [
        f"Backtest : {len(d)} jours, du {d['date'].min()} au {d['date'].max()}, {d['games'].sum():.0f} manches ; taux réel du jour ({target})",
        "",
        f"{'Stratégie':<28}{'Taux réel':>10}{'Écart à la moyenne':>22}{'Manches':>10}",
    ]
    for r in bt.summary.itertuples():
        gap = "" if r.strategy == "average" else f"{r.vs_average * 100:+.1f} pt" + ("" if pd.isna(r.se) else f" ± {r.se * 100:.1f}")
        lines.append(f"{r.label:<28}{r.mean * 100:>9.1f} %{gap:>22}{r.games:>10.0f}")
    top1 = bt.summary.set_index("strategy").loc["top1", "mean"]
    lines += [
        "",
        f"N° 1 : prévu {_pooled(d['top1_rate'] * d['top1_n'], d['top1_n']):.1%} par le modèle, réel {top1:.1%}",
        f"Calibration : avance réelle ≈ {bt.slope:.2f} × avance prévue ; écart résiduel {bt.noise * 100:.1f} pt",
        f"Prévision des matchs : perte logarithmique gagnée {bt.gain * 1e4:.0f} / 10 000 par manche (0 = tous les decks se valent)",
    ]
    return lines
