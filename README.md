# DDR EXTREME オムニミックス — PS2

![オムニミックス](assets/omnimix_badge.png)

[English](README.md) | [Français](README_fr.md)

If you want to support this fork, you can buy me a coffee here: [https://buymeacoffee.com/pierrejapq](https://buymeacoffee.com/pierrejapq) *(original project by Alberttrujishoo: [ko-fi.com/alberttrujishoo](https://ko-fi.com/alberttrujishoo))*

Self-contained builder that generates **`DDR_EXTREME_OMNIMIX.iso`** (**189 playable songs** = 111 from *DDR EXTREME JP* + 78 from *DDRMAX JP* and *DDRMAX2 JP*) using **only your own PlayStation 2 ISO dumps**.

- `SLPM_653.58` — DDR EXTREME JP (111 base songs)
- `SLPM_621.54` — DDRMAX JP (34 added songs)
- `SLPM_652.77` — DDRMAX2 JP (44 added songs)

## What this fork improves

1. **Critical fix — `TCB_BLK_A/B` clear loop tail overflow (`0x11C940`, `0x11C9E8`)**  
   Patches the loop limits from `0x200` to `0x1FC` (`TCB_SLOT_CAP - 4`) so the 4-word unrolled tail no longer wipes `TCB_BLK_B`'s header (`0x3F1010..0x3F101F`).
2. **Complete boot Memory Card dialog bypass (`0x1BDC7C`)**  
   Forces `beqz a0, 0x1bdcb0` to unconditional `b 0x1bdcb0` (state 13), completely skipping the empty cyan dialog when booting with no memory card or an unformatted card.
3. **Clean arcade main menu**  
   - Hides `DIET MODE`, `LESSON MODE`, `RECORDS`, `INFORMATION`, and `CREDITS`.
   - Keeps `GAME MODE`, `TRAINING MODE`, `EDIT MODE`, `OPTIONS`, and `ENDLESS MODE`.
   - Vertically re-centers the visible items, updates Up/Down navigation loops, and removes the stray blinking `NEW!` badges (`0x18FDE4: nop`).
4. **Custom Japanese *Omnimix* branding**  
   - Composites [`assets/omnimix_badge.png`](assets/omnimix_badge.png) (**`オムニミックス`**, 100% original transparent asset) at the top center of the title/main-menu logo (`FILEDATA id 569[8]`). Falls back to generating it dynamically with `NotoSansCJK-Black.ttc` if removed.
   - Replaces *DanceDanceRevolution* with **`DDR オムニミックス`** in the shared bottom-right footer (`FILEDATA id 566[18]`, keeping the original 4-arrow icon) across *Select Style*, *Select Difficulty*, *Select Music*, and *Select Course*.
5. **Default output ISO name**  
   Renamed from `DDR_EXTREME_189.iso` to **`DDR_EXTREME_OMNIMIX.iso`**.
6. **Difficulty sort (`SORT FEET`), clean filters & permanent sort badge**  
   - Recycles sort mode 4 (`BEST`, `0x16B588`, unused with savedata disabled) to sort all 189 songs by **difficulty (1–10 feet)** using Heavy SP with automatic fallback to Challenge SP for the 19 Challenge-only MAX2 (`*3`) tracks, replaces the `PLAYER'S BEST` label in `FILEDATA id 570[34]` with **`SORT FEET`**, removes `SORT SERIES` (mode 8) from the sort cycle (`DEFAULT → ABC → BPM → SORT FEET` — no empty folders), and preserves real `Beginner` ratings.
   - Displays a **permanent discreet sort mode badge** in the *Select Music* header (`x=77, y=-202`, centered between `// Select Music` and `++ / 99`, code cave `0x1695B8` hooked at `0x15FFA0`) showing the active filter (`SORT FEET` / `ABC` / `BPM`) using the native `570[34]` sprite table.
   - Disables the empty `FOLDER SELECT` / `LibraryData` / `- NO DATA. -` popup in *Select Music* (`0x15D988`, `0x15D684`, `0x15C130/0x15C134`).
   - Redirects **Cross (`X`, `0x0040`)** to cycle sort filters just like `Start`, without cutting preview audio (`0x15AE6C`, `0x15AE98`, `0x15BFE0`).

## Requirements

- **Python 3.10+**
- Dependencies (`requirements.txt`): `capstone`, `numpy`, `pillow`
- **~2 GB free space** at destination

## Installation

```bash
python3 -m pip install -r requirements.txt
```

## Usage

```bash
python3 build_omnimix.py \
  --extreme "Dance Dance Revolution Extreme (Japan).iso" \
  --max "DDRMAX - Dance Dance Revolution 6th MIX (Japan).iso" \
  --max2 "DDRMAX2 - Dance Dance Revolution 7th MIX (Japan).iso" \
  -o "DDR_EXTREME_OMNIMIX.iso"
```

> **Tip for DDRMAX JP (`SLPM_621.54`)**: if your dump is CD-ROM `.bin`/`.cue` (`MODE2/2352`), convert it to a standard 2048-byte `.iso` before running the builder.

### Main options

| Option | Description |
|---|---|
| `--extreme ISO` | *DDR EXTREME JP* ISO (`SLPM_653.58`) |
| `--max ISO` | *DDRMAX JP* ISO (`SLPM_621.54`) |
| `--max2 ISO` | *DDRMAX2 JP* ISO (`SLPM_652.77`) |
| `-o`, `--output PATH` | Output ISO path (default `./DDR_EXTREME_OMNIMIX.iso`) |
| `--arcade-dir DIR` | Optional folder with 4 custom PNGs (`ready.png`, `here we go.png`, `cleared.png`, `failed.png`) |
| `--debug` | Print full traceback on error |

## Verification

Tested on **PCSX2 v2.9.249** (Linux, Japanese BIOS `SCPH-70000`, `Vulkan` and `Software` renderers, **no memory card**, **no `.pnach`**): boots cleanly past `WARNING` → intro → `オムニミックス` title logo → 5-item main menu → `Select Music` with all 189 songs at **60 FPS / 100%**.

## Content & License

- This repository **does not include any ISO, audio, image, video, or chart from the original games**.
- You must supply your own legally obtained disc dumps.
- The builder code is distributed under the **MIT** license (see `LICENSE`).
