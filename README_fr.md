# DDR EXTREME オムニミックス — Édition PS2 (Fork Djkawada)

![オムニミックス](assets/omnimix_badge.png)

[English](README.md) | [Français](README_fr.md)

Pour soutenir ce fork, vous pouvez m'offrir un café ici : [https://buymeacoffee.com/pierrejapq](https://buymeacoffee.com/pierrejapq) *(projet original par Alberttrujishoo : [ko-fi.com/alberttrujishoo](https://ko-fi.com/alberttrujishoo))*

Application autonome qui crée **`DDR_EXTREME_OMNIMIX.iso`** (**189 chansons** = 111 de *DDR EXTREME JP* + 78 de *DDRMAX JP* et *DDRMAX2 JP*) en utilisant **uniquement vos propres copies ISO PS2**.

- `SLPM_653.58` — DDR EXTREME JP (111 chansons de base)
- `SLPM_621.54` — DDRMAX JP (34 chansons ajoutées)
- `SLPM_652.77` — DDRMAX2 JP (44 chansons ajoutées)

## Select Music — Filtres de tri & contrôles

![Cycle des filtres de tri : DEFAULT, ABC, BPM, SORT FEET](assets/sort_filters.png)

Changez de mode de tri à la volée avec **Start (maintenu)** ou **Croix (`X`)** — **plus de dossiers vides, plus de popup cassé et plus de coupure audio** :

- **Badge permanent du filtre actif** affiché dans le bandeau supérieur de *Select Music* (`x=77, y=-202`, centré entre `// Select Music` et `++ / 99`) pour voir en permanence si `ABC`, `BPM` ou `SORT FEET` est actif.
- **`SORT FEET` (difficulté 1–10 pieds)** remplace le mode `PLAYER'S BEST` inutilisé (`0x16B588`) et son étiquette (`FILEDATA id 570[34]`) : trie les 189 chansons selon **Heavy SP** (repli automatique sur **Challenge SP** pour les 19 titres `*3` de MAX2), tout en conservant les vraies notes `Beginner`.
- **Touche Croix (`X`) redirigée vers le cycle de filtres** (`0x15AE6C`, `0x15AE98`) avec la coupure de preview neutralisée (`0x15BFE0`) : appuyer sur `X` change de filtre sans couper la musique.
- **Dossiers `SERIES` vides supprimés** (mode 8 retiré du cycle : `DEFAULT → ABC → BPM → SORT FEET`).
- **Popup vide `FOLDER SELECT` / `LibraryData` / `- NO DATA. -` désactivé** (`0x15D988`, `0x15D684`, `0x15C130/0x15C134`).

## Toutes les améliorations de ce fork (`Djkawada/DDR-Extreme-Omnimix-PS2`)

En plus de la v1.0 du projet original [Alberttrujishoo/DDR-Extreme-Omnimix-PS2](https://github.com/Alberttrujishoo/DDR-Extreme-Omnimix-PS2) :

1. **Correction critique — débordement `TCB_BLK_A/B` (`0x11C940`, `0x11C9E8`)** : les bornes des boucles d'effacement passent de `0x200` à `0x1FC` (`TCB_SLOT_CAP - 4`) afin que la queue déroulée de 4 écritures n'écrase plus l'en-tête de `TCB_BLK_B` (`0x3F1010..0x3F101F`).
2. **Suppression complète du dialogue carte mémoire au démarrage (`0x1BDC7C`)** : la branche `beqz a0, 0x1bdcb0` est forcée en saut inconditionnel `b 0x1bdcb0` (état 13). Plus aucun rectangle bleu vide au démarrage, même **sans carte mémoire** ou avec une carte vierge.
3. **Menu principal épuré (style arcade)** :
   - Masque `DIET MODE`, `LESSON MODE`, `RECORDS`, `INFORMATION` et `CREDITS`.
   - Conserve `GAME MODE`, `TRAINING MODE`, `EDIT MODE`, `OPTIONS` et `ENDLESS MODE`.
   - Recentrage vertical automatique, navigation Haut/Bas mise à jour et suppression des badges `NEW!` clignotants (`0x18FDE4: nop`).
4. **Habillage japonais *Omnimix* généré automatiquement** (aucun asset protégé dans ce dépôt) :
   - Badge **`オムニミックス`** ajouté en haut au centre du logo titre/menu (`FILEDATA id 569[8]`).
   - Texte **`DDR オムニミックス`** en remplacement de *DanceDanceRevolution* sur le pied de page partagé (`FILEDATA id 566[18]`, icône 4 flèches d'origine conservée) sur *Select Style*, *Select Difficulty*, *Select Music* et *Select Course*.
   - Nécessite la police `/usr/share/fonts/noto-cjk/NotoSansCJK-Black.ttc` (ignoré proprement si absente).
5. **Nom d'ISO par défaut** : `./DDR_EXTREME_OMNIMIX.iso`.
6. **Tri par difficulté (`SORT FEET`), filtres épurés & badge permanent** *(détaillé ci-dessus)* : code cave `0x1695B8` accroché en `0x15FFA0` utilisant la table de sprites native `570[34]` (slot `0x3B`).

## Prérequis

- Python **3.10+**
- Dépendances (`requirements.txt`) : `capstone`, `numpy`, `pillow`
- **~2 Go d'espace libre** à destination

## Installation

```bash
python3 -m pip install -r requirements.txt
```

## Utilisation

```bash
python3 build_omnimix.py \
  --extreme "Dance Dance Revolution Extreme (Japan).iso" \
  --max "DDRMAX - Dance Dance Revolution 6th MIX (Japan).iso" \
  --max2 "DDRMAX2 - Dance Dance Revolution 7th MIX (Japan).iso" \
  -o "DDR_EXTREME_OMNIMIX.iso"
```

> **Astuce pour DDRMAX JP (`SLPM_621.54`)** : si votre dump est au format CD-ROM `.bin`/`.cue` (`MODE2/2352`), convertissez-le d'abord en ISO 2048 octets avant de lancer le builder.

### Options principales

| Option | Description |
|---|---|
| `--extreme ISO` | ISO de *DDR EXTREME JP* (`SLPM_653.58`) |
| `--max ISO` | ISO de *DDRMAX JP* (`SLPM_621.54`) |
| `--max2 ISO` | ISO de *DDRMAX2 JP* (`SLPM_652.77`) |
| `-o`, `--output CHEMIN` | ISO de sortie (défaut : `./DDR_EXTREME_OMNIMIX.iso`) |
| `--arcade-dir DOSSIER` | Dossier optionnel avec les 4 PNG (`ready.png`, `here we go.png`, `cleared.png`, `failed.png`) |
| `--debug` | Affiche la trace complète en cas d'erreur |

## Vérification

- **PCSX2 v2.9.249** (Linux, BIOS japonais `SCPH-70000`, rendus `Vulkan` et `Software`, **sans carte mémoire** et **sans `.pnach`**) : boot direct sur `WARNING` → intro → logo `オムニミックス` → menu épuré à 5 entrées → `Select Music` avec les 189 chansons à **60 FPS / 100 %**.
- **Vraie PS2** (SSD interne APA injecté via `hdl_dump` en `SLPM_653.58` / `*u4`, lancé via OPL / HDLoader) : **fonctionnement confirmé**.

## Légalité & Licence

- Ce dépôt **ne contient aucune ISO, audio, image, vidéo ou chart des jeux originaux**.
- Vous devez utiliser vos propres copies obtenues légalement à partir de vos disques originaux.
- Le code du builder est distribué sous licence **MIT** (voir `LICENSE`).
