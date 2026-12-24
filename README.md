# DDR EXTREME オムニミックス — PS2

![オムニミックス](assets/omnimix_badge.png)

[English](README.md) | [Français](README_fr.md)

If you want to support this fork, you can buy me a coffee here: [https://buymeacoffee.com/pierrejapq](https://buymeacoffee.com/pierrejapq) *(original project by Alberttrujishoo: [ko-fi.com/alberttrujishoo](https://ko-fi.com/alberttrujishoo))*

Self-contained builder that generates **`DDR_EXTREME_OMNIMIX.iso`** (**189 playable songs** = 111 from *DDR EXTREME JP* + 78 from *DDRMAX JP* and *DDRMAX2 JP*) using **only your own PlayStation 2 ISO dumps**.

- `SLPM_653.58` — DDR EXTREME JP (111 base songs)
- `SLPM_621.54` — DDRMAX JP (34 added songs)
- `SLPM_652.77` — DDRMAX2 JP (44 added songs)

## Select Music — Sort Filters & Controls

![Sort filters cycle: DEFAULT, ABC, BPM, SORT FEET](assets/sort_filters.png)

Cycle through all 4 sort modes on the fly with **Start (hold)** or **Cross (`X`)** — **no empty folders, no broken popup, and no interrupted preview audio**:

- **Permanent active-filter badge** rendered in the *Select Music* top bar (`x=77, y=-202`, centered between `// Select Music` and `++ / 99`) so you always see whether `ABC`, `BPM`, or `SORT FEET` is active.
- **`SORT FEET` (1–10 difficulty)** replaces the unused `PLAYER'S BEST` mode (`0x16B588`) and label (`FILEDATA id 570[34]`), sorting all 189 songs by **Heavy SP** with automatic fallback to **Challenge SP** for the 19 Challenge-only MAX2 (`*3`) tracks, while preserving real `Beginner` ratings.
- **Cross (`X`) remapped to the sort cycle** (`0x15AE6C`, `0x15AE98`) with the preview-audio mute disabled (`0x15BFE0`) so pressing `X` cycles filters smoothly without cutting the music.
- **No more empty `SERIES` folders** (mode 8 removed from the cycle: `DEFAULT → ABC → BPM → SORT FEET`).
- **No more empty `FOLDER SELECT` / `LibraryData` / `- NO DATA. -` popup** (`0x15D988`, `0x15D684`, `0x15C130/0x15C134`).

## All improvements in this fork

1. **Critical fix — `TCB_BLK_A/B` clear loop tail overflow (`0x11C940`, `0x11C9E8`, `0x11C990..0x11C9B4`, `0x11CA38..0x11CA54`)**  
   Because both loops increment by `8`, `slti 0x1FC` still ran the `0x1F8` iteration and exited at `0x200`, wiping `TCB_BLK_B`'s header (`0x3F1010..0x3F101F`, including `B_NEW+0x0C`). Keeps `0x1FC` and NOPs all 16 unrolled tail `sw $0` writes, and relocates the 5 missed `TCB_FONT_OLD` zeroing stores in `0x11DC50` to `TCB_FONT_VA + 0x20 + i*0x48` (`0x3FC020..0x3FC140`).
2. **Critical fix — Shift-JIS text solid-rectangle bug (`0x117E08/10/1C`, `0x117E24..0x117EFC`)**  
   Restores the Shift-JIS glyph `DMA CALL` branch (`0x1164A0` → GS VRAM `0x2460`) that upstream had overwritten with `unlock_cave_a/b/c`, fixing all menu descriptions, options descriptions, and memory card dialog text. Relocates `unlock_cave_a/b/c` to unused space in `PH1` (`0x6DC000..0x6DC0D4`) and fixes `unlock_cave_c` to update both `0x2CB450/F4` and shadow `0x2C25F0/F4` before `memcpy`.
3. **Full 189-song score & options persistence (`/BISLPM-65358omni/mrecord.bin`)**  
   - Stores **`MRecord`** (`0x3E58F0`, `0x6900` B = all 192 slots) **and `SaveData`** (`0x2C58A0`, `0x8E58` B = options, Oni/Nonstop courses, high scores) in a dedicated companion file (`0xF758` = `63,320` B) via PS2 SDK `libmc` 2.5 (`PH1 0x6DC100..0x6DC478`), without touching vanilla `BISLPM-65358system`.
   - **Silent boot auto-load** (`0x1BDCB0`), **post-song auto-save** (`0x19B0B0`), and **manual Save/Load** in *Options → Save/Load* (`0x1AD670` = Save, `0x1ADB00` = Load).
   - **Zero empty cyan boot dialog** when no memory card is inserted or unformatted (`0x1BDC7C -> b 0x1bdcb0`).
   - **Re-enables `11b` record UI**: *Select Music* record/grade icons (`0x164934`, `0x164994`), `1P`/`2P` best-score bars (`0x1699F0`, `0x169E00`), *"It's a New Record!"* text (`0x1486D4`, `0x14B220`), and announcer voice (`0x147AB8/C/94`).
4. **Clean arcade main menu**  
   - Hides `DIET MODE`, `LESSON MODE`, `RECORDS`, `INFORMATION`, and `CREDITS`.
   - Keeps `GAME MODE`, `TRAINING MODE`, `EDIT MODE`, `OPTIONS`, and `ENDLESS MODE`.
   - Vertically re-centers the visible items, updates Up/Down navigation loops, and removes the stray blinking `NEW!` badges (`0x18FDE4: nop`).
4. **Custom Japanese *Omnimix* branding**  
   - Composites [`assets/omnimix_badge.png`](assets/omnimix_badge.png) (**`オムニミックス`**, 100% original transparent asset) at the top center of the title/main-menu logo (`FILEDATA id 569[8]`). Falls back to generating it dynamically with `NotoSansCJK-Black.ttc` if removed.
   - Replaces *DanceDanceRevolution* with **`DDR オムニミックス`** in the shared bottom-right footer (`FILEDATA id 566[18]`, keeping the original 4-arrow icon) across *Select Style*, *Select Difficulty*, *Select Music*, and *Select Course*.
5. **Default output ISO name**  
   Renamed from `DDR_EXTREME_189.iso` to **`DDR_EXTREME_OMNIMIX.iso`**.
6. **Difficulty sort (`SORT FEET`), clean filters & permanent sort badge** *(detailed above)*  
   Code cave `0x1695B8` hooked at `0x15FFA0` using native sprite table `570[34]` slot `0x3B`.
7. **Background video cache fix (from upstream `65f8d7b`)**  
   Expands the video cache from 6 to **10 slots** (`PH1 0x6DF000..0x6DF33F`, extra buffers at `0x1660000`, `0x1760000`, `0x1CF0000`, `0x1DE0000`) and disables the `0x55` loop expansion at `0x12F218` to prevent freezes/crashes on *Cow Girl*, *Telephone Operator*, and *Dive*.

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

- **PCSX2 v2.9.249** (Linux, Japanese BIOS `SCPH-70000`, `Vulkan` and `Software` renderers, **no memory card**, **no `.pnach`**): boots cleanly past `WARNING` → intro → `オムニミックス` title logo → 5-item main menu → `Select Music` with all 189 songs at **60 FPS / 100%**.
- **Real PS2 hardware** (internal APA SSD injected with `hdl_dump` as `SLPM_653.58` / `*u4`, launched via OPL / HDLoader): **confirmed working**.

## Content & License

- This repository **does not include any ISO, audio, image, video, or chart from the original games**.
- You must supply your own legally obtained disc dumps.
- The builder code is distributed under the **MIT** license (see `LICENSE`).
DDR_EXTREME_OMNIMIX_BUILDER\
  build_omnimix.py        main program (CLI)
  crear_iso.bat           Windows launcher
  requirements.txt        dependencies (capstone, numpy, pillow)
  README.md
  assets\arcade\          (optional) README + your 4 arcade sheet PNGs
  ddromnimix\             library for reading/writing ISOs, charts, audio, and TCB
  data\audio\             preview/SVAG maps and DDRMAX SD entries
  data\plan\              plan of the 78 songs, difficulties, and ratings
```

## Troubleshooting

- **"No se ha encontrado Python" (Python not found)**: install Python 3.10 or higher and check
  "Add Python to PATH".
- **`ModuleNotFoundError`**: run `python -m pip install -r requirements.txt`.
- **"ISO incorrecta" (Incorrect ISO)**: make sure you are using the indicated JP PS2 versions; the
  application reports which game was detected instead.
- **"falta espacio libre" (insufficient free space)**: free up at least ~2 GB on the output disk.
- **`--debug`**: add this option to see the full traceback of any error.

## License

The code of this builder is distributed under the **MIT** license (see `LICENSE`).
The original ISOs, the generated ISO, and optional assets added by the
user are not part of this license or the repository.

## Note on scope

This builder reproduces the validated **189-song** project. Compared to
DDR EXTREME arcade (240 songs) 62 songs are missing; their inventory and
location in other releases (DDRMAX USA, DDRMAX2 USA, Dancing Stage MegaMix,
Dancing Stage Fever, and DDR Party Collection) is documented separately in
`CANCIONES_FALTANTES_DDR_EXTREME.txt` of the research project and is not
part of this build.

Full transparency: This project was built with the help of AI. 
I’m not a coder, just a guy who used to dream about something 
like this while playing DDR with his friends 20 years ago.

# DDR-Extreme-Omnimix-PS2
>>>>>>> 65f8d7b (Fix video cache: 10 slots, linear timeline, stubs 6..9)
