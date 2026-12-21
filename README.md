# DDR EXTREME OMNIMIX 1.0 FOR PS2

![オムニミックス](assets/omnimix_badge.png)

> **Fork edition (`Djkawada/DDR-Extreme-Omnimix-PS2` — DDR EXTREME オムニミックス)**
>
> Improvements included in this fork on top of upstream v1.0:
> - **Critical bug fix — `TCB_BLK_A/B` clear loop tail overflow (`0x11C940`, `0x11C9E8`)**: patches `slti` from `0x200` to `0x1FC` (`TCB_SLOT_CAP - 4`) so the 4-word unrolled tail no longer wipes `TCB_BLK_B`'s header (`0x3F1010..0x3F101F`).
> - **Boot Memory Card dialog bypass (`0x1BDC7C`)**: forces `beqz a0, 0x1bdcb0` to unconditional `b 0x1bdcb0` (state 13), skipping the empty cyan dialog completely when booting with no memory card or an unformatted card.
> - **Cleaner arcade main menu**: hides `DIET MODE`, `LESSON MODE`, `RECORDS`, `INFORMATION`, and `CREDITS` (keeps `GAME MODE`, `TRAINING MODE`, `EDIT MODE`, `OPTIONS`, and `ENDLESS MODE`), re-centers the visible entries vertically, updates Up/Down navigation loops, and removes the stray blinking `NEW!` badges (`0x18FDE4: nop`).
> - **Japanese *Omnimix* branding (generated dynamically, no copyrighted assets in repo)**: composites a **`オムニミックス`** emblem at the top center of the title/main-menu logo (`FILEDATA id 569[8]`) and replaces `DanceDanceRevolution` with **`DDR オムニミックス`** in the shared bottom-right submenu footer (`FILEDATA id 566[18]`, keeping the original 4-arrow clover icon). Requires `NotoSansCJK-Black.ttc` (`/usr/share/fonts/noto-cjk/NotoSansCJK-Black.ttc`); skipped gracefully if absent.
> - **Renamed default output ISO**: `./DDR_EXTREME_OMNIMIX.iso`.
> - Tested on PCSX2 v2.9.249 (Linux, Japanese BIOS `SCPH-70000`, Vulkan & Software renderers, no memory card, no `.pnach`).

[English](README.md) | [Français](README_fr.md)

If you want to support this fork, you can buy me a coffee here: [https://buymeacoffee.com/pierrejapq](https://buymeacoffee.com/pierrejapq) *(original project by Alberttrujishoo: [ko-fi.com/alberttrujishoo](https://ko-fi.com/alberttrujishoo))*

Self-contained and distributable application that creates **DDR EXTREME OMNIMIX 189**
(DDR EXTREME JP + 78 songs from DDRMAX JP and DDRMAX2 JP) using **only your
own PlayStation 2 ISO copies**. This app only includes songs that appear
in Dance Dance Revolution Extreme Arcade.

- `SLPM_653.58` - DDR EXTREME JP 
- `SLPM_621.54` - DDRMAX JP 
- `SLPM_652.77` - DDRMAX2 JP

## Important (content and legality)

- This package **does not include any ISO, audio, image, video, or chart from the
  games**. It only contains the builder code and small compatibility metadata
  (song plans, preview indices, and difficulties).
- To use it you need your own legally obtained copies from your original
  discs.
- The resulting ISO is for personal use with your copies; do not redistribute the
  original ISOs or the generated ISO.
- Optional assets you add in `assets/arcade/` (see below) are
  yours and are not part of the distributable package.

## Requirements

- Windows 10/11 (tested), Linux/macOS with Python 3.10+ (the code is
  cross-platform).
- **Python 3.10 or higher**.
- Python dependencies (`requirements.txt`): `capstone`, `numpy`, and `pillow`
  (the latter is only used if you provide the optional arcade sheet PNGs).
- **Free space: ~2 GB** at the ISO destination.
- Approximate time: 2-4 minutes depending on the disk.

## Installation

```bat
python -m pip install -r requirements.txt
```

## Usage

### Option A: double click

1. Place the 3 ISOs (with their original name or renamed, it doesn't matter) in this
   same folder or in an `iso\` subfolder.
2. Run `crear_iso.bat`.
3. If it doesn't find them automatically, type the path of each ISO when
   prompted.
4. When finished you will have `DDR_EXTREME_OMNIMIX.iso` in this folder.

### Option B: command line

```bat
python build_omnimix.py ^
  --extreme "SLPM_653.58.DDR EXTREME JP.iso" ^
  --max "SLPM_621.54.DDRMAX JP.iso" ^
  --max2 "SLPM_652.77.DDRMAX2 JP.iso" ^
  -o "out\DDR_EXTREME_OMNIMIX.iso"
```

On Linux/macOS:

```bash
python3 build_omnimix.py \
  --extreme "SLPM_653.58.DDR EXTREME JP.iso" \
  --max "SLPM_621.54.DDRMAX JP.iso" \
  --max2 "SLPM_652.77.DDRMAX2 JP.iso" \
  -o "out/DDR_EXTREME_OMNIMIX.iso"
```

If you omit `--extreme`, `--max`, or `--max2`, the application automatically searches for
the ISOs in:

1. The program folder and its `iso\` subfolder
2. The current directory and its `iso\` subfolder

ISOs are identified by content (ELF and number of songs), not just by
filename. If they are not found, they are requested via console. Output is
written first as `.part` and only replaced once everything completes
successfully.

### Options

| Option | Description |
|---|---|
| `--extreme ISO` | DDR EXTREME JP ISO (`SLPM_653.58`, 111 songs) |
| `--max ISO` | DDRMAX JP ISO (`SLPM_621.54`, 44 songs) |
| `--max2 ISO` | DDRMAX2 JP ISO (`SLPM_652.77`, 74 songs) |
| `-o`, `--output PATH` | Output ISO (default `./DDR_EXTREME_OMNIMIX.iso`) |
| `--elf-only` | Only generates the patched ELF (debugging) |
| `--arcade-dir DIR` | Optional folder with the 4 arcade sheet PNGs |
| `--debug` | Shows the full traceback if an error occurs |

## Optional assets (READY/HERE WE GO/CLEARED/FAILED arcade sheet)

The build **works without providing any assets**: if there are no optional PNGs
the original DDR EXTREME arcade sheet is kept.

If you want to replace it with your own arcade sheet, create the folder
`assets/arcade/` (or `assets/arcade/PNG/`) next to `build_omnimix.py` and place
these 4 PNG files with exact names:

- `ready.png` -> READY banner (approx. 339x58 px)
- `here we go.png` -> HERE WE GO banner (approx. 442x58 px)
- `cleared.png` -> CLEARED banner (approx. 478x112 px)
- `failed.png` -> FAILED banner (approx. 370x105 px)

They are automatically scaled and centered in each banner. You can also specify another
folder with `--arcade-dir "PATH\TO\YOUR_FOLDER"`. If files are missing in a
folder explicitly specified with `--arcade-dir`, the program exits with an error;
if `assets/arcade/` simply does not exist, it is skipped without error.

## What it creates

- **189 songs** = 111 base from DDR EXTREME JP + 78 added from
  DDRMAX/DDRMAX2 JP, plus RANDOM.
- Converted and compressed (LZ) charts for the EXTREME engine.
- Full SVAG audio, real previews, and real TCB backgrounds from the donors.
- Labels/banners (pack 571), charts (pack 572), and translated scripts (pack 573).
- 308 new videos from DDRMAX2 (19 PS + 289 main) with aligned descriptors.
- Engine patches, name tables, memory relocations, and arcade
  presentation.

## What's new and fixes in this version (1.0)

This revision includes all of these fixes and changes:

1. **Default unlock of all hidden base songs**: the
   `hide`/unlock id field (`+0x18`, 8 bytes) of the 111 base META records is
   forced to 0 when building the table at `0x6D0000`. The 25 base songs that
   were locked (ids 2..44) are always available, just like the 78
   new ones and RANDOM.
2. **Default unlock of courses and id-linked flags**: the 44-id bitset
   is marked active (`0x2CB450=0xFFFFFFFF`, `0x2CB454=0x0000FFFF`) both in
   `SaveData` and in its shadow copy (`0x2C25F0`), restoring it after the
   default save `memset` and after the copies that overwrote it at boot.
   In addition, the course unlock check (`FUN_00236AC0`) always returns
   available, so all courses are unlocked without savedata.
3. **Nonstop/Challenge FIX**: the per-internal-id flags array at `W+0x3C24`
   (128 entries) was expanded to 192, but it overwrote the mode block at
   `W+0x3CC4`; Challenge/Nonstop returned to the song UI. It is relocated to
   `W+0x3E00` and the loop writer and direct accesses
   (`0x80`/`0x8E`) are updated.
4. **Expanded and relocated TCB slot management**: with the 189 songs the
   pack571 TCBs overflowed the 260 slots (`0x5265A0`) and overwrote the font
   table; slots are moved to `0x3F3000` with capacity 512, fonts to
   `0x3FC000`, and auxiliary blocks to `0x3F0000`/`0x3F1010`.
5. **UI 88x72 TCB collision**: its fixed id `0xf4` (244) collided with the
   WITCH DOCTOR label; it is moved to free id `0x1f4` (500).
6. **Savedata disabled**: does not read/write memory card; no save
   screen and no persistent records (arcade behavior).
7. **Arcade presentation**: no record/rank icon per row, no 1P/2P
   score/record bar, no available difficulty indicators, no
   "It's a New Record!" text, announcer using rank voices from the arcade itself.
8. **Optional READY/HERE WE GO/CLEARED/FAILED arcade sheet** using the 4
    PNGs described above; if not provided, the original is kept.

## Reference result

With the original reference JP ISOs (`SLPM_653.58`, `SLPM_621.54`,
`SLPM_652.77`) and **without optional PNGs**:

- Size: **1,694,154,752 bytes** (827,224 sectors, 1.578 GiB)
- SHA-256: `17E79243BD01E1E75C2D66010AAC5F3D35C2FD79991752360EE85E2679C85CC0`

If you provide the optional arcade sheet PNGs, the size is the same but
the SHA-256 changes (only on the READY sheet). The hash may also vary if your
copies of the input ISOs are not the exact same revision/dump,
but the application validates the ELF and song count of each one before
starting.

## Package structure

```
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
