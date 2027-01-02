# PTCGP Meta Analyzer

[![App en ligne](https://static.streamlit.io/badges/streamlit_badge_black_white.svg)](https://ptcgp-meta-analyzer.streamlit.app)
[![tests](https://github.com/narusly/ptcgp-meta-analyzer/actions/workflows/tests.yml/badge.svg)](https://github.com/narusly/ptcgp-meta-analyzer/actions/workflows/tests.yml)
[![données](https://github.com/narusly/ptcgp-meta-analyzer/actions/workflows/donnees.yml/badge.svg)](https://github.com/narusly/ptcgp-meta-analyzer/actions/workflows/donnees.yml)

Quel deck jouer en classé dans Pokémon TCG Pocket ? L'app répond par **un deck prêt à construire** : ses 20
cartes en français avec leur code, l'énergie à choisir, et les decks contre lesquels il gagne ou perd. Le
choix vient d'un modèle statistique appris sur les résultats publics des tournois Limitless, remis à jour
chaque jour, nouvelles extensions comprises.

**[Ouvrir l'app](https://ptcgp-meta-analyzer.streamlit.app)** (consultable sur téléphone).

![Classement des decks en classé et dans le format « Fusion Double seule », avec intervalles à 90 %](reports/figures/classement.png)

## En bref

**L'app vaut-elle quelque chose ?** Pour chaque jour passé, on a refait le classement avec les seuls
tournois connus la veille, puis compté les manches jouées ce jour-là, à joueurs de même niveau (voir
[Backtest](#backtest-et-calibration)) :

| Si l'on avait joué… | Avril à août 2026 | Septembre à décembre 2026 |
|---|---|---|
| le n° 1 de l'app | 52,9 % | 52,7 % |
| un deck de son top 3 | 52,6 % | 53,1 % |
| un deck de son top 5 | 52,4 % | 53,1 % |
| le deck le plus joué | 52,3 % | 51,7 % |
| la moyenne des decks classés | 51,0 % | 51,0 % |

- **L'avance est réelle, mais modeste** : même le meilleur deck perd près d'une manche sur deux. Une
  manche de Pocket garde une grosse part de hasard (pioche, pile ou face).
- **Les taux annoncés sont proches de la réalité** : l'avance réelle d'un deck vaut 0,8 à 0,9 fois l'avance
  prévue (0,5 dans la première version), et les taux affichés sont corrigés d'autant. Le n° 1, choisi parce qu'il
  est en tête, reste annoncé environ 1 point trop haut : près de 54 % affichés, 52,7 à 52,9 % mesurés.
- **Le type compte** : frapper la faiblesse adverse vaut environ 10 points de victoire.
- **La bonne liste compte un peu** : la liste la plus jouée à l'identique ces derniers jours gagne
  1,0 ± 0,3 point de plus que les autres listes du même deck.
- **Le niveau des joueurs compte** : un deck rare joué par des experts paraît meilleur qu'il n'est. Les
  taux affichés sont ceux d'un joueur moyen.

## Données

| Source | Contenu | Accès |
|---|---|---|
| [Limitless](https://play.limitlesstcg.com) | Tournois Pocket : decklists, archétypes, résultats de chaque match | [API publique](https://docs.limitlesstcg.com/developer), sans clé (50 requêtes / 5 min) |
| [flibustier/pokemon-tcg-pocket-database](https://github.com/flibustier/pokemon-tcg-pocket-database) | Toutes les cartes et extensions | Fichiers JSON, licence MIT |
| [Limitless, fiches de cartes](https://pocket.limitlesstcg.com/cards) | Type, PV et faiblesse des cartes trop récentes pour la base | Une page par carte, une par seconde, gardée en cache |
| [Poképédia](https://www.pokepedia.fr) | Noms français officiels de toutes les cartes Pocket | API MediaWiki, licence CC BY-NC-SA 3.0 |
| [TCGdex](https://tcgdex.dev) | Noms français des cartes (jusqu'à B2a), en secours | API publique, sans clé |

Trois formats Limitless sont téléchargés : le **standard**, **CUSTOM** (règles maison) et **NOEX** (sans
ex), soit 400, 146 et 11 tournois du 23 août au 20 décembre 2026. Un tournoi n'est retenu qu'une fois
terminé (il a un vainqueur et tous ses matchs ont un résultat), puis lu depuis le cache local (`data/raw/`, non versionné). Pour les
formats non standard, la fiche `details` est aussi gardée : cartes bannies, tournoi Dual Deck. Les tables
ne gardent que les 120 jours précédant le tournoi le plus récent.

**Mise à jour automatique.** Chaque matin (05:17 UTC, souvent quelques heures plus tard quand GitHub est
chargé), une GitHub Action télécharge les nouvelles cartes et les nouveaux tournois, reconstruit les
tables (niveau des joueurs compris), refait le backtest, vérifie que l'analyse tourne, puis publie les
tables sur la branche [`data`](https://github.com/narusly/ptcgp-meta-analyzer/tree/data), réécrite en un
seul commit : la branche `main` ne contient que le code. Un push qui change le calcul relance aussitôt la
même mise à jour. L'app en ligne relit toutes les 10 minutes `version.txt`, réécrit à chaque publication,
et ne recharge les tables que s'il a changé, sans redémarrage. Son point d'entrée
(`streamlit_app.py`) fait de même avec le code : un push prend effet à la visite suivante. Comme Streamlit Community Cloud endort une
app restée 12 h sans visite, une seconde Action (`reveil.yml`) l'ouvre toutes les 3 h dans un navigateur
sans écran (`scripts/reveil.py`, Playwright) et clique sur le bouton de réveil si besoin. Le cache brut
reste dans le cache privé de GitHub Actions ; s'il expirait, l'Action retéléchargerait 120 jours de
tournois (environ 2 h 30) sans rien casser.

**Le jour d'une nouvelle extension.** Une carte inconnue rendrait injouables toutes les listes qui la
jouent, et cacherait les nouveaux decks. Trois niveaux l'évitent : la liste complète des cartes de la base
(`cards.json`), disponible dès la sortie ; les fiches de Limitless pour les types et faiblesses, que la
base n'ajoute parfois qu'une semaine plus tard ; et, si la base est en retard, les cartes vues dans les
decklists elles-mêmes. Pour C2 (16 décembre 2026), 494 des 890 premières decklists jouaient une des 132
nouvelles cartes : toutes sont reconnues, avec leur nom français.

**Pseudos des joueurs.** Dans les tables, chaque pseudo devient un identifiant propre au tournoi
(`p0001`, `p0002`… dans l'ordre du classement), et les réponses brutes de l'API ne sont jamais publiées.
Le [niveau des joueurs](#niveau-des-joueurs), lui, a besoin de reconnaître un joueur d'un tournoi à
l'autre : il se calcule pendant la mise à jour, sur le cache brut privé, et les tables ne gardent que
l'écart de niveau entre les deux adversaires de chaque match (`skill_diff`, arrondi au centième), ni
pseudo ni niveau individuel. C'est une pseudonymisation, pas un anonymat (les classements restent
publics sur Limitless), mais les pseudos ne sont pas recopiés en masse et nos tables ne disent pas
qui a joué quoi d'un tournoi à l'autre.

### Tables produites (`data/processed/`)

| Fichier | Une ligne par | Colonnes principales |
|---|---|---|
| `sets.csv` | extension | code, nom (en, fr), date de sortie |
| `prints.csv` | impression (extension + numéro) | `card_id`, nom français, rareté, PV, type, faiblesse, retraite |
| `cards.csv` | carte | `card_id`, nom français, type (deux pour certains Pokémon de C2 : `fire/psychic`), extensions où l'obtenir (`sets`) |
| `tournaments.csv` | tournoi | date, format Limitless, joueurs, contrôle des bilans, Dual Deck, **format détecté** (`format_id`), réserve déduite |
| `formats.csv` | format à règles spéciales | nom, extensions, sans ex, 1 exemplaire par carte, tournois, joueurs |
| `format_cards.csv` | carte permise en plus dans un format | `format_id`, `card_id`, listes qui la jouent |
| `archetypes.csv` | archétype | identifiant et nom donnés par Limitless |
| `entries.csv.gz` | joueur inscrit | archétype, bilan, classement, énergies du deck |
| `deck_cards.csv.gz` | carte d'une decklist | `card_id`, nombre d'exemplaires |
| `matches.csv.gz` | match | joueurs, archétypes, vainqueur, manches gagnées, écart de niveau des joueurs (`skill_diff`) |
| `skill.json` | – | niveau des joueurs : σ retenu, gain de prévision (aucune donnée individuelle) |
| `calibration.json` | – | backtest : taux réel par stratégie, correction des taux affichés |
| `version.txt` | – | date et numéro de la publication (l'app en ligne y voit qu'une mise à jour est sortie) |

## Trois choix qui comptent

**Regrouper les impressions d'une même carte.** Une carte peut exister en plusieurs versions
(illustrations alternatives, rééditions), qui jouent toutes pareil. Le nom du fichier image contient
l'identifiant interne du jeu, commun à toutes ces versions : les 6 impressions de Mega Altaria ex
partagent `PK_011840`. Les statistiques ne suffiraient pas : les Mentali B3a-020 et C1-060 ont les mêmes
PV, type, faiblesse et retraite, mais ce sont deux cartes différentes. Résultat : 4 723 impressions,
2 573 cartes. C'est ce regroupement qui permet de filtrer par extension : une carte reste jouable si au
moins une de ses versions vient d'une extension autorisée.

**Lire correctement les résultats.** L'API code le vainqueur d'un match par le nom du joueur, 0 pour
un nul et -1 pour une double défaite ; une ligne sans adversaire est une exemption. Ce codage a été
vérifié en recalculant le bilan de chaque joueur : il est identique à celui affiché par Limitless pour
99,5 % des joueurs. Ce contrôle est refait à chaque construction (colonne `records_ok`). Seuls les vrais
matchs, gagnés ou nuls, servent aux matchups. Les tournois **Dual Deck** (chaque joueur inscrit deux
decks) sont écartés : un joueur n'y a pas un archétype unique.

**Déduire les règles d'un tournoi de ses decklists.** Limitless ne publie pas la réserve de cartes d'un
tournoi CUSTOM. On la reconstitue, puis on regroupe les tournois qui suivent les mêmes règles (voir
[Formats à règles spéciales](#formats-à-règles-spéciales)).

## Méthode statistique

Deux modes :

- **Classé** : des parties en une manche contre des adversaires au hasard, avec la méta des tournois
  standard. Tes extensions et tes promos ne filtrent que ton deck ; tes adversaires gardent la vraie
  méta.
- **Règles pour tout le monde** : on se place dans un format détecté (Fusion Double seule, De A1 à
  A3b…). Ses tournois donnent la méta, puisque tout le monde y joue avec les mêmes cartes.

Le calcul est le même dans les deux cas :

1. **Archétypes.** Limitless écrit parfois le même deck dans deux ordres (« Mega Greninja ex Greninja
   ex » et « Greninja ex Mega Greninja ex »). L'identifiant est découpé en Pokémon + version puis trié,
   ce qui fusionne ces doublons. Les tournois dont les bilans recalculés ne collent pas (moins de 95 %)
   sont écartés : ce sont des tournois par équipes que l'API classe en format standard.
2. **Unité d'observation : la manche.** Chaque manche d'un match en deux manches gagnantes compte ; un
   match sans détail vaut une manche ; un nul vaut une demi-victoire.
3. **Un modèle pour tous les duels** (`model.py`). Pour une manche entre les decks i et j, à niveau de
   joueur connu (voir [Niveau des joueurs](#niveau-des-joueurs)) :

   logit P(i gagne) = (θi − θj) + Σ u(p, q) + g · (avantage de type) + e(i, j) + (écart de niveau)

   - θ : force générale du deck ;
   - u(p, q) : effet du face-à-face des Pokémon p et q. Deux decks bâtis sur le même Pokémon partagent
     ce qu'on apprend de l'un et de l'autre ;
   - g : ce que vaut le fait de frapper la faiblesse adverse, appris sur les données ;
   - e(i, j) : ce que ce duel précis a de particulier.

   Chaque terme a un a priori gaussien centré sur 0 : un deck rare reste près de 50 % tant qu'il n'a pas
   fait ses preuves. C'est un **processus gaussien** sur les duels, résolu par la méthode de Newton
   (approximation de Laplace) et par gradient conjugué, avec des produits de matrices decks × decks : 0,3 s
   pour 192 decks et 6 000 duels.
4. **Le passé s'oublie peu à peu.** Un résultat perd la moitié de son poids en 60 jours, la popularité d'un
   deck en 14 jours. Rien n'est coupé net à la sortie d'une extension : les anciens decks gardent leur
   acquis, les nouveaux entrent dès leurs premiers tournois. Dans un format spécial, aux règles fixes,
   l'oubli est bien plus lent (un an).
5. **Taux de victoire attendu** : moyenne des duels d'un deck, pondérée par la popularité actuelle des
   decks adverses (miroir à 50 %). Un deck n'est classé que s'il a au moins 8 listes jouables récentes.
6. **Incertitude** : la covariance a posteriori de tous ces taux (duels et popularité) donne, par 4 000
   tirages, un intervalle à 90 % et la probabilité que chaque deck soit le meilleur.
7. **Correction par le backtest** : l'avance de chaque deck sur 50 % est multipliée par la pente mesurée
   sur les jours passés (voir [Backtest](#backtest-et-calibration)).
8. **Groupe de tête** : le n° 1 et les decks qui font mieux que lui dans au moins un tirage sur trois.

**Réserve de ton deck.** Une liste est jouable si chacune de ses cartes existe dans une extension
cochée. Les 7 dresseurs vendus en boutique (Poké Ball, Recherches Professorales, Potion, Vitesse +,
Scrute Main, Pokédex, Carton Rouge) sont toujours permis. Les **promos d'événement** ne le sont que sur
demande, car beaucoup sont des récompenses d'événements passés ; sans elles, 26 450 listes standard sur
27 378 restent jouables. Comme les decks de méta mélangent beaucoup d'extensions, une **tolérance** accepte
les listes auxquelles il manque quelques exemplaires, en signalant les cartes à trouver ou à remplacer.

**Liste conseillée (les 20 cartes).** C'est la liste la plus jouée à l'identique ces derniers jours
(demi-vie de 5 jours, sur 21 jours, par au moins 5 joueurs), avec les énergies choisies par ses joueurs.
Plusieurs règles ont été comparées sur les semaines passées, à adversaire et niveau égaux :

| Liste conseillée | Écart aux autres listes du même deck |
|---|---|
| **La plus jouée ces derniers jours** | **+1,0 pt ± 0,3** |
| La plus jouée en 90 jours | +0,6 pt ± 0,3 |
| Celle au meilleur taux observé (estimation prudente) | +0,6 pt ± 0,5 |
| Celle au meilleur taux observé (estimation confiante) | +0,4 pt ± 0,6 |

Chercher « la meilleure liste » par ses résultats n'apporte donc rien de sûr : entre deux listes d'un même
deck, les écarts restent du même ordre que le hasard. Copier ce que les bons joueurs viennent d'adopter
marche mieux.

### Niveau des joueurs

Un taux de victoire mélange la force du deck et le niveau de ceux qui le jouent. Pour les séparer, on
suit chaque joueur d'un tournoi à l'autre avec un filtre de Kalman approché, dans l'esprit de Glicko :
pour une manche entre le joueur a (deck d) et le joueur b (deck e),
logit P(a gagne) = (θd + Ra) − (θe + Rb), où R est le niveau du joueur et θ la force du deck (propre
au standard, au sans ex, ou à chaque tournoi CUSTOM). A priori, R ~ N(0, σ²) pour un nouveau joueur et
θ ~ N(0, 0,3²) pour un nouveau deck. Les tournois sont parcourus dans l'ordre : après chacun, un pas de
Newton avec l'a priori met à jour les decks (miroirs exclus), puis les joueurs, et la variance de
chacun baisse avec l'information accumulée ; entre deux tournois, elle remonte lentement (σ² en un an
pour un joueur, 0,3² en 60 jours pour un deck). L'écart publié pour un match est celui d'**avant** le
tournoi : il n'utilise aucun résultat postérieur.

σ est choisi en prévoyant chaque tournoi avec les niveaux d'avant (perte logarithmique par manche, hors
quatre premières semaines). Sur 470 tournois et 3 382 joueurs (`python -m ptcgp build`) :

| σ (logit par manche) | 0 (decks seuls) | 0,2 | **0,3** | 0,4 | 0,5 | 0,8 |
|---|---|---|---|---|---|---|
| Perte logarithmique | 0,6899 | 0,6820 | **0,6820** | 0,6827 | 0,6837 | 0,6874 |

Gain face aux decks seuls : 0,0079 par manche [0,0069 ; 0,0090] (IC 95 %, bootstrap sur les tournois). Un joueur à +1 σ gagne environ 57 % de ses manches
contre un joueur moyen, à deck égal. Si connaître les joueurs n'aidait pas à prévoir, σ = 0 et aucune
correction ne serait faite. Avoir déjà beaucoup joué un deck, en revanche, n'a aucun effet mesurable.

### Backtest et calibration

Pour chaque jour, le classement est refait avec les seuls tournois commencés avant ce jour, puis jugé sur
les manches du jour, corrigées du niveau des joueurs. Chaque manche ne sert de test qu'une fois
(`python -m ptcgp backtest`) :

| Stratégie | 23 mai – 22 août (117 637 manches) | 20 septembre – 20 décembre (57 072 manches) |
|---|---|---|
| Le n° 1 de l'app | 52,9 % (+1,9 pt ± 0,5) | 52,7 % (+1,7 pt ± 0,4) |
| Un deck de son top 3 | 52,6 % (+1,7 pt ± 0,3) | 53,1 % (+2,1 pt ± 0,3) |
| Un deck de son top 5 | 52,4 % (+1,4 pt ± 0,2) | 53,1 % (+2,1 pt ± 0,4) |
| Le deck le plus joué | 52,3 % (+1,3 pt ± 0,5) | 51,7 % (+0,7 pt ± 0,6) |
| La moyenne des decks classés | 51,0 % | 51,0 % |

Entre parenthèses : écart à la moyenne des decks classés, avec son erreur type (bootstrap par semaine). Les réglages du
modèle ont été choisis sur la seconde période ; la première n'avait jamais servi.

**Un piège évité : juger seulement les decks « assez joués ».** Un deck qui gagne avance dans le tableau et
joue plus de manches. Ne garder que les decks d'au moins 30 manches, comme le faisait la première version
de ce backtest, sélectionne donc ceux qui ont gagné. Il en sortait une fausse conclusion (« le deck le plus
joué fait moins bien que le hasard »). Ici, on additionne toutes les victoires et toutes les manches, sans
seuil.

**Calibration.** L'avance réelle d'un deck sur 50 % vaut 0,8 à 0,9 fois l'avance prévue ; les taux affichés sont
corrigés de ce facteur, remesuré à chaque mise à jour sur les derniers mois (`calibration.json`).

### Ancien et nouveau modèle

La première version coupait les données à la sortie de chaque extension, puis combinait un modèle de
Bradley-Terry et un lissage bêta-binomial de chaque duel. Les réglages du nouveau modèle ont été choisis
sur les tournois d'août à décembre 2026. Il a ensuite été jugé **une seule fois** sur les tournois
d'avril à août, jamais utilisés pour le mettre au point :

| Sur 92 jours jamais vus | Ancien, mis à jour chaque semaine | Ancien, mis à jour chaque jour | **Nouveau** |
|---|---|---|---|
| Prévision des matchs (perte logarithmique gagnée, pour 10 000 manches) | 29 | 52 | **105** |
| Avance réelle / avance prévue (1 = taux annoncés justes) | 0,50 | 0,50 | **0,79** |
| Taux réel du n° 1 | 53,2 % ± 0,6 | 52,8 % ± 0,6 | 53,0 % ± 0,4 |
| Taux réel du top 3 | 51,8 % ± 0,5 | 52,7 % ± 0,3 | 52,7 % ± 0,3 |

Le nouveau modèle prédit donc bien mieux qui bat qui, et ses taux sont plus justes. En revanche, son n° 1 ne
gagne pas plus souvent que celui de l'ancien (écart avec la version hebdomadaire : −0,2 pt ± 0,5 ; −0,4 pt ± 0,3
en réunissant les deux périodes) : les
meilleurs decks se tiennent de trop près pour qu'un meilleur calcul les départage. Ce qui change pour le
joueur, ce sont les nouveaux decks pris en compte tout de suite, les bons et mauvais duels, et des taux
auxquels on peut se fier.

## Formats à règles spéciales

Le jeu propose parfois des modes où la restriction vaut pour tout le monde (« Extension utilisable :
Fusion Double », avec quelques cartes permises en plus). Des tournois CUSTOM de Limitless reproduisent
ces règles. Pour chaque tournoi CUSTOM ou NOEX d'au moins 8 decklists :

1. **Extensions utilisées.** Couverture gloutonne des cartes jouées : d'abord par les extensions
   normales, puis par les compilations (les Booster de Luxe A4b et B4b ne contiennent que des
   réimpressions et « expliqueraient » sinon à eux seuls dix extensions). Une extension n'est retenue
   que si elle apporte au moins 4 cartes jouées qui n'existent pas aussi en promo. Une extension dont
   toutes les cartes jouées se trouvent déjà ailleurs dans la réserve est retirée. Les cartes restantes
   sont les **cartes permises en plus** (souvent des promos).
2. **Restriction réelle.** Une extension non retenue est **absente** si ses cartes (hors réserve, hors
   ex) sont nettement moins jouées que dans le standard de la même période : test binomial unilatéral,
   p < 10⁻⁶ (environ 2 600 tests), et taux observé inférieur au tiers du taux standard. Les extensions
   d'une même série sont aussi testées ensemble. Une extension sortie depuis moins de 7 jours n'est pas
   testée. Deux règles se lisent aussi dans les listes : **aucun ex** (parmi ceux de la réserve) et
   **un seul exemplaire par carte**.
3. **Garde-fou.** Une vraie restriction par extension laisse, dans chaque série, une suite sans trou
   (A1 à A3b, C1 seule, série B). Un trou trahit une autre règle, sur les Pokémon ou les types :
   « Unova Unleashed » (B2a et B3a absentes entre B1 et B4a) n'est donc pas pris pour un format.
4. **Regroupement.** Un tournoi restreint rejoint le format compatible le plus proche, fondé par un
   tournoi plus grand ; sinon il en fonde un. Les tournois CUSTOM à réserve complète sont écartés : leur
   règle (Dual Deck, mono-type, sans pile ou face…) ne se voit pas dans les decklists.

Sur 157 tournois CUSTOM et NOEX, 27 forment 9 formats, tous conformes au nom de leurs tournois :

| Format détecté | Tournois | Joueurs | Meilleur deck [IC 90 %] | P(meilleur) |
|---|---|---|---|---|
| Toutes les extensions · sans ex (ex. Godzly Spooktacular Tournament) | 12 | 656 | Charmillon Papinox (B4) : 57,0 % [52,0 ; 62,1] | 39 % |
| De A1 à A3b (ex. PMPT THROWBACK SERIES - A3b) | 4 | 353 | Dracaufeu-ex Nymphali-ex : 53,2 % [50,8 ; 55,5] | 39 % |
| De A1 à A2b (ex. PMPT THROWBACK SERIES - A2b & More) | 1 | 321 | Giratina-ex Darkrai-ex : 54,6 % [52,7 ; 56,4] | 79 % |
| Série A (A1 à A4b) (ex. PMPT THROWBACK SERIES - FINALE) | 2 | 307 | Tokorico-ex Pikachu-ex : 52,2 % [48,6 ; 55,7] | 42 % |
| De A1 à A1a (ex. PMPT THROWBACK SERIES - A1 & A1a) | 1 | 306 | Dracaufeu-ex Sulfura-ex : 52,0 % [47,8 ; 56,3] | 34 % |
| Fusion Double (C1) seule (ex. PMPT #51 - DUAL FUSION ONLY) | 1 | 303 | Méga-Mewtwo X-ex Mew-ex : 52,0 % [49,6 ; 54,5] | 25 % |
| Toutes les extensions · 1 exemplaire par carte (ex. PMPT SINGLETON SPECIAL) | 1 | 169 | Méga-Ténéfix-ex Méga-Absol-ex : 53,9 % [49,1 ; 58,8] | 41 % |
| Toutes les extensions · sans ex · 1 exemplaire par carte (ex. Lagoon Gym Leader Challenge) | 4 | 131 | moins de 3 decks à 8 listes ou plus | – |
| Série B (B1 à B4b) (ex. Yosh Tournament B Series Only) | 1 | 92 | moins de 3 decks à 8 listes ou plus | – |

Cas écartés à raison : « 1 Ex Challenge » (peu d'ex, mais aucune extension interdite), « B Block
Mayhem » (22 listes sur 23 jouent des dresseurs de la série A : seule la série des Pokémon est
restreinte), « Tiny Titans » (Pokémon de base à 100 PV maximum).

### Événement en cours

Un événement du jeu (« Combats restreints C1 & Légende des Océans d'Argent », du 1er au 15 janvier 2027) peut
commencer avant le premier tournoi joué avec ses règles. Sa réserve de cartes, annoncée par le jeu, est
écrite dans `events.py`, et l'app propose l'événement tant qu'il dure :

- **Duels** : les tournois spéciaux dont la réserve tient dans celle de l'événement (ici « Fusion Double
  seule », 303 joueurs) comptent en plein ; les tournois standard joués depuis la sortie de C1 s'y ajoutent.
- **Adversaires** : une estimation, pour moitié ces tournois spéciaux, pour moitié les decks joués en standard
  depuis la sortie de C2 dont les Pokémon principaux sont permis. Elle ne pèse que 50 joueurs, ce qui élargit
  les intervalles.
- **Deck conseillé** : au moins 8 listes sans carte interdite. Dès que des tournois aux mêmes règles réunissent
  50 joueurs, eux seuls donnent la popularité des decks.

Le standard aide-t-il à prévoir un format restreint ? Sur 12 tournois spéciaux d'au moins 60 joueurs (5 664
matchs), il prédit les duels un peu mieux que 50/50 (+22 ± 10 de log-vraisemblance), loin derrière les autres
matchs du même tournoi (+88, en validation croisée). Le classement d'un événement sans tournoi reste donc
fragile. Au 2 janvier, Méga-Mewtwo X-ex Mew-ex est en tête avec 51,9 % [48,4 ; 55,6], et reste entre 51 et 54 %
quand on double la part d'un des decks courants (avant la correction du backtest) ; Pikachu-ex Pohmarmotte
passe de 47 à 56 % selon que les adversaires viennent du tournoi C1 ou du standard.

## Noms français

Toutes les cartes ont leur nom français officiel, avec la version à chercher en jeu. La source principale
est [Poképédia](https://www.pokepedia.fr) : sa page de chaque extension Pocket liste toutes les cartes,
numéro par numéro (« Évoluroc (Fusion Double 123) »). Les pages sont relues à chaque mise à jour par l'API
MediaWiki (une requête par seconde). À défaut viennent TCGdex (A1 à B2a), les traductions plausibles de
la base de cartes (elle contient des erreurs, comme Mega Sceptile ex traduit « Feunnec », écartées), puis
une reconstruction à partir de l'espèce (« Mega Greninja ex » → « Méga-Amphinobi-ex »). Sur les 2 116
impressions que Poképédia et TCGdex nomment tous deux, une seule diffère (Debugant / Débugant).

## Interface

[En ligne](https://ptcgp-meta-analyzer.streamlit.app), ou en local avec `python -m ptcgp app`
(http://localhost:8501) :

- **En haut, la réponse** : le deck conseillé, ses 20 cartes en français avec la version à chercher en jeu
  (« B1-102 », « P-A-005 »), l'énergie à choisir, la liste à copier, les decks courants qu'il bat et ceux
  qu'il craint. Les deux decks suivants sont à un clic. Un encadré signale une extension toute récente.
- **Plus bas, dans des onglets** : le classement complet avec ses intervalles, tous les duels du deck
  affiché, ses autres listes (cartes qui changent), la fiabilité mesurée par le backtest, et les tournois
  utilisés.
- **Pendant un événement à cartes restreintes** : un bouton mène au deck à y jouer, avec les cartes permises.
- **Panneau de gauche** (replié) : mode classé, événement ou format spécial, extensions de ton deck, promos
  d'événement, cartes manquantes acceptées.

## Limites

- La méta des tournois sert de substitut à celle du classé, qui n'est pas publique.
- Avec la tolérance, le taux affiché est celui des listes d'origine : remplacer des cartes peut le
  faire baisser.
- Un format spécial repose souvent sur un ou deux tournois : ses intervalles sont larges, et un format
  tout neuf n'a aucune donnée.
- Un nouvel événement doit être ajouté à la main dans `events.py` : le jeu ne publie pas ses règles sous une
  forme lisible par un programme.
- Les règles qui ne portent pas sur les extensions (types, Pokémon seulement, PV) ne sont pas détectées.
- Les tournois Dual Deck sont écartés, alors que leurs appariements disent quel deck a joué chaque manche
  (55 tournois dans les tables actuelles) : une piste pour plus tard.
- Le niveau d'un joueur ne se voit que dans ses tournois Limitless : un nouveau venu compte comme un
  joueur moyen. Le taux affiché est celui d'un joueur moyen, pas le tien.
- Dans les premiers jours d'une extension, les nouveaux decks ont peu de matchs : ils restent près de 50 %
  jusqu'à ce qu'ils aient fait leurs preuves.
- La correction du backtest est mesurée sur le standard, et appliquée telle quelle aux formats spéciaux.
- Les chiffres de ce README datent du 22 décembre 2026 ; l'app, elle, suit la méta chaque jour.

## Utilisation

```bash
git clone https://github.com/narusly/ptcgp-meta-analyzer && cd ptcgp-meta-analyzer
pip install -e ".[dev]"             # ou ".[app]" pour l'interface seule
python -m ptcgp update              # cartes + tournois des 120 derniers jours + tables et formats
python -m ptcgp build               # reconstruit les tables depuis le cache, sans réseau
python -m ptcgp app                 # interface Streamlit en local
python -m ptcgp stats               # classement pour le classé, et la liste conseillée du premier
python -m ptcgp stats --sets C1,B4b --tolerance 2   # seulement Dual Fusion et le Deluxe Pack
python -m ptcgp stats --event-promos                # avec les promos d'événement
python -m ptcgp formats             # formats à règles spéciales détectés
python -m ptcgp stats --format C1   # classement dans le format « Fusion Double seule »
python -m ptcgp backtest            # le deck conseillé gagnait-il les tournois du jour ? (calibration.json)
python -m ptcgp backtest --compare  # idem, avec et sans le niveau des joueurs
python -m ptcgp figures             # figure du README (reports/figures/classement.png)
pytest -q
```

## Crédits

Données de tournois : [Limitless TCG](https://play.limitlesstcg.com). Données de cartes :
[flibustier/pokemon-tcg-pocket-database](https://github.com/flibustier/pokemon-tcg-pocket-database).
Noms français : [Poképédia](https://www.pokepedia.fr) (licence CC BY-NC-SA 3.0) et [TCGdex](https://tcgdex.dev).
Projet non officiel, sans lien avec The Pokémon Company,
Creatures, GAME FREAK ou DeNA.
