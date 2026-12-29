"""Creador de DDR EXTREME OMNIMIX (189 canciones: 111 base + 78 de MAX/MAX2).

Aplicacion autocontenido y distribuible: solo necesita copias propias de las ISOs
de PS2 de DDR EXTREME JP (SLPM_653.58), DDRMAX JP (SLPM_621.54) y DDRMAX2 JP
(SLPM_652.77). Con ellas ejecuta todo el build:
  * tablas nuevas (music_info, previews, audio, bg, descriptores) en la zona
    file-backed que se libera al extender PH0 del ELF;
  * packs 571/572/573 con 190 chunks (78 canciones nuevas + alias RANDOM);
  * audio SVAG completo y packs BG TCB de MAX2 copiados al FILEDATA extendido;
  * previews reales desde el SD.BIN de los donantes (entradas 159..236);
  * charts convertidos/comprimidos, etiquetas/banners, scripts y 308 videos;
  * parches de motor, reubicaciones de memoria y presentacion arcade final;
  * savedata desactivada (no lee/escribe memory card, sin pantalla de guardado).

Uso: python build_omnimix.py --extreme ISO --max ISO --max2 ISO -o SALIDA.iso
(las rutas que falten se autodetectan o se piden por consola; ver --help).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import sys
import time
import argparse
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

from ddromnimix import ssq
from ddromnimix.audio import parse_svag_header
from ddromnimix.compression import lz_compress, lz_decode
from ddromnimix.game import Game
from ddromnimix.iso9660 import SECTOR, Iso
from ddromnimix.names import load_name_table

DATA_DIR = APP_DIR / "data"
DRY_RUN = DATA_DIR / "plan" / "dry_run.json"
EX19_PATH = DATA_DIR / "plan" / "ex19_difficulties.json"
REMY_PATH = DATA_DIR / "plan" / "remywiki_remaining_difficulties.json"
MAX_PREVIEW_ENTRIES_PATH = DATA_DIR / "audio" / "max_preview_sd_entries.json"

# Rutas de entrada/salida; se asignan desde la CLI en run_build().
BASE_ISO: Path | None = None
MAX_ISO: Path | None = None
MAX2_ISO: Path | None = None
OUT_ISO: Path | None = None
INFO_PATH: Path | None = None
ELF_ONLY = False
ARCADE_DIR: Path | None = None

EXPECTED_INPUTS = {
    "extreme": {"elf": "SLPM_653.58", "songs": 111, "label": "DDR EXTREME JP"},
    "max": {"elf": "SLPM_621.54", "songs": 44, "label": "DDRMAX JP"},
    "max2": {"elf": "SLPM_652.77", "songs": 74, "label": "DDRMAX2 JP"},
}

# Mascara de bits +0x2C (carpeta/series en SORT SERIES, bits 0x200..0x10000000;
# 0x0C = flags base por defecto; 0x100 = flag de canciones de ciertas series).
# Valores tomados de los registros originales de cada album (ver volcado base).
ALBUM_FLAGS = {
    1: 0x10010C, 2: 0x40010C, 3: 0x20010C, 4: 0x200010C, 5: 0x100010C,
    6: 0x400010C, 7: 0x1000010C, 8: 0x800010C, 9: 0x80010C,
    10: 0x20C, 11: 0x40C, 12: 0x80C, 13: 0x100C, 14: 0x200C,
    15: 0x400C, 16: 0x800C, 17: 0x1010C, 18: 0x4000C, 19: 0x2000C,
    20: 0x8000C, 27: 0x1010C, 28: 0x1010C, 29: 0x1010C,
}

TOTAL_RECORDS = 190          # 111 base + 78 nuevas + RANDOM al final
NEW_COUNT = 78
BASE_SONGS = 111
RANDOM_INDEX = 189
RANDOM_INTERNAL = 190
META_CAP = 192               # 2 registros centinela a cero

# ---------------------------------------------------------------------------
# Layout de la zona nueva del ELF (VA)
# ---------------------------------------------------------------------------
# Zonas de RAM ocupadas por el juego (mapa verificado en PCSX2):
#   0x100000-0x6CEF80 ELF/BSS | 0x700000-0x81E800 file 565 | 0x820000-0x96A800
#   files 566/567/569/570 (hasta 0x96A800) | 0x976000-0xB13800 pack571 |
#   0xB29000-0xB3A800 BG TCB | 0xB42000-0xBB8800 file 575 | 0xBBA000-0xCA4C00
#   packs 572-574 | heap desde 0xCA6C00 | 0x1895000.. buffers | stack ~0x1FFD000.
# IMPORTANTE: 0x1E00000 NO es zona libre. El motor usa 0x1895000..0x1F00000
# como arena de audio/streaming (FUN_001b6190/FUN_001b5fc0 cargan previews y
# SVAG completos ahi y FUN_00114240 pone a cero 0x1895000+off..0x1F00000), y
# 0xCA6C00.. es el heap incremental. Por eso las tablas antiguas en 0x1E00000
# se corrompian en cuanto arrancaba el audio.
#
# IMPORTANTE: el crt0 del juego (entry 0x10011c-0x100144) borra
# EXPLICITAMENTE el rango BSS 0x2B4A00..0x6CEF80 al arrancar, aunque el ELF
# tenga ese rango file-backed. Por eso las tablas estaticas NO pueden vivir
# dentro de 0x2B4A00..0x6CEF80 (se quedaban a cero y FUN_0017f470 no veia
# ningun registro valido -> INTTBL vacia -> TLB Miss).
# Zona segura: hueco libre 0x6D0000..0x6D9000 entre el fin del BSS
# (0x6CEF80) y la primera carga de modulo (0x700000). Se carga como un
# segundo PT_LOAD (PH1) desde el final del ELF. Comprobado en volcados de
# RAM: el juego no la usa y sobrevive al borrado del BSS.
#   PH1 tablas      0x6D0000..0x6D9000 (offset ELF 0x1B4A80)
#   pack573         0x360000..0x365000 (BSS runtime, cargado desde FILEDATA)
#   pack574         0x370000..0x3CD000 (BSS runtime, cargado desde FILEDATA)
#   array registros 0x3E58F0.. (relocalizado, ver REC_*)
LOAD_VA = 0x6D0000
ORIG_PH0_FILE_OFF = 0x80
PH0_FILE_OFF = 0x100   # deja sitio a hasta 5 program headers (0x34..0xD4)
PH0_VA = 0x100000
PH0_OLD_FILESZ = 0x1B4A00
PH0_NEW_FILESZ = PH0_OLD_FILESZ  # PH0 conserva su filesz original
PH0_MEMSZ = 0x5CEF80
BLOB_FILE_OFF = PH0_FILE_OFF + PH0_NEW_FILESZ   # PH1 al final del ELF extendido
BLOB_SIZE = 0x10000                              # 0x6D0000..0x6E0000 (hueco hasta 0x700000)
ELF_NEW_SIZE = BLOB_FILE_OFF + BLOB_SIZE

META_VA = LOAD_VA
META_SIZE = 152
META_END = META_VA + META_CAP * META_SIZE          # 0x1E07200

PREVIEW_VA = META_END                              # 0x1E07200
PREVIEW_CAP = 192
PREVIEW_END = PREVIEW_VA + PREVIEW_CAP * 4         # 0x1E07500

AUDIO_VA = PREVIEW_END                             # 0x1E07500
AUDIO_CAP = 192
AUDIO_END = AUDIO_VA + AUDIO_CAP * 4               # 0x1E07800

BG_VA = AUDIO_END                                  # 0x1E07800
BG_CAP = 192
BG_END = BG_VA + BG_CAP * 4                        # 0x1E07B00

SYNTH_VA = BG_END                                  # 0x1D7B00
SYNTH_MAX_DESCS = 160                              # 78 audio + 78 bg (MAX + MAX2)
SYNTH_END = SYNTH_VA + SYNTH_MAX_DESCS * 8         # 0x6D8000

ORDERED_VA = LOAD_VA + 0x8000                      # lista ordenada (189 u32)
STATUS_VA = LOAD_VA + 0x8400                       # array estado por internal (256 B)
INTTBL_VA = LOAD_VA + 0x8800                       # tabla internal->record (256 x 4 = 1024 B)
GENTBL_VA = LOAD_VA + 0x8C00                       # tabla generos ordenada (256 x 4 = 1024 B)
# Zona extra dentro del mismo PH1 para tablas de videos/nombres y descriptores
# sinteticos (empieza justo despues de GENTBL, que acaba en 0x6D9000).
VIDEO_EXTRA_VA = LOAD_VA + 0x9000                  # 0x6D9000..0x6E0000

assert INTTBL_VA + 1024 <= GENTBL_VA
assert GENTBL_VA + 256 * 4 == VIDEO_EXTRA_VA
assert VIDEO_EXTRA_VA <= LOAD_VA + BLOB_SIZE <= 0x700000
assert BLOB_FILE_OFF + BLOB_SIZE == ELF_NEW_SIZE
assert LOAD_VA >= 0x6CEF80   # fuera del BSS que borra el crt0
assert SYNTH_END <= ORDERED_VA
PACK573_VA = 0x360000   # alineado a 0x10000: tabla en base-4
PACK574_VA = 0x370000
assert PACK573_VA + 0x10000 <= PACK574_VA
assert PACK574_VA + 0x5D000 <= 0x410960

# ---------------------------------------------------------------------------
# Pack 571 (etiquetas/banners) en RAM
# ---------------------------------------------------------------------------
# El fichero FILEDATA 571 contiene solo la cabecera de 190 offsets + los 111
# chunks originales y se carga en 0x976000 (ocupa hasta 0xB14000). Los chunks
# nuevos (1.14 MB) se cargan mediante segmentos PT_LOAD extra del ELF en tres
# huecos libres; la tabla de offsets usa offsets de 32 bits relativos a
# 0x976000, y el codigo del juego suma base+offset con addu (32 bits).
PACK571_VA = 0x976000
PACK571_EXTRA_SEGMENTS = [
    (0xB14000, 0x15000),   # hueco entre fin de pack571 y buffer BG (0xB29000)
    (0xC7C000, 0x2AC00),   # hueco entre pack572 y el heap (0xCA6C00)
    (0x1F00000, 0xE8000),  # zona alta libre, antes de la pila (0x1FFD000)
]
for _va, _cap in PACK571_EXTRA_SEGMENTS:
    assert _va >= 0xB14000 and _va + _cap <= 0x1FE8000
assert PACK571_EXTRA_SEGMENTS[1][0] + PACK571_EXTRA_SEGMENTS[1][1] == 0xCA6C00
assert PACK571_EXTRA_SEGMENTS[2][0] + PACK571_EXTRA_SEGMENTS[2][1] <= 0x1FE8000

# Tablas de videos (FrameInfo) y nombres del motor EXTREME (ELF original)
EXT_NAME_MAIN_VA = 0x291460       # 241 punteros a nombres (indices 0..240)
EXT_NAME_CC_VA = 0x291830         # 10 punteros cc*
EXT_NAME_PS_VA = 0x291860         # 56 punteros ps*
EXT_FRAME_TABLE_VA = 0x287310     # 307 punteros a descriptores FrameInfo
EXT_NAME_MAIN_COUNT = 241
EXT_NAME_CC_COUNT = 10
EXT_NAME_PS_COUNT = 56
EXT_FRAME_COUNT = 307

# Tablas de los donantes para videos/nombres (offsets de fichero en su ELF)
M2_NAME_MAIN_OFF = 0x163780       # 447 nombres
M2_NAME_CC_OFF = 0x163E80         # 10
M2_NAME_PS_OFF = 0x163EB0         # 36
M2_VIDEO_TABLE_OFF = 0x159460     # 493 FrameInfo
M2_NAME_MAIN_COUNT = 447
M2_NAME_CC_COUNT = 10
M2_NAME_PS_COUNT = 36
MX_NAME_MAIN_OFF = 0x111DB0       # 253 nombres
MX_NAME_CC_OFF = 0x111C70         # 10
MX_NAME_PS_OFF = 0x111CA0         # 36
MX_NAME_MAIN_COUNT = 253
MX_NAME_CC_COUNT = 10
MX_NAME_PS_COUNT = 36
MX_BG_PACK_FILE_ID = 407          # chunks: bg 320x240 + label 192x32 + banner 256x80
M2_BG_PACK_FILE_ID = 666          # pack571: label+banner
MX_BG_TCB_FILE_ID = 407           # mismo pack MAX; el bg es el primer stream LZ
M2_BG_TCB_FIRST_INDEX = 585       # file_entries()[585+idx] = TCB de fondo

# Gestor de slots TCB (original: 0x5265A0, 260 slots de 0x48 bytes, y tabla
# de 5 fuentes en 0x52AEC0). Con 189 canciones los bucles de registro de
# pack571 llenan mas de 260 slots y pisan las fuentes -> el stream de carga
# de stage pierde los TCB de fuente y el DMA GIF nunca termina.
# Se reubica el array general con capacidad 0x400 (1024 slots) y la tabla de
# fuentes justo detras. Zona libre 0x3EE4F0..0x410960 (tras REC y antes de
# los buffers GS de 0x410960).
TCB_SLOT_OLD = 0x5265A0
TCB_BLK_A_OLD = 0x525530     # gestion TCB/lista A (cabecera 0x10 + 2 arrays)
TCB_BLK_B_OLD = 0x525D60     # gestion TCB/lista B
TCB_ARR2_OFF_OLD = 0x420     # segundo array dentro de cada bloque
TCB_BLK_A_VA = 0x3F0000
TCB_SLOT_CAP = 0x200         # antes 0x104 (260)
TCB_BLK_SZ = 0x10 + TCB_SLOT_CAP * 8   # cabecera + 2 arrays de CAP u32
TCB_BLK_B_VA = TCB_BLK_A_VA + TCB_BLK_SZ
TCB_ARR2_OFF_NEW = 0x10 + TCB_SLOT_CAP * 4
TCB_SLOT_VA = 0x3F3000
TCB_FONT_COUNT = 5
TCB_FONT_OLD = 0x52AEC0
TCB_FONT_VA = TCB_SLOT_VA + TCB_SLOT_CAP * 0x48   # 0x3FC000
assert TCB_ARR2_OFF_NEW == 0x810
assert TCB_SLOT_VA >= TCB_BLK_B_VA + TCB_BLK_SZ + 0x30
assert TCB_FONT_VA + TCB_FONT_COUNT * 0x48 <= 0x410960

# Array runtime por registro de cancion (120 x 0x8C en el original) en
# 0x2C58F0, con ancla 0x2C58A0 (= base - 0x50). El juego lo indexa con el
# indice de registro (0..189 tras ampliar meta): hay que relocalizarlo y
# ampliarlo, no solo parchear bucles. Elegimos base nueva con los mismos 16
# bits bajos (0x58F0) para que solo cambie la parte alta del LUI (+0x12).
REC_OLD_ANCHOR = 0x2C58A0
REC_OLD_BASE = 0x2C58F0
REC_NEW_BASE = 0x3E58F0
REC_NEW_ANCHOR = REC_NEW_BASE - 0x50          # 0x3E58A0
REC_COUNT = TOTAL_RECORDS                     # 190 registros
REC_CAPACITY = 256                             # holgura, zona BSS ya a cero
assert (REC_NEW_BASE - REC_OLD_BASE) == 0x120000
assert (REC_NEW_ANCHOR - REC_OLD_ANCHOR) == 0x120000
assert (REC_NEW_ANCHOR & 0xFFFF) == (REC_OLD_ANCHOR & 0xFFFF) == 0x58A0
assert REC_NEW_BASE + REC_CAPACITY * 0x8C <= TCB_SLOT_VA
assert REC_NEW_BASE + REC_CAPACITY * 0x8C <= 0x410960

# Descriptores de FILEDATA existentes que se reutilizan
TEMPLATE_BG_ENTRY_INDEX = 555                      # id 635 de EXTREME
TEMPLATE_BG_DESC_VA = 0x2B30B0 + TEMPLATE_BG_ENTRY_INDEX * 8

# SD.BIN EXTREME: preview 43..158 en slots fijos de 0xB9800; fin actual 0x7014000.
SD_PREVIEW_START_ENTRY = 43
SD_PREVIEW_SLOT = 0xB9800
SD_NEW_FIRST_ENTRY = 159
SD_PREVIEW_TOTAL = 0xB8940
# Donantes
M2_SD_PREVIEW_FIRST_ENTRY = 31      # preview index 0 -> entrada 31 (valor 288 = 256+32? ver abajo)
M2_PREVIEW_BASE = 287
MX_SD_LAST_PREVIEW_ENTRY = 72        # entrada 72 del SD de MAX (preview de MIRACLE); ver mapa exacto abajo

# Tablas de punteros audio de los donantes (offset de fichero del array de
# punteros a descriptores de 8 bytes dentro del ELF; puntero VA -> offset ELF
# restando 0xFFF80). El indice es internal-1 = indice de registro; el descriptor
# da el FILEDATA id del SVAG real de la cancion. Sustituye el antiguo
# emparejamiento heuristico por huella espectral, que confundia varias pistas.
MX_AUDIO_TABLE_OFF = 0x14CE50        # DDRMAX JP (44 canciones)
M2_AUDIO_TABLE_OFF = 0x15B450        # DDRMAX2 JP (74 canciones)

# Audio tabla/ bg tabla base en el ELF original
AUDIO_VA_OLD = 0x287B90
PREVIEW_VA_OLD = 0x2912A0
BG_VA_OLD = 0x2953E0
META_VA_OLD = 0x28CB60


# ---------------------------------------------------------------------------
# Utilidades ELF
# ---------------------------------------------------------------------------
def va_to_off(va: int) -> int:
    return va - 0x100000 + PH0_FILE_OFF


def align_up(x: int, a: int) -> int:
    return (x + a - 1) // a * a


def sha1_file_range(f, offset, size, chunk=4 * 1024 * 1024):
    h = hashlib.sha1()
    f.seek(offset)
    left = size
    while left > 0:
        b = f.read(min(chunk, left))
        if not b:
            break
        h.update(b)
        left -= len(b)
    return h.hexdigest()


def find_dir_record(iso_path, target):
    with open(iso_path, "rb") as f:
        f.seek(16 * SECTOR)
        pvd = f.read(SECTOR)
        root = pvd[156:190]

        def walk(lba, size, prefix):
            f.seek(lba * SECTOR)
            data = f.read(size)
            base_off = lba * SECTOR
            i = 0
            while i < len(data):
                n = data[i]
                if n == 0:
                    i = (i // SECTOR + 1) * SECTOR
                    continue
                rec = data[i:i + n]
                name = rec[33:33 + rec[32]].decode("latin1")
                if name not in ("\0", "\1"):
                    nm = name.split(";")[0]
                    rel = prefix + nm
                    at = struct.unpack_from("<I", rec, 2)[0]
                    ln = struct.unpack_from("<I", rec, 10)[0]
                    if rec[25] & 2:
                        r = walk(at, ln, rel + "/")
                        if r:
                            return r
                    elif rel.upper() == target.upper():
                        return dict(rec_off=base_off + i, rec_len=n, lba=at, size=ln)
                i += n
            return None

        res = walk(struct.unpack_from("<I", root, 2)[0],
                   struct.unpack_from("<I", root, 10)[0], "")
        if res is None:
            raise RuntimeError(f"no se encontro {target} en el ISO")
        return res


def split_pack_chunks(raw: bytes, count: int):
    offs = list(struct.unpack_from(f"<{count}I", raw, 0))
    data_end = len(raw)
    while data_end > offs[-1] and raw[data_end - 1] == 0:
        data_end -= 1
    chunks = []
    for i in range(count):
        end = offs[i + 1] if i + 1 < count else data_end
        if not (0 < offs[i] < end <= len(raw)):
            raise ValueError(f"chunk invalido {i}: {offs[i]:#x}..{end:#x}")
        chunks.append(raw[offs[i]:end])
    return chunks


def build_pack_with_chunks(base_raw: bytes, base_count: int, new_chunks: list[bytes],
                           total: int, template_index: int) -> bytes:
    """Cabecera de `total` offsets + chunks base + chunks nuevos + RANDOM alias."""
    base_chunks = split_pack_chunks(base_raw, base_count)
    header = total * 4
    positions = []
    all_data = []
    pos = header
    for c in base_chunks:
        positions.append(pos)
        all_data.append(c)
        pos += len(c)
    new_positions = []
    for c in new_chunks:
        new_positions.append(pos)
        all_data.append(c)
        pos += len(c)
    out = bytearray(header)
    for i, p in enumerate(positions):
        struct.pack_into("<I", out, 4 * i, p)
    for j, p in enumerate(new_positions):
        struct.pack_into("<I", out, 4 * (base_count + j), p)
    # RANDOM (ultimo indice) apunta al chunk de plantilla de la base
    struct.pack_into("<I", out, 4 * (total - 1), positions[template_index])
    out += b"".join(all_data)
    size = align_up(len(out), SECTOR)
    out += b"\0" * (size - len(out))
    return bytes(out)


def build_pack_alias(base_raw: bytes, base_count: int, total: int,
                     template_index: int) -> bytes:
    """Cabecera de `total` offsets; los chunks nuevos apuntan al de plantilla."""
    chunks = split_pack_chunks(base_raw, base_count)
    header = total * 4
    positions = []
    pos = header
    for c in chunks:
        positions.append(pos)
        pos += len(c)
    out = bytearray(header)
    for i in range(total):
        idx = i if i < base_count else template_index
        struct.pack_into("<I", out, 4 * i, positions[idx])
    data = b"".join(chunks)
    out += data
    size = align_up(len(out), SECTOR)
    out += b"\0" * (size - len(out))
    return bytes(out)


def read_donor_audio_fids(game, table_off: int, count: int) -> list[int]:
    """Lee la tabla audio del ELF donante: registro i -> FILEDATA id de su SVAG.

    Cada entrada es un puntero (VA) a un descriptor de 8 bytes:
    u16 file_id, 24-bit offset en bloques de 0x800, 24-bit tamano en bloques.
    Se valida contra la tabla de ficheros del donante.
    """
    entries = {e.id: e for e in game.file_entries()}
    out = []
    for i in range(count):
        ptr = struct.unpack_from("<I", game.elf, table_off + i * 4)[0]
        o = ptr - 0xFFF80
        if not (0 <= o <= len(game.elf) - 8):
            raise RuntimeError(f"descriptor audio fuera del ELF en {table_off:#x}[{i}]")
        fid = struct.unpack_from("<H", game.elf, o)[0]
        off = int.from_bytes(game.elf[o + 2:o + 5], "little") * 0x800
        size = int.from_bytes(game.elf[o + 5:o + 8], "little") * 0x800
        e = entries.get(fid)
        if e is None or (e.offset, e.size) != (off, size):
            raise RuntimeError(f"descriptor audio inconsistente {fid} en indice {i}")
        out.append(fid)
    if len(set(out)) != len(out):
        raise RuntimeError("tabla audio del donante con SVAG duplicados")
    return out


def split_ssq_chunks(data: bytes):
    chunks = []
    pos = 0
    while pos + 12 <= len(data):
        size, kind, p2, count, p4 = struct.unpack_from("<IHHHH", data, pos)
        if size == 0:
            break
        if pos + size > len(data):
            raise ValueError("chunk SSQ fuera de rango")
        chunks.append(bytes(data[pos:pos + size]))
        pos += size
    return chunks


def make_beginner_chunk(light_chunk: bytes):
    """Genera el chunk Beginner 0x414 a partir del Light 0x114.

    El formato SSQ exige un chunk kind=3 por dificultad.  Duplicamos el chart
    Light cambiando su id de chart a 0x414: es un chart valido y jugable para
    Beginner (suficientemente sencillo) sin inventar eventos ni holds.
    """
    c = bytearray(light_chunk)
    size, kind, p2, count, p4 = struct.unpack_from("<IHHHH", c, 0)
    if kind != 3 or p2 != 0x114:
        raise ValueError("chunk Light inesperado")
    struct.pack_into("<H", c, 6, 0x414)
    return bytes(c)


def convert_chart_to_extreme(data: bytes) -> bytes:
    chunks = split_ssq_chunks(data)
    head = []
    by_id = {}
    for c in chunks:
        size, kind, p2, count, p4 = struct.unpack_from("<IHHHH", c, 0)
        if kind == 3:
            by_id[p2] = c
        else:
            head.append(c)
    allowed = {0x114, 0x214, 0x314, 0x614, 0x118, 0x218, 0x318, 0x618}
    extra = set(by_id) - allowed
    if extra:
        raise ValueError(f"chunks de chart inesperados: {[hex(x) for x in sorted(extra)]}")
    for p2 in (0x114, 0x214, 0x314):
        if p2 not in by_id:
            raise ValueError(f"falta chunk {p2:#x}")
    out = list(head)
    out.append(by_id[0x114])
    out.append(by_id[0x214])
    out.append(by_id[0x314])
    out.append(make_beginner_chunk(by_id[0x114]))
    c614 = by_id.get(0x614)
    if c614 and struct.unpack_from("<H", c614, 8)[0] > 0:
        out.append(c614)
    for p2 in (0x118, 0x218, 0x318):
        if p2 in by_id:
            out.append(by_id[p2])
    c618 = by_id.get(0x618)
    if c618 and struct.unpack_from("<H", c618, 8)[0] > 0:
        out.append(c618)
    return b"".join(out)


def build_pack_charts(base_raw: bytes, new_compressed_chunks: list[bytes],
                      template_compressed: bytes) -> bytes:
    base_chunks = split_pack_chunks(base_raw, 111)
    header = 190 * 4
    positions = []
    all_data = []
    pos = header

    def add(c):
        nonlocal pos
        positions.append(pos)
        all_data.append(c)
        pos += len(c)

    for c in base_chunks:
        add(c)
    for c in new_compressed_chunks:
        add(c)
    # RANDOM: alias a la plantilla (mismo offset que ya existe, sin duplicar)
    # Se resuelve abajo; usamos el offset del chunk 0 (chart de "A").
    out = bytearray(header)
    for i in range(111 + len(new_compressed_chunks)):
        struct.pack_into("<I", out, 4 * i, positions[i])
    struct.pack_into("<I", out, 4 * 189, positions[0])
    out += b"".join(all_data)
    size = align_up(len(out), SECTOR)
    out += b"\0" * (size - len(out))
    return bytes(out)


# ---------------------------------------------------------------------------
# SD_CALL.IRX: tabla de offsets de SD.BIN
# ---------------------------------------------------------------------------
def build_sd_call_irx(orig: bytes, old_sd_size: int, new_preview_slots: int) -> bytes:
    """Amplia la tabla interna de SD_CALL.IRX para los nuevos IDs de preview.

    La tabla original (vaddr 0x1808c, 159 entradas x 12 bytes) mapea
    id_sound & 0xff -> (bloque_inicial_SD.BIN, bloques, 0x6e).  Los IDs de
    preview originales son 256+indice (299..414); los nuevos son 415..492
    (indices 159..236), que antes caian fuera de la tabla y sonaban como
    voces del anunciador.  Se copia la tabla a vaddr 0x6c000 (256 entradas),
    ampliando el segmento PT_LOAD de 0x19940 a 0x6cc00 bytes y actualizando
    las referencias con relocalizacion HI16/LO16.
    """
    assert len(orig) >= 0x199e0 and orig[:4] == b"\x7fELF"
    p_off = 0xa0
    old_filesz = 0x19940
    old_memsz = 0x6be30
    old_load_end = p_off + old_filesz
    assert old_load_end == 0x199e0
    e_phoff = struct.unpack_from("<I", orig, 0x1c)[0]
    e_phnum = struct.unpack_from("<H", orig, 0x2c)[0]
    e_shoff = struct.unpack_from("<I", orig, 0x20)[0]
    e_shentsize = struct.unpack_from("<H", orig, 0x2e)[0]
    e_shnum = struct.unpack_from("<H", orig, 0x30)[0]
    ph = None
    for i in range(e_phnum):
        o = e_phoff + i * 0x20
        vals = struct.unpack_from("<IIIIIIII", orig, o)
        if vals[0] == 1 and vals[1] == p_off:
            ph = (o, vals)
            break
    assert ph is not None
    pho, pv = ph
    assert pv[4] == old_filesz and pv[5] == old_memsz, pv
    # tabla original
    tbl_off = 0x1812c
    old_count = 159
    ent_size = 12
    old_tbl = orig[tbl_off:tbl_off + old_count * ent_size]
    assert len(old_tbl) == old_count * ent_size
    # comprobar que la primera entrada tenga el formato esperado
    a, b, c = struct.unpack_from("<3I", old_tbl, 0)
    assert a == 0 and b == 125 and c == 0x6e, (a, b, c)
    new_table = bytearray(256 * ent_size)
    new_table[:old_count * ent_size] = old_tbl
    # BGM Nonstop/Challenge: SD.BIN entrada 38 (sound id 0x126) pasa a ser el
    # loop E04T1J8F copiado de MAX2 SD.BIN entrada 27 (296 sectores).
    a38, b38, c38 = struct.unpack_from("<3I", new_table, 38 * ent_size)
    assert (a38, b38, c38) == (0x237D, 1067, 0x6E), (hex(a38), b38, hex(c38))
    struct.pack_into("<3I", new_table, 38 * ent_size, 0x237D, 0x128, 0x6E)
    slot_blocks = SD_PREVIEW_SLOT // SECTOR       # 371
    assert old_sd_size % SECTOR == 0
    base_block = old_sd_size // SECTOR
    for i in range(new_preview_slots):
        idx = old_count + i
        assert idx < 256
        struct.pack_into("<3I", new_table, idx * ent_size,
                         base_block + i * slot_blocks, slot_blocks, 0x6e)
    table_va = 0x6c000
    table_size = len(new_table)                   # 0xc00
    new_filesz = table_va + table_size            # 0x6cc00
    new_memsz = new_filesz
    delta = new_filesz - old_filesz               # desplazamiento del resto del fichero
    new_load_end = p_off + new_filesz
    out = bytearray(orig[:old_load_end])
    out.extend(b"\0" * (new_load_end - len(out)))
    table_fo = p_off + table_va
    out[table_fo:table_fo + table_size] = new_table
    out.extend(orig[old_load_end:])
    # actualizar cabecera ELF + program header
    new_shoff = e_shoff + delta
    struct.pack_into("<I", out, 0x20, new_shoff)
    struct.pack_into("<IIIIIIII", out, pho, 1, pv[1], pv[2], pv[3],
                     new_filesz, new_memsz, pv[6], pv[7])
    # actualizar sh_offset de las secciones movidas
    for i in range(e_shnum):
        src = e_shoff + i * e_shentsize
        dst = new_shoff + i * e_shentsize
        sh_off = struct.unpack_from("<I", orig, src + 16)[0]
        if sh_off >= old_load_end:
            struct.pack_into("<I", out, dst + 16, sh_off + delta)
    # parchear referencias a la tabla: lui v1,0x2 ; addiu v1,v1,-0x7f74 -> 0x6c000
    # (con relocalizaciones HI16/LO16 intactas; el loader sumara la base del modulo)
    fo = p_off + 0x2c98
    w = struct.unpack_from("<I", out, fo)[0]
    assert (w >> 26) == 0x0F and (w & 0xFFFF) == 0x0002, hex(w)
    struct.pack_into("<I", out, fo, (w & 0xFFFF0000) | 0x0007)
    fo = p_off + 0x2c9c
    w = struct.unpack_from("<I", out, fo)[0]
    assert (w >> 26) == 0x09 and (w & 0xFFFF) == 0x808C, hex(w)
    struct.pack_into("<I", out, fo, (w & 0xFFFF0000) | 0xC000)
    return bytes(out)


# ---------------------------------------------------------------------------
# SD.BIN
# ---------------------------------------------------------------------------
def parse_sd_entries(iso_path, lba, size):
    out = []
    with open(iso_path, "rb") as f:
        f.seek(lba * SECTOR)
        P = 0
        while P + 0x20 <= size:
            f.seek(lba * SECTOR + P)
            h = f.read(0x20)
            if h[:4] != b"Svag":
                break
            total, freq, ch, inter, ls, le = struct.unpack_from("<IIIIII", h, 4)
            slot = align_up(0x810 + total, SECTOR)
            out.append(dict(index=len(out), pos=P, total=total, freq=freq,
                            channels=ch, interleave=inter, slot=slot))
            if slot == 0:
                break
            P += slot
    return out


def read_file_range(path, offset, size):
    with open(path, "rb") as f:
        f.seek(offset)
        return f.read(size)


def copy_file_range(src_path, src_off, dst_f, dst_off, size, chunk=4 * 1024 * 1024):
    dst_f.seek(dst_off)
    with open(src_path, "rb") as sf:
        sf.seek(src_off)
        left = size
        while left > 0:
            b = sf.read(min(chunk, left))
            if not b:
                raise IOError("lectura corta copiando rango")
            dst_f.write(b)
            left -= len(b)


# ---------------------------------------------------------------------------
# Carga de datos
# ---------------------------------------------------------------------------
def build_pack571_split(base_raw: bytes, base_count: int, new_chunks: list[bytes],
                        total: int, template_index: int, extra_segments):
    """Pack571 dividido: fichero con cabecera+chunks base y chunks nuevos en RAM extra.

    Devuelve (fichero_pack571, [(vaddr, bytes), ...]).
    La tabla de offsets usa direcciones relativas a PACK571_VA (0x976000); el
    codigo del motor hace `addu base, offset` a 32 bits, por lo que los chunks
    nuevos pueden vivir en segmentos PT_LOAD adicionales.
    """
    base_chunks = split_pack_chunks(base_raw, base_count)
    header = total * 4
    out = bytearray(header)
    pos = header
    base_offsets = []
    for c in base_chunks:
        struct.pack_into("<I", out, 4 * len(base_offsets), pos)
        base_offsets.append(pos)
        out += c
        pos += len(c)
    seg_bufs = [bytearray() for _ in extra_segments]
    seg_pos = [0] * len(extra_segments)
    seg_idx = 0
    new_offsets = []
    for j, c in enumerate(new_chunks):
        while seg_idx < len(extra_segments) and seg_pos[seg_idx] + len(c) > extra_segments[seg_idx][1]:
            seg_idx += 1
        if seg_idx >= len(extra_segments):
            raise RuntimeError(f"pack571: chunks nuevos no caben en segmentos extra (chunk {j}, {len(c)} B)")
        p = align_up(seg_pos[seg_idx], 4)
        if p + len(c) > extra_segments[seg_idx][1]:
            raise RuntimeError(f"pack571: chunk {j} no cabe alineado en segmento {seg_idx}")
        if p > len(seg_bufs[seg_idx]):
            seg_bufs[seg_idx].extend(b"\0" * (p - len(seg_bufs[seg_idx])))
        seg_bufs[seg_idx].extend(c)
        seg_pos[seg_idx] = p + len(c)
        addr = extra_segments[seg_idx][0] + p
        off = (addr - PACK571_VA) & 0xFFFFFFFF
        new_offsets.append(off)
        struct.pack_into("<I", out, 4 * (base_count + j), off)
    # RANDOM -> chunk plantilla de la base
    struct.pack_into("<I", out, 4 * (total - 1), base_offsets[template_index])
    size = align_up(len(out), SECTOR)
    out += b"\0" * (size - len(out))
    segs_out = []
    for (va, cap), buf in zip(extra_segments, seg_bufs):
        assert len(buf) <= cap
        segs_out.append((va, bytes(buf)))
    return bytes(out), segs_out


def read_name_table(elf: bytes, file_off: int, expected: int):
    """Lee una tabla de punteros VA a cadenas de 6 letras y devuelve (nombres, ptrs)."""
    names, ptrs = [], []
    for i in range(expected):
        ptr = struct.unpack_from("<I", elf, file_off + i * 4)[0]
        o = ptr - 0xFFF80
        if not (0 <= o < len(elf)):
            raise RuntimeError(f"puntero de nombre fuera del ELF en {file_off:#x}[{i}]")
        en = elf.find(b"\0", o, o + 16)
        if en < 0:
            raise RuntimeError(f"cadena sin NUL en {file_off:#x}[{i}]")
        s = elf[o:en].decode("ascii")
        if not s or any(c < "a" or c > "z" for c in s):
            raise RuntimeError(f"nombre invalido {s!r} en {file_off:#x}[{i}]")
        names.append(s)
        ptrs.append(ptr)
    if len(set(names)) != len(names):
        raise RuntimeError(f"nombres duplicados en tabla {file_off:#x}")
    return names, ptrs


def donor_video_by_name(g, lists, frame_table_off: int, name: str):
    main, cc, ps = lists
    if name in main:
        idx = main.index(name)
    elif name in cc:
        idx = len(main) + cc.index(name)
    elif name in ps:
        idx = len(main) + len(cc) + ps.index(name)
    else:
        raise RuntimeError(f"video {name!r} no existe en el donante {g.profile.elf_name}")
    ptr = struct.unpack_from("<I", g.elf, frame_table_off + idx * 4)[0]
    ft_va = g.profile.file_table + 0xFFF80
    if ptr < ft_va or (ptr - ft_va) % 8:
        raise RuntimeError(f"puntero FrameInfo invalido para {name!r}: {ptr:#x}")
    ent_idx = (ptr - ft_va) // 8
    return idx, g.file_entries()[ent_idx]


def finalize_elf_segments(elf: bytearray, segments):
    """Anade segmentos PT_LOAD extra a la tabla de program headers de 0x34.

    El loader de PS2/PCSX2 lee los program headers junto al ELF header; por eso
    la tabla debe vivir en 0x34 (el hueco hasta 0x100 se reserva desplazando
    PH0 de 0x80 a 0x100). Los datos de los segmentos se anexan al final.
    """
    e_phoff = struct.unpack_from("<I", elf, 0x1C)[0]
    e_phnum = struct.unpack_from("<H", elf, 0x2C)[0]
    assert e_phoff == 0x34 and e_phnum == 2, (hex(e_phoff), e_phnum)
    phdrs = [struct.unpack_from("<IIIIIIII", elf, e_phoff + i * 0x20) for i in range(e_phnum)]
    for va, data in segments:
        while len(elf) % 16:
            elf.append(0)
        off = len(elf)
        elf.extend(data)
        phdrs.append((1, off, va, va, len(data), len(data), 6, 0x10))
    assert len(phdrs) * 0x20 <= 0x100 - 0x34, len(phdrs)
    for i, p in enumerate(phdrs):
        struct.pack_into("<IIIIIIII", elf, 0x34 + i * 0x20, *p)
    struct.pack_into("<I", elf, 0x1C, 0x34)
    struct.pack_into("<H", elf, 0x2C, len(phdrs))
    print(f"ELF segmentos extra: {len(segments)} (total PHDR={len(phdrs)}, "
          f"tabla en 0x34, elfsize={len(elf):#x})")


ARCADE_PNG_FILES = {
    "ready": "ready.png",
    "here": "here we go.png",
    "cleared": "cleared.png",
    "failed": "failed.png",
}


def resolve_arcade_dir(explicit: str | None = None) -> Path | None:
    """Devuelve la carpeta con los 4 PNG opcionales de la hoja arcade, o None."""
    candidates: list[Path] = []
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_absolute():
            p = Path.cwd() / p
        candidates.append(p)
    else:
        candidates += [
            APP_DIR / "assets" / "arcade" / "PNG",
            APP_DIR / "assets" / "arcade",
            APP_DIR / "arcade" / "PNG",
            APP_DIR / "arcade",
        ]
    for d in candidates:
        d = d.resolve()
        if all((d / f).is_file() for f in ARCADE_PNG_FILES.values()):
            return d
    if explicit:
        raise SystemExit(
            f"ERROR: --arcade-dir {explicit}: faltan PNGs opcionales "
            f"({', '.join(ARCADE_PNG_FILES.values())})."
        )
    return None


def build_arcade_ready_stream(base, png_dir: Path):
    """Reemplazo OPCIONAL de la hoja TCB 512x480 de READY/HERE WE GO/CLEARED/FAILED
    (FILEDATA id 570, stream LZ en offset 0x202E6) por los PNG arcade del usuario.
    Si png_dir es None o faltan PNGs, devuelve None y se conserva la hoja original."""
    if png_dir is None or not all((png_dir / f).is_file() for f in ARCADE_PNG_FILES.values()):
        return None
    from PIL import Image
    import numpy as np
    from ddromnimix.tcb import tcb_to_rgba, _palette_filter
    STREAM_OFF, NEXT_OFF = 0x202E6, 0x30700
    avail = NEXT_OFF - STREAM_OFF
    raw = base.read_entry(570)
    orig_tcb = lz_decode(raw, pos=STREAM_OFF, end=NEXT_OFF)
    assert orig_tcb[:4] == b"TCB\0", orig_tcb[:8]
    w, h, rgba = tcb_to_rgba(orig_tcb)
    assert (w, h) == (512, 480), (w, h)
    arr = np.frombuffer(rgba, dtype=np.uint8).reshape(480, 512, 4).copy()
    bands = {
        "ready":   (86, 6, 425, 64),
        "here":    (38, 82, 480, 140),
        "cleared": (26, 152, 504, 264),
        "failed":  (72, 288, 442, 393),
    }
    for nm, (x0, y0, x1, y1) in bands.items():
        if nm in ("ready", "here"):
            arr[y0:y1, x0:x1] = 0
        else:
            arr[y0:y1, x0:x1] = (0, 0, 0, 255)
    img = Image.fromarray(arr, "RGBA")
    for nm, (x0, y0, x1, y1) in bands.items():
        p = Image.open(png_dir / ARCADE_PNG_FILES[nm]).convert("RGBA")
        bw, bh = x1 - x0, y1 - y0
        s = min(bw / p.width, bh / p.height)
        nw, nh = max(1, int(round(p.width * s))), max(1, int(round(p.height * s)))
        q = p.resize((nw, nh), Image.LANCZOS)
        img.paste(q, (x0 + (bw - nw) // 2, y0 + (bh - nh) // 2), q)
    a = np.array(img)
    opaque = a[:, :, 3] > 127
    rgb = a[:, :, :3].copy()
    tmp = rgb.copy()
    tmp[~opaque] = (255, 0, 255)
    qim = Image.fromarray(tmp, "RGB").quantize(
        colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    pal = qim.getpalette()[:255 * 3]
    idx = np.array(qim, dtype=np.uint8)
    idx = np.where(opaque, idx.astype(np.int32) + 1, 0).astype(np.uint8)
    assert not ((opaque) & (idx == 0)).any()
    logical = [0]
    for i in range(255):
        R, G, B = pal[i * 3:i * 3 + 3]
        logical.append((0x80 << 24) | (B << 16) | (G << 8) | R)
    logical += [0] * (256 - len(logical))
    stored = _palette_filter(logical, 256)
    extra = orig_tcb[0x50 + 512 * 480:0x50 + 0x3C010]
    new_tcb = bytes(orig_tcb[:0x50]) + idx.tobytes() + bytes(extra) + struct.pack("<256I", *stored)
    assert len(new_tcb) == len(orig_tcb)
    comp = lz_compress(new_tcb)
    assert len(comp) <= avail, (len(comp), avail)
    return STREAM_OFF, avail, comp


def build_omnimix_title_stream(base):
    """Replace the DDR EXTREME title/menu logo (FILEDATA id 569, stream 8,
    0x497B7..0x74DDB, 640x448 8bpp LZ TCB) with the custom 'オムニミックス' badge.
    Uses assets/omnimix_badge.png when present (cross-platform), or generates it
    dynamically with NotoSansCJK-Black.ttc as a fallback."""
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    import numpy as np
    from ddromnimix.tcb import tcb_to_rgba, _palette_filter
    badge_path = APP_DIR / "assets" / "omnimix_badge.png"
    font_path = "/usr/share/fonts/noto-cjk/NotoSansCJK-Black.ttc"
    if not badge_path.is_file() and not Path(font_path).is_file():
        return None
    STREAM_OFF, NEXT_OFF = 0x497B7, 0x74DDB
    avail = NEXT_OFF - STREAM_OFF
    raw = base.read_entry(569)
    orig_tcb = lz_decode(raw, pos=STREAM_OFF, end=NEXT_OFF)
    assert orig_tcb[:4] == b"TCB\0", orig_tcb[:8]
    w, h, rgba = tcb_to_rgba(orig_tcb)
    assert (w, h) == (640, 448), (w, h)
    orig = Image.frombytes("RGBA", (w, h), rgba)

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    cx, cy = 320, 62
    if badge_path.is_file():
        badge = Image.open(badge_path).convert("RGBA")
        overlay.paste(badge, (cx - badge.width // 2, cy - badge.height // 2), badge)
    else:
        font_ja = ImageFont.truetype(font_path, 36, index=0)
        text = "オムニミックス"
        tmp = ImageDraw.Draw(overlay)
        bbox = tmp.textbbox((0, 0), text, font=font_ja, stroke_width=4)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        pad_x, pad_y, skew = 22, 6, 16
        bx0, by0 = cx - tw // 2 - pad_x, cy - th // 2 - pad_y
        bx1, by1 = cx + tw // 2 + pad_x, cy + th // 2 + pad_y
        poly_outer = [(bx0 + skew, by0), (bx1 + skew, by0), (bx1 - skew, by1), (bx0 - skew, by1)]
        poly_inner = [(bx0 + skew + 4, by0 + 4), (bx1 + skew - 4, by0 + 4),
                      (bx1 - skew - 4, by1 - 4), (bx0 - skew + 4, by1 - 4)]

        glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(glow).polygon(poly_outer, fill=(80, 255, 40, 200))
        glow = glow.filter(ImageFilter.GaussianBlur(6))
        overlay = Image.alpha_composite(overlay, glow)

        d = ImageDraw.Draw(overlay)
        d.polygon(poly_outer, fill=(195, 255, 30, 255))
        d.polygon(poly_inner, fill=(6, 26, 12, 245))
        tx = cx - (bbox[0] + bbox[2]) // 2
        ty = cy - (bbox[1] + bbox[3]) // 2
        d.text((tx, ty), text, font=font_ja, fill=(0, 0, 0, 255), stroke_width=5, stroke_fill=(0, 0, 0, 255))

        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).text((tx, ty), text, font=font_ja, fill=255)
        grad = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ga = np.array(grad)
        for y in range(max(0, by0), min(h, by1 + 1)):
            t = max(0.0, min(1.0, (y - (cy - th // 2)) / max(1, th)))
            ga[y, :, 0] = int(255 * (1 - t) + 170 * t)
            ga[y, :, 1] = 255
            ga[y, :, 2] = int(120 * (1 - t) + 30 * t)
            ga[y, :, 3] = 255
        overlay.paste(Image.fromarray(ga, "RGBA"), (0, 0), mask)

    comp_img = Image.alpha_composite(orig, overlay)
    q = comp_img.convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    idx = np.array(q, dtype=np.uint8)
    pal_rgb = q.getpalette()[:256 * 3]
    logical = [(0x80 << 24) | (pal_rgb[i * 3 + 2] << 16) | (pal_rgb[i * 3 + 1] << 8) | pal_rgb[i * 3]
               for i in range(256)]
    stored = _palette_filter(logical, 256)
    extra = orig_tcb[0x50 + w * h:0x50 + w * h + 0x10]
    new_tcb = bytes(orig_tcb[:0x50]) + idx.tobytes() + bytes(extra) + struct.pack("<256I", *stored)
    assert len(new_tcb) == len(orig_tcb)
    comp = lz_compress(new_tcb)
    assert len(comp) <= avail, (len(comp), avail)
    return STREAM_OFF, avail, comp


def build_omnimix_bg_stream(base):
    """Replace 'DanceDanceRevolution' in the shared menu/song-select background
    (FILEDATA id 566, stream 18, 0x1082F..0x1637C, 640x448 4bpp LZ TCB) with
    'DDR オムニミックス', keeping the original 4-arrow clover icon and palette."""
    from PIL import Image, ImageDraw, ImageFont
    import numpy as np
    from ddromnimix.tcb import tcb_to_rgba
    font_path = "/usr/share/fonts/noto-cjk/NotoSansCJK-Black.ttc"
    if not Path(font_path).is_file():
        return None
    STREAM_OFF, NEXT_OFF = 0x1082F, 0x1637C
    avail = NEXT_OFF - STREAM_OFF
    raw = base.read_entry(566)
    orig_tcb = lz_decode(raw, pos=STREAM_OFF, end=NEXT_OFF)
    assert orig_tcb[:4] == b"TCB\0", orig_tcb[:8]
    w, h, _ = tcb_to_rgba(orig_tcb)
    assert (w, h) == (640, 448), (w, h)

    packed = np.frombuffer(orig_tcb[0x50:0x50 + (w * h // 2)], dtype=np.uint8)
    idx = np.empty(w * h, dtype=np.uint8)
    idx[0::2] = packed & 0x0F
    idx[1::2] = (packed >> 4) & 0x0F
    idx2d = idx.reshape(h, w).copy()

    bg_idx, fg_idx = 0, 10
    # Flatten dark bottom bar for clean visuals + tighter LZ, preserving clover
    idx2d[410:427, 0:420] = bg_idx
    idx2d[410:427, 444:640] = bg_idx
    clover = idx2d[410:427, 420:444]
    clover[clover == 1] = bg_idx
    clover[clover == 3] = bg_idx

    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    font_ja = ImageFont.truetype(font_path, 14, index=0)
    text = "DDR オムニミックス"
    bbox = d.textbbox((0, 0), text, font=font_ja)
    ty = 418 - (bbox[1] + bbox[3]) // 2
    d.text((448, ty), text, font=font_ja, fill=255)
    m = np.array(mask)
    idx2d[410:427, 444:638][m[410:427, 444:638] > 110] = fg_idx

    flat = idx2d.reshape(-1)
    repacked = (flat[0::2] & 0x0F) | ((flat[1::2] & 0x0F) << 4)
    new_tcb = bytes(orig_tcb[:0x50]) + repacked.tobytes() + bytes(orig_tcb[0x50 + (w * h // 2):])
    assert len(new_tcb) == len(orig_tcb)
    comp = lz_compress(new_tcb)
    assert len(comp) <= avail, (len(comp), avail)
    return STREAM_OFF, avail, comp


def build_omnimix_sort_sheet_stream(base):
    """Replace 'PLAYER'S / BEST' in the Select Music sort sheet (FILEDATA id 570,
    stream 34, 0xB86E6..0xBCC3E, 320x240 8bpp LZ TCB) with 'SORT / FEET'."""
    from PIL import Image, ImageDraw, ImageFont
    import numpy as np
    from ddromnimix.tcb import tcb_to_rgba, _palette_filter
    font_path = "/usr/share/fonts/noto-cjk/NotoSansCJK-Black.ttc"
    if not Path(font_path).is_file():
        return None
    STREAM_OFF, NEXT_OFF = 0xB86E6, 0xBCC3E
    avail = NEXT_OFF - STREAM_OFF
    raw = base.read_entry(570)
    orig_tcb = lz_decode(raw, pos=STREAM_OFF, end=NEXT_OFF)
    assert orig_tcb[:4] == b"TCB\0", orig_tcb[:8]
    w, h, rgba = tcb_to_rgba(orig_tcb)
    assert (w, h) == (320, 240), (w, h)

    orig = Image.frombytes("RGBA", (w, h), rgba)
    arr = np.array(orig)
    cream_rgb = tuple(int(c) for c in np.median(arr[175:178, 34:78, :3], axis=(0, 1)))
    new_img = orig.copy()
    d = ImageDraw.Draw(new_img)
    d.rectangle([32, 175, 89, 205], fill=cream_rgb + (255,))
    f_top = ImageFont.truetype(font_path, 10, index=0)
    f_bot = ImageFont.truetype(font_path, 13, index=0)
    for txt, font, cy in [("SORT", f_top, 182), ("FEET", f_bot, 195)]:
        bb = d.textbbox((0, 0), txt, font=font)
        tx = 60 - (bb[0] + bb[2]) // 2
        ty = cy - (bb[1] + bb[3]) // 2
        d.text((tx, ty), txt, font=font, fill=(12, 12, 12, 255))

    out_arr = np.array(new_img)
    trans = out_arr[:, :, 3] <= 127
    rgb_work = out_arr[:, :, :3].copy()
    rgb_work[trans] = (255, 0, 255)
    q = Image.fromarray(rgb_work, "RGB").quantize(
        colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
    )
    idx = np.array(q, dtype=np.uint8)
    idx = np.where(trans, 0, idx + 1).astype(np.uint8)
    pal = q.getpalette()[:255 * 3]
    logical = [0]
    for i in range(255):
        R, G, B = pal[i * 3:i * 3 + 3]
        logical.append((0x80 << 24) | (B << 16) | (G << 8) | R)
    stored = _palette_filter(logical, 256)
    extra = orig_tcb[0x50 + w * h:0x50 + w * h + 0x10]
    new_tcb = bytes(orig_tcb[:0x50]) + idx.tobytes() + bytes(extra) + struct.pack("<256I", *stored)
    assert len(new_tcb) == len(orig_tcb)
    comp = lz_compress(new_tcb)
    assert len(comp) <= avail, (len(comp), avail)
    return STREAM_OFF, avail, comp


def main():
    t0 = time.time()
    dry = json.loads(DRY_RUN.read_text(encoding="utf-8"))
    assert dry["ok"] and len(dry["songs"]) == NEW_COUNT
    songs = dry["songs"]
    print(f"Songs plan: {len(songs)}; total final {BASE_SONGS + len(songs)}")

    # ------------------------------------------------------------------ base
    base = Game(BASE_ISO)
    base_elf_orig = base.elf
    entries = {e.id: e for e in base.file_entries()}
    fd_info_base = find_dir_record(BASE_ISO, "DATA/FILEDATA.BIN")
    sd_info_base = find_dir_record(BASE_ISO, "DATA/SOUND/SD.BIN")
    elf_dir_info = find_dir_record(BASE_ISO, base.elf_name)
    irx_dir_info = find_dir_record(BASE_ISO, "IRX/SD_CALL.IRX")
    irx_orig = base.iso.read("IRX/SD_CALL.IRX")
    elf_info = base.iso.files[base.elf_name]
    fd_lba = fd_info_base["lba"]
    fd_old_size = fd_info_base["size"]
    assert fd_lba == 3072
    assert fd_old_size == 0x33782000
    old_fd_end_lba = fd_lba + align_up(fd_old_size, SECTOR) // SECTOR
    sd_lba = sd_info_base["lba"]
    sd_old_size = sd_info_base["size"]
    # tras FILEDATA estan los bancos DDREX.HD/BD/TD/_ST.TD; nuevo contenido
    # empieza despues de ellos (sin tocar su LBA ni contenido)
    append_lba = max(e.lba + align_up(e.size, SECTOR) // SECTOR
                     for e in base.iso.files.values()
                     if old_fd_end_lba <= e.lba < sd_lba)
    append_off = (append_lba - fd_lba) * SECTOR
    print(f"FILEDATA lba={fd_lba} old_sectors={fd_old_size // SECTOR} "
          f"append_lba={append_lba} append_off={append_off:#x}")

    # tablas originales
    base_meta = base_elf_orig[base.profile.meta:base.profile.meta + 120 * META_SIZE]
    base_preview = struct.unpack_from("<112I", base_elf_orig, PREVIEW_VA_OLD - 0xFFF80)
    base_audio = list(struct.unpack_from("<112I", base_elf_orig, AUDIO_VA_OLD - 0xFFF80))
    base_bg = list(struct.unpack_from("<112I", base_elf_orig, BG_VA_OLD - 0xFFF80))
    assert base_preview[111] == 295
    assert base_audio[111] == 0 and base_bg[111] == 0

    # packs originales
    pack571_old = base.read_entry(571)
    pack572_old = base.read_entry(572)
    pack573_old = base.read_entry(573)
    print(f"packs old: 571={len(pack571_old)} 572={len(pack572_old)} 573={len(pack573_old)}")

    # tabla de nombres base (profile.name_table es offset de fichero ELF)
    base_names = load_name_table(base)

    # nombres base -> title ptr para todos los tracks
    name_ptrs = {}
    for i in range(base.profile.name_table_slots):
        off = base.profile.name_table + i * base.profile.name_table_size
        if off + base.profile.name_table_size > len(base_elf_orig):
            break
        mid = struct.unpack_from("<I", base_elf_orig, off)[0]
        if mid:
            tp = struct.unpack_from("<I", base_elf_orig, off + 8)[0]
            if tp and mid not in name_ptrs:
                name_ptrs[mid] = tp

    # -------------------------------------------------------------- donantes
    donors = {}
    for key, path in (("SLPM_652.77", MAX2_ISO), ("SLPM_621.54", MAX_ISO)):
        g = Game(path)
        donors[key] = g
        print(f"donante {key}: {g.profile.title} songs={g.profile.song_count}")

    # nombres de donantes
    from ddromnimix.mapping import preview_indices, load_preview_svag
    max_preview_entries = {int(k): v for k, v in json.loads(
        MAX_PREVIEW_ENTRIES_PATH.read_text(encoding="utf-8")).items()}
    donor_meta = {}
    for key, g in donors.items():
        p = g.profile
        vals = None
        if p.preview_table is not None:
            vals = struct.unpack_from(f"<{p.song_count}I", g.elf, p.preview_table)
        mapping = load_preview_svag(key)
        if key == "SLPM_652.77":
            audio_fids = read_donor_audio_fids(g, M2_AUDIO_TABLE_OFF, p.song_count)
        else:
            audio_fids = read_donor_audio_fids(g, MX_AUDIO_TABLE_OFF, p.song_count)
        assert len(audio_fids) == p.song_count
        if key == "SLPM_621.54":
            assert sorted(max_preview_entries) == list(range(p.song_count))
        donor_meta[key] = dict(game=g, preview_vals=vals, mapping=mapping,
                               audio_fids=audio_fids,
                               preview_entries=max_preview_entries if key == "SLPM_621.54" else None,
                               charts=g.charts(), names=load_name_table(g))
    # comprobar que el plan (dry_run) usa el SVAG real de la tabla audio del donante
    for s in songs:
        true_fid = donor_meta[s["donor"]]["audio_fids"][s["donor_index"]]
        if s["svag_id"] != true_fid:
            raise RuntimeError(
                f"SVAG incoherente en plan para {s['title']!r}: "
                f"plan={s['svag_id']} tabla_audio={true_fid}")

    # ratings extra para canciones de MAX (su music_info no guarda dificultad)
    ex19 = json.loads(EX19_PATH.read_text(encoding="utf-8"))
    rem = json.loads(REMY_PATH.read_text(encoding="utf-8"))["songs"]

    def match_ratings(title):
        import re, unicodedata
        def norm(s):
            s = unicodedata.normalize("NFKC", s).lower()
            s = re.sub(r"[^0-9a-z\u3040-\u30ff\u4e00-\u9fff]+", "", s)
            return s
        nt = norm(title)
        for src, tag in ((ex19, "ex19"), (rem, "rem")):
            for k, v in src.items():
                nk = norm(k)
                if nk == nt or (nk.endswith("max") and nk[:-3] == nt) or (nt.endswith("max") and nt[:-3] == nk):
                    return v, tag, k
        # alias / titulos alternativos
        alias = {
            "fr..." : None,
        }
        return None, None, None

    # difficulty helper
    def nib(x):
        return max(0, min(15, int(x or 0)))

    def words_from_ratings(v):
        s = v.get("single", {}); d = v.get("double", {})
        beg = nib(s.get("beginner")) or 1
        w0 = (nib(s.get("light")) | (nib(s.get("standard")) << 4) |
              (nib(s.get("heavy")) << 8) | (nib(s.get("challenge")) << 12) |
              (beg << 16))
        w1 = (nib(d.get("light")) | (nib(d.get("standard")) << 4) |
              (nib(d.get("heavy")) << 8) | (nib(d.get("challenge")) << 12))
        return w0, w1

    # ---------------------------------------------------------------- charts
    new_chart_chunks = []
    for i, s in enumerate(songs):
        key = s["donor"]; di = s["donor_index"]
        if key not in donor_meta:
            raise RuntimeError(f"donante desconocido {key}")
        chart = donor_meta[key]["charts"][di]
        conv = convert_chart_to_extreme(chart)
        comp = lz_compress(conv)
        new_chart_chunks.append(comp)
    print(f"charts convertidos/comprimidos: {len(new_chart_chunks)} "
          f"total_lz={sum(len(c) for c in new_chart_chunks)} "
          f"max={max(len(c) for c in new_chart_chunks)}")

    # --------------------------------------------------------- assets reales
    from ddromnimix.tcb import tcb_to_rgba

    def tcb_dims_from_lz(stream: bytes):
        dec = lz_decode(stream)
        if dec[:4] != b"TCB\0":
            raise RuntimeError("stream LZ no decodifica a TCB")
        w, h, _ = tcb_to_rgba(dec)
        return w, h

    def validate_pack571_chunk(chunk: bytes):
        if len(chunk) < 16 or struct.unpack_from("<I", chunk, 0)[0] != 8:
            raise RuntimeError(f"pack571 chunk con cabecera inesperada: {chunk[:8].hex()}")
        second = struct.unpack_from("<I", chunk, 4)[0]
        if not (8 < second < len(chunk)):
            raise RuntimeError(f"pack571 chunk offset2 invalido: {second}")
        d1 = tcb_dims_from_lz(chunk[8:second])
        d2 = tcb_dims_from_lz(chunk[second:])
        if d1 != (192, 32) or d2 != (256, 80):
            raise RuntimeError(f"pack571 chunk dims inesperadas: {d1} {d2}")

    # --- tablas de nombres/videos EXTREME y donantes
    ext_main, ext_main_ptrs = read_name_table(base_elf_orig, EXT_NAME_MAIN_VA - 0xFFF80, EXT_NAME_MAIN_COUNT)
    ext_cc, ext_cc_ptrs = read_name_table(base_elf_orig, EXT_NAME_CC_VA - 0xFFF80, EXT_NAME_CC_COUNT)
    ext_ps, ext_ps_ptrs = read_name_table(base_elf_orig, EXT_NAME_PS_VA - 0xFFF80, EXT_NAME_PS_COUNT)
    ext_frame_ptrs = list(struct.unpack_from(f"<{EXT_FRAME_COUNT}I", base_elf_orig,
                                             EXT_FRAME_TABLE_VA - 0xFFF80))
    g_m2 = donors["SLPM_652.77"]; g_mx = donors["SLPM_621.54"]
    m2_main, _ = read_name_table(g_m2.elf, M2_NAME_MAIN_OFF, M2_NAME_MAIN_COUNT)
    m2_cc, _ = read_name_table(g_m2.elf, M2_NAME_CC_OFF, M2_NAME_CC_COUNT)
    m2_ps, _ = read_name_table(g_m2.elf, M2_NAME_PS_OFF, M2_NAME_PS_COUNT)
    mx_main, _ = read_name_table(g_mx.elf, MX_NAME_MAIN_OFF, MX_NAME_MAIN_COUNT)
    mx_cc, _ = read_name_table(g_mx.elf, MX_NAME_CC_OFF, MX_NAME_CC_COUNT)
    mx_ps, _ = read_name_table(g_mx.elf, MX_NAME_PS_OFF, MX_NAME_PS_COUNT)
    m2_lists = (m2_main, m2_cc, m2_ps)
    ext_all_names = set(ext_main) | set(ext_cc) | set(ext_ps)

    def load_donor_scripts(g, fid: int, count: int):
        raw = g.read_entry(fid)
        offs = struct.unpack_from(f"<{count}I", raw, 0)
        out = []
        for i in range(count):
            end = offs[i + 1] if i + 1 < count else len(raw)
            dec = lz_decode(raw[offs[i]:end])
            if len(dec) < 12 or struct.unpack_from("<H", dec, 4)[0] != 5 or struct.unpack_from("<H", dec, 6)[0] != 0:
                raise RuntimeError(f"script inesperado en {g.profile.elf_name} fid {fid} idx {i}")
            n = struct.unpack_from("<I", dec, 8)[0]
            ent_off = (n + 3) * 4
            p = ent_off + n * 4
            if p + 4 > len(dec):
                raise RuntimeError(f"script truncado en {g.profile.elf_name} fid {fid} idx {i}")
            scount = struct.unpack_from("<I", dec, p)[0]
            p += 4
            strs = []
            for _ in range(scount):
                w = struct.unpack_from("<I", dec, p)[0]
                p += 4
                s = ""
                for k in range(6):
                    ch = (w >> (5 * k)) & 0x1F
                    s += chr(ord("a") + ch) if ch < 27 else "\0"
                s = s.split("\0", 1)[0]
                if len(s) != 6:
                    raise RuntimeError(f"nombre de script invalido {s!r} en {g.profile.elf_name} idx {i}")
                strs.append(s)
            out.append(dict(dec=dec, n=n, ent_off=ent_off, strs=strs))
        return out

    mx_scripts = load_donor_scripts(g_mx, 410, 44)
    m2_scripts = load_donor_scripts(g_m2, 668, 74)

    # Nombres de video nuevos necesarios: lista ps y nombres principales
    needed_ps = set()
    needed_main = set()
    for s in songs:
        key = s["donor"]; di = s["donor_index"]
        if key == "SLPM_652.77":
            sc = m2_scripts[di]; d_ps = m2_ps
        else:
            sc = mx_scripts[di]; d_ps = mx_ps
        for name in sc["strs"]:
            if name not in ext_all_names:
                needed_main.add(name)
        for j in range(sc["n"]):
            b = sc["dec"][sc["ent_off"] + j * 4 + 1]
            if 100 <= b < 100 + len(d_ps):
                ps_name = d_ps[b - 100]
                if ps_name not in ext_ps:
                    needed_ps.add(ps_name)
    new_ps_names = sorted(needed_ps)
    new_main_names = sorted(needed_main)
    assert not (set(new_main_names) & set(new_ps_names))
    new_main_base = 307 + len(new_ps_names)
    ps_vid = {name: 307 + i for i, name in enumerate(new_ps_names)}
    main_vid = {name: new_main_base + i for i, name in enumerate(new_main_names)}
    video_plan = []   # (vid, name, donor_entry)
    for name in new_ps_names:
        _, ent = donor_video_by_name(g_m2, m2_lists, M2_VIDEO_TABLE_OFF, name)
        video_plan.append((ps_vid[name], name, ent))
    for name in new_main_names:
        _, ent = donor_video_by_name(g_m2, m2_lists, M2_VIDEO_TABLE_OFF, name)
        video_plan.append((main_vid[name], name, ent))
    total_videos = 307 + len(new_ps_names) + len(new_main_names)
    assert [v for v, _, _ in video_plan] == list(range(307, total_videos))
    for vid, name, ent in video_plan:
        h = g_m2.read_filedata(ent.offset, 16)
        if struct.unpack_from("<I", h, 0)[0] != 672 or h[4:13] != b"FrameInfo":
            raise RuntimeError(f"video MAX2 {name!r} id {ent.id} no es FrameInfo: {h[:16].hex()}")
        if ent.size > 0xEF800:
            raise RuntimeError(f"video {name!r} demasiado grande para slot: {ent.size:#x}")
    print(f"videos nuevos: {len(video_plan)} (ps={len(new_ps_names)}, main={len(new_main_names)}), "
          f"tabla total={total_videos}")

    # --- pack573 real (scripts traducidos a las tablas/ids de EXTREME)
    new_pack573_chunks = []
    n_cc_changes = n_ps_changes = 0
    for s in songs:
        key = s["donor"]; di = s["donor_index"]
        if key == "SLPM_652.77":
            sc = m2_scripts[di]; d_cc = m2_cc; d_ps = m2_ps
        else:
            sc = mx_scripts[di]; d_cc = mx_cc; d_ps = mx_ps
        mod = bytearray(sc["dec"])
        n = sc["n"]; ent_off = sc["ent_off"]
        for j in range(n):
            pos = ent_off + j * 4 + 1
            b = mod[pos]
            if 20 <= b < 30:
                name = d_cc[b - 20]
                if name not in ext_cc:
                    raise RuntimeError(f"cc name {name!r} no existe en EXTREME")
                nb = 20 + ext_cc.index(name)
                if nb != b:
                    mod[pos] = nb; n_cc_changes += 1
            elif 100 <= b < 100 + len(d_ps):
                name = d_ps[b - 100]
                if name in ext_ps:
                    idx = ext_ps.index(name)
                else:
                    idx = EXT_NAME_PS_COUNT + new_ps_names.index(name)
                nb = 100 + idx
                if nb > 255:
                    raise RuntimeError("indice ps fuera de byte")
                if nb != b:
                    mod[pos] = nb; n_ps_changes += 1
        comp = lz_compress(bytes(mod))
        if lz_decode(comp) != bytes(mod):
            raise RuntimeError(f"recompresion script fallida para {s['title']!r}")
        new_pack573_chunks.append(comp)
    pack573_new = build_pack_with_chunks(pack573_old, 111, new_pack573_chunks, TOTAL_RECORDS, 50)
    assert len(pack573_new) <= 0x10000, hex(len(pack573_new))
    print(f"pack573 real: {len(pack573_new)} bytes; comandos traducidos cc={n_cc_changes} ps={n_ps_changes}")

    # --- pack571 real (etiquetas 192x32 + banners 256x80)
    m2_p571_raw = g_m2.read_entry(M2_BG_PACK_FILE_ID)
    m2_p571_offs = struct.unpack_from("<74I", m2_p571_raw, 0)
    m2_p571_chunks = [m2_p571_raw[m2_p571_offs[i]:(m2_p571_offs[i + 1] if i + 1 < 74 else len(m2_p571_raw))]
                      for i in range(74)]
    mx_pack407 = g_mx.entry_by_id(MX_BG_PACK_FILE_ID)
    mx_pack407_raw = g_mx.read_filedata(mx_pack407.offset, mx_pack407.size)
    mx_pack407_offs = struct.unpack_from("<44I", mx_pack407_raw, 0)
    mx_bg_sources = {}
    new_pack571_chunks = []
    for i, s in enumerate(songs):
        key = s["donor"]; di = s["donor_index"]
        if key == "SLPM_652.77":
            chunk = m2_p571_chunks[di]
        else:
            end = mx_pack407_offs[di + 1] if di + 1 < 44 else len(mx_pack407_raw)
            c = mx_pack407_raw[mx_pack407_offs[di]:end]
            hdr, lab_off, ban_off = struct.unpack_from("<3I", c, 0)
            if hdr != 12 or not (hdr < lab_off < ban_off < len(c)):
                raise RuntimeError(f"chunk pack407 MAX idx {di} invalido")
            bg_stream = c[hdr:lab_off]
            if tcb_dims_from_lz(bg_stream) != (320, 240):
                raise RuntimeError(f"fondo MAX idx {di} no es TCB 320x240")
            mx_bg_sources[di] = (mx_pack407.offset + mx_pack407_offs[di] + hdr,
                                 lab_off - hdr)
            label = c[lab_off:ban_off]
            banner = c[ban_off:]
            chunk = struct.pack("<II", 8, 8 + len(label)) + label + banner
        validate_pack571_chunk(chunk)
        new_pack571_chunks.append(chunk)
    # fichero 571 = cabecera+base; chunks nuevos en 3 segmentos PT_LOAD extra
    pack571_new, pack571_extra_segments = build_pack571_split(
        pack571_old, 111, new_pack571_chunks, TOTAL_RECORDS, 50, PACK571_EXTRA_SEGMENTS)
    assert len(pack571_new) <= 0x19E000 and PACK571_VA + len(pack571_new) <= 0xB14000
    assert PACK571_VA + len(pack571_new) <= PACK571_EXTRA_SEGMENTS[0][0]
    print(f"pack571 real: fichero={len(pack571_new)} + extra="
          f"{[len(b) for _, b in pack571_extra_segments]} "
          f"(caps={[c for _, c in PACK571_EXTRA_SEGMENTS]})")

    pack572_new = build_pack_charts(pack572_old, new_chart_chunks, None)
    assert len(pack572_new) <= 0xECC00, hex(len(pack572_new))
    print(f"packs new: 571_file={len(pack571_new)} extra571="
          f"{sum(len(b) for _, b in pack571_extra_segments)} 572={len(pack572_new)} 573={len(pack573_new)}")

    # ---------------------------------------------------- registros canciones
    base_used_orders = set()
    base_used_seq = set()
    base_used_tracks = set()
    base_base_names = set()
    for i in range(BASE_SONGS):
        r = base_meta[i * META_SIZE:(i + 1) * META_SIZE]
        base_used_orders.add(struct.unpack_from("<H", r, 0x0A)[0])
        base_used_seq.add(struct.unpack_from("<H", r, 0x16)[0])
        base_used_tracks.add(struct.unpack_from("<H", r, 0x14)[0])
        base_base_names.add(r[:6])
    assert len(base_used_orders) == 111 and base_used_orders == set(range(111))
    # seq: valores 0..239; asignamos valores libres para las nuevas
    free_seq = [x for x in range(240) if x not in base_used_seq]
    print(f"base seq usados={len(base_used_seq)} libres={len(free_seq)}")

    new_records = []
    for i, s in enumerate(songs):
        key = s["donor"]; di = s["donor_index"]
        dm = donor_meta[key]
        gd = dm["game"]; p = gd.profile
        r = gd.elf[p.meta + di * p.meta_size: p.meta + (di + 1) * p.meta_size]
        rec = bytearray(152)
        rec[0:6] = r[0:6]
        rec[6] = 5
        rec[7] = s["album"]
        struct.pack_into("<H", rec, 0x08, 111 + i + 1)          # internal 112..189
        struct.pack_into("<H", rec, 0x0A, 111 + i)              # order 111..188
        struct.pack_into("<H", rec, 0x0C, 0)
        struct.pack_into("<H", rec, 0x0E, 415 + i)              # preview value
        struct.pack_into("<HH", rec, 0x10, s["bpm_max"], s["bpm_min"])
        struct.pack_into("<H", rec, 0x14, s["music_id"])
        struct.pack_into("<H", rec, 0x16, free_seq[i])          # pcseq libre
        struct.pack_into("<I", rec, 0x18, 0)                    # hide=0
        struct.pack_into("<I", rec, 0x1C, 0)                    # adjust_mc=0
        struct.pack_into("<I", rec, 0x20, 0)
        flags = ALBUM_FLAGS.get(s["album"])
        if flags is None:
            raise RuntimeError(f"album sin mascara de carpeta: {s['album']} ({s['title']})")
        struct.pack_into("<I", rec, 0x2C, flags)                # serie/carpeta + flags
        # dificultad y radar
        if key == "SLPM_652.77":
            w0 = struct.unpack_from("<I", r, 0x24)[0]
            w1 = struct.unpack_from("<I", r, 0x28)[0]
            beg = ((w0 >> 16) & 0xF) or 1
            rec[0x24:0x28] = struct.pack("<I", (w0 & 0xFFFF) | (beg << 16))
            rec[0x28:0x2C] = struct.pack("<I", w1 & 0xFFFF)
            # radar MAX2: 5 grupos de 16 bytes [v1,v2,v3,0,w1,w2,w3,0]
            # EXTREME: 5 grupos de 18 bytes + 2 ceros al final.
            for grp in range(5):
                src = r[0x30 + grp * 16: 0x30 + (grp + 1) * 16]
                dst = 0x30 + grp * 18
                rec[dst:dst + 16] = src
                rec[dst + 16:dst + 18] = b"\0\0"
        else:
            manual_ratings = {
                "frec": ex19["FRECKLES-SOBAKASU (KCP Re-Edit)"],
                "yozo": ex19["YOZORA NO MUKO"],
            }
            ratings = manual_ratings.get(s["base_name"])
            tag = "manual" if ratings is not None else None
            kname = s["base_name"] if ratings is not None else None
            if ratings is None:
                ratings, tag, kname = match_ratings(s["title"])
            if ratings is None:
                # fallback por base_name/titulo exacto del manifiesto
                raise RuntimeError(f"sin dificultades para {s['title']!r} {s['base_name']!r}")
            w0, w1 = words_from_ratings(ratings)
            rec[0x24:0x28] = struct.pack("<I", w0)
            rec[0x28:0x2C] = struct.pack("<I", w1)
            # radar MAX: 5 grupos de 12 bytes (6 u16 sin pad)
            for grp in range(5):
                vals = struct.unpack_from("<6H", r, 0x20 + grp * 12)
                vals9 = [vals[0], vals[1], vals[2], 0, vals[3], vals[4], vals[5], 0, 0]
                struct.pack_into("<9H", rec, 0x30 + grp * 18, *vals9)
        # punteros runtime (init tambien los rellena)
        tp = name_ptrs.get(s["music_id"])
        if tp is None:
            raise RuntimeError(f"music_id {s['music_id']} sin title_ptr en EXTREME")
        struct.pack_into("<I", rec, 0x8C, tp)
        struct.pack_into("<I", rec, 0x90, META_VA + (111 + i) * META_SIZE)
        new_records.append(bytes(rec))

    # RANDOM a partir del registro base 111
    rand = bytearray(base_meta[111 * META_SIZE:112 * META_SIZE])
    struct.pack_into("<H", rand, 0x08, RANDOM_INTERNAL)
    struct.pack_into("<H", rand, 0x0A, 189)
    struct.pack_into("<H", rand, 0x0E, 295)
    struct.pack_into("<I", rand, 0x18, 0)
    rand_tp = name_ptrs.get(487)
    if rand_tp:
        struct.pack_into("<I", rand, 0x8C, rand_tp)
    struct.pack_into("<I", rand, 0x90, META_VA + 189 * META_SIZE)
    rand = bytes(rand)

    # 14e) desbloqueo por defecto: el campo +0x18 de cada registro META es un
    #      id de desbloqueo (0 = siempre disponible). Las 25 canciones base con
    #      id != 0 quedaban ocultas sin save; se ponen a 0. Ademas se inicializa
    #      el bitset de desbloqueo (SaveData+0x5BB0 = 0x2CB450) con los 44 ids
    #      activos (0x2CB450=0xFFFFFFFF, 0x2CB454=0x0000FFFF) al copiar el save
    #      por defecto, lo que libera tambien courses/opciones ligados a ids.
    base_unlocked = bytearray(base_meta[0:BASE_SONGS * META_SIZE])
    base_hidden = 0
    for i in range(BASE_SONGS):
        ho = i * META_SIZE + 0x18
        if struct.unpack_from("<Q", base_unlocked, ho)[0] != 0:
            base_hidden += 1
        struct.pack_into("<Q", base_unlocked, ho, 0)
    meta = bytearray(META_CAP * META_SIZE)
    meta[0:BASE_SONGS * META_SIZE] = base_unlocked
    for i, rec in enumerate(new_records):
        o = (111 + i) * META_SIZE
        meta[o:o + META_SIZE] = rec
    meta[189 * META_SIZE:190 * META_SIZE] = rand
    # registros 190,191 quedan a cero (centinelas)
    print(f"META canciones base desbloqueadas: {base_hidden} registros hide 0x18 -> 0")

    preview_tbl = [0] * PREVIEW_CAP
    for i in range(BASE_SONGS):
        preview_tbl[i] = base_preview[i]
    for i in range(NEW_COUNT):
        preview_tbl[111 + i] = 415 + i
    preview_tbl[189] = base_preview[111]

    # --------------------------------------------------- recursos FILEDATA
    # asignacion de offsets (en bytes desde el inicio de FILEDATA)
    cur = append_off
    layout = {}

    def alloc(data_len, align=SECTOR):
        nonlocal cur
        cur = align_up(cur, align)
        off = cur
        cur += data_len
        return off

    # 1) packs
    off571 = alloc(len(pack571_new)); layout["pack571"] = (off571, len(pack571_new))
    off572 = alloc(len(pack572_new)); layout["pack572"] = (off572, len(pack572_new))
    off573 = alloc(len(pack573_new)); layout["pack573"] = (off573, len(pack573_new))

    # 1b) videos FrameInfo de MAX2 para los nombres de video nuevos
    video_copy_jobs = []   # (vid, donor_entry, dst_off, size)
    video_desc = {}        # vid -> (did, off_blocks, size_blocks)
    for vid, name, ent in video_plan:
        if ent.size % SECTOR != 0:
            raise RuntimeError(f"video {name!r} no alineado a sector: {ent.size}")
        off = alloc(ent.size)
        video_copy_jobs.append((vid, ent, off, ent.size))
        k = vid - 307
        video_desc[vid] = (3001 + k + k // 7, off // SECTOR, ent.size // SECTOR)

    # 2) BG TCB reales: MAX2 (entradas TCB del donante) y MAX (stream bg de id407)
    bg_copy_jobs = []      # (new_idx, donor_key, src_fd_off, dst_off, size, did)
    bg_desc = {}           # new_idx -> (id, off_blocks, size_blocks)
    for i, s in enumerate(songs):
        key = s["donor"]; di = s["donor_index"]
        if key == "SLPM_652.77":
            gd = donors[key]
            e = gd.file_entries()[M2_BG_TCB_FIRST_INDEX + di]
            src_off = e.offset; sz = e.size; did_src = e.id
        else:
            gd = donors[key]
            src_off, sz = mx_bg_sources[di]
            did_src = 0
        raw_head = gd.read_filedata(src_off, 16)
        if raw_head[1:4] != b"TCB" and raw_head[:3] != b"TCB":
            raise RuntimeError(f"BG {key} idx {di}: cabecera inesperada {raw_head[:8].hex()}")
        sz_padded = align_up(sz, SECTOR)
        off = alloc(sz_padded)
        bg_copy_jobs.append((111 + i, key, src_off, off, sz, did_src))
        k = len(bg_desc)
        # los IDs de descriptor evitan multiplos de 8 (low3==0 es especial)
        # El tamano se expresa en sectores: los TCB de MAX no son multiplos
        # de 2048 y hay que redondear hacia arriba (antes se truncaba y se
        # perdian hasta 2047 B del stream LZ -> fondos corruptos/cuelgues).
        bg_desc[111 + i] = (2001 + k + k // 7, off // SECTOR, sz_padded // SECTOR)

    svag_copy_jobs = []
    audio_desc = {}
    for i, s in enumerate(songs):
        gd = donors[s["donor"]]
        e = gd.entry_by_id(s["svag_id"])
        if e.size % SECTOR != 0:
            raise RuntimeError("SVAG no alineado")
        off = alloc(e.size)
        svag_copy_jobs.append((111 + i, s["donor"], e.offset, off, e.size, e.id))
        # did con low3 != 0 (FUN_0021c8d0 trata low3==0 como caso especial)
        audio_desc[111 + i] = (1001 + i + i // 7, off // SECTOR, e.size // SECTOR)

    new_fd_size = cur
    new_fd_sectors = new_fd_size // SECTOR
    assert new_fd_size % SECTOR == 0
    new_sd_lba = fd_lba + new_fd_sectors
    print(f"new FILEDATA size={new_fd_size:#x} sectors={new_fd_sectors} "
          f"end_lba/new_sd_lba={new_sd_lba}")

    # descriptores sinteticos
    synth = bytearray()
    synth_vas = {}
    def add_desc(key, did, offblk, szblk):
        va = SYNTH_VA + len(synth)
        synth.extend(struct.pack("<H", did) + offblk.to_bytes(3, "little") +
                     szblk.to_bytes(3, "little"))
        synth_vas[key] = va
        return va

    audio_vas = {}
    for i in range(NEW_COUNT):
        idx = 111 + i
        did, ob, sb = audio_desc[idx]
        audio_vas[idx] = add_desc(("audio", idx), did, ob, sb)
    bg_vas = {}
    for idx in sorted(bg_desc):
        did, ob, sb = bg_desc[idx]
        bg_vas[idx] = add_desc(("bg", idx), did, ob, sb)
    assert len(synth) <= SYNTH_MAX_DESCS * 8

    audio_tbl = [0] * AUDIO_CAP
    for i in range(BASE_SONGS):
        audio_tbl[i] = base_audio[i]
    for i in range(NEW_COUNT):
        audio_tbl[111 + i] = audio_vas[111 + i]
    audio_tbl[189] = base_audio[0]

    bg_tbl = [0] * BG_CAP
    for i in range(BASE_SONGS):
        bg_tbl[i] = base_bg[i]
    for i in range(NEW_COUNT):
        idx = 111 + i
        bg_tbl[idx] = bg_vas[idx]
    bg_tbl[189] = TEMPLATE_BG_DESC_VA

    # ------------------------------------------------------------- previews
    sd_new_slots = []
    # datos de SD de donantes
    m2_sd_entries = parse_sd_entries(MAX2_ISO,
                                     donors["SLPM_652.77"].iso.files["DATA/SOUND/SD.BIN"].lba,
                                     donors["SLPM_652.77"].iso.files["DATA/SOUND/SD.BIN"].size)
    mx_sd_entries = parse_sd_entries(MAX_ISO,
                                     donors["SLPM_621.54"].iso.files["DATA/SOUND/SD.BIN"].lba,
                                     donors["SLPM_621.54"].iso.files["DATA/SOUND/SD.BIN"].size)
    print(f"SD donor entries: MAX2={len(m2_sd_entries)} MAX={len(mx_sd_entries)}")
    # sanity: previews MAX2 31..108 con total 0xB8940; MAX previews entries
    for e in m2_sd_entries[31:109]:
        if e["slot"] != SD_PREVIEW_SLOT:
            raise RuntimeError(f"preview MAX2 inesperado: {e}")

    for i, s in enumerate(songs):
        key = s["donor"]; di = s["donor_index"]; dm = donor_meta[key]
        if key == "SLPM_652.77":
            val = dm["preview_vals"][di]
            pv = val - M2_PREVIEW_BASE
            sd_entry = M2_SD_PREVIEW_FIRST_ENTRY + pv
            ent = m2_sd_entries[sd_entry]
            m = dm["mapping"].get(pv)
            if m is None or m["svag"] != s["svag_id"]:
                raise RuntimeError(f"mapping MAX2 {s['base_name']} pv={pv} m={m} svag={s['svag_id']}")
            iso_path = MAX2_ISO
            sd_lba = donors[key].iso.files["DATA/SOUND/SD.BIN"].lba
            raw = read_file_range(iso_path, sd_lba * SECTOR + ent["pos"], ent["slot"])
            assert len(raw) == ent["slot"]
            slot = bytearray(SD_PREVIEW_SLOT)
            slot[:SD_PREVIEW_SLOT] = raw[:SD_PREVIEW_SLOT]
            struct.pack_into("<I", slot, 4, SD_PREVIEW_TOTAL)
            struct.pack_into("<I", slot, 0x404, SD_PREVIEW_TOTAL)
            sd_new_slots.append(bytes(slot))
        else:
            # MAX JP: cada registro tiene su preview en una entrada SD concreta
            # (el orden de previews del SD no coincide con el orden de registros:
            # p.ej. el registro 26/MIRACLE usa la entrada 72 y el 27 la 26).
            pv = di
            sd_entry = dm["preview_entries"][di]
            ent = mx_sd_entries[sd_entry]
            m = dm["mapping"].get(pv)
            if m is None or m["svag"] != s["svag_id"]:
                raise RuntimeError(f"mapping MAX {s['base_name']} idx={pv} sd_entry={sd_entry} "
                                   f"m={m} svag={s['svag_id']}")
            # el SVAG de la tabla audio debe ser el mismo que el del preview elegido
            if ent["total"] < 0x10000:
                raise RuntimeError(f"entrada SD MAX {sd_entry} no parece preview para {s['base_name']}")
            iso_path = MAX_ISO
            sd_lba_mx = donors[key].iso.files["DATA/SOUND/SD.BIN"].lba
            need = 0x810 + SD_PREVIEW_TOTAL
            raw = read_file_range(iso_path, sd_lba_mx * SECTOR + ent["pos"], need)
            assert len(raw) == need
            slot = bytearray(SD_PREVIEW_SLOT)
            slot[:0x810] = raw[:0x810]
            struct.pack_into("<I", slot, 4, SD_PREVIEW_TOTAL)
            struct.pack_into("<I", slot, 0x404, SD_PREVIEW_TOTAL)
            slot[0x810:0x810 + SD_PREVIEW_TOTAL] = raw[0x810:0x810 + SD_PREVIEW_TOTAL]
            sd_new_slots.append(bytes(slot))
    print(f"previews nuevas: {len(sd_new_slots)} x {SD_PREVIEW_SLOT:#x}")
    sd_call_new = build_sd_call_irx(irx_orig, sd_old_size, len(sd_new_slots))
    print(f"SD_CALL.IRX ampliado: {len(irx_orig)} -> {len(sd_call_new)} bytes "
          f"(tabla SD.BIN 159 -> 256 entradas)")

    # ------------------------------------------------------------------ ELF
    # El ELF conserva PH0 (codigo/datos originales + BSS que el loader y el
    # crt0 ponen a cero) y anade PH1 al final del fichero con el bloque de
    # tablas en 0x6D0000, FUERA del rango BSS que borra el crt0.
    elf = bytearray(PH0_FILE_OFF + PH0_NEW_FILESZ)
    elf[0:0x34] = base_elf_orig[0:0x34]
    elf[0x34:0x74] = base_elf_orig[0x34:0x74]
    elf[PH0_FILE_OFF:PH0_FILE_OFF + PH0_OLD_FILESZ] = base_elf_orig[ORIG_PH0_FILE_OFF:ORIG_PH0_FILE_OFF + PH0_OLD_FILESZ]
    elf.extend(b"\0" * (ELF_NEW_SIZE - len(elf)))
    e_phoff = struct.unpack_from("<I", elf, 0x1C)[0]
    e_phnum = struct.unpack_from("<H", elf, 0x2C)[0]
    assert e_phoff == 0x34 and e_phnum == 2
    ph0 = e_phoff
    ph1 = e_phoff + 0x20
    # comprobar las entradas originales
    p = struct.unpack_from("<IIIIIIII", elf, ph0)
    assert p[0] == 1 and p[1] == ORIG_PH0_FILE_OFF and p[2] == PH0_VA and p[4] == PH0_OLD_FILESZ and p[5] == PH0_MEMSZ
    p = struct.unpack_from("<IIIIIIII", elf, ph1)
    assert p[0] == 1 and p[1] == 0x1B4A80 and p[5] == 0
    assert len(elf) == ELF_NEW_SIZE
    # PH0 se deja como estaba (filesz=0x1B4A00, memsz=0x5CEF80) pero desplazado
    struct.pack_into("<IIIIIIII", elf, ph0, 1, PH0_FILE_OFF, PH0_VA, PH0_VA,
                     PH0_NEW_FILESZ, PH0_MEMSZ, 7, 0x80)
    # PH1 carga el bloque de tablas en 0x6D0000 desde el final del ELF
    struct.pack_into("<IIIIIIII", elf, ph1, 1, BLOB_FILE_OFF, LOAD_VA, LOAD_VA,
                     BLOB_SIZE, BLOB_SIZE, 6, 0x10)
    print(f"PH0 filesz={PH0_NEW_FILESZ:#x} memsz={PH0_MEMSZ:#x} elfsize={len(elf):#x}; "
          f"PH1 tablas off={BLOB_FILE_OFF:#x} va={LOAD_VA:#x} size={BLOB_SIZE:#x}")

    # 2) escribir tablas/nuevos datos en el blob file-backed
    def put_va(va, data):
        off = BLOB_FILE_OFF + (va - LOAD_VA)
        assert 0 <= va - LOAD_VA and va - LOAD_VA + len(data) <= BLOB_SIZE
        elf[off:off + len(data)] = data

    put_va(META_VA, bytes(meta))
    put_va(PREVIEW_VA, b"".join(struct.pack("<I", x) for x in preview_tbl))
    put_va(AUDIO_VA, b"".join(struct.pack("<I", x) for x in audio_tbl))
    put_va(BG_VA, b"".join(struct.pack("<I", x) for x in bg_tbl))
    put_va(SYNTH_VA, bytes(synth))

    # --- datos extra de videos/nombres en PH1 (VIDEO_EXTRA_VA..)
    extra_buf = bytearray()

    def extra_alloc(data: bytes, align: int = 4) -> int:
        while len(extra_buf) % align:
            extra_buf.append(0)
        va = VIDEO_EXTRA_VA + len(extra_buf)
        extra_buf.extend(data)
        return va

    name_vas = {}
    for name in new_ps_names + new_main_names:
        name_vas[name] = extra_alloc(name.encode("ascii") + b"\0", 1)
    video_desc_va = {}
    for vid in range(307, total_videos):
        did, ob, sb = video_desc[vid]
        data = struct.pack("<H", did) + ob.to_bytes(3, "little") + sb.to_bytes(3, "little")
        # FUN_0021c8d0 exige descriptores alineados a 8: si (ptr & 7) != 0
        # interpreta el puntero como un ID y busca en otra tabla (no encuentra
        # nada -> el video nuevo se ignora).
        video_desc_va[vid] = extra_alloc(data, 8)
    new_frame_ptrs = list(ext_frame_ptrs) + [video_desc_va[vid] for vid in range(307, total_videos)]
    assert len(new_frame_ptrs) == total_videos
    new_frame_table_va = extra_alloc(b"".join(struct.pack("<I", x) for x in new_frame_ptrs), 4)
    new_ps_ptrs = list(ext_ps_ptrs) + [name_vas[n] for n in new_ps_names]
    new_ps_total = len(new_ps_ptrs)
    assert new_ps_total == EXT_NAME_PS_COUNT + len(new_ps_names)
    new_ps_table_va = extra_alloc(b"".join(struct.pack("<I", x) for x in new_ps_ptrs), 4)
    new_main_ptrs = (list(ext_main_ptrs) + list(ext_cc_ptrs) + list(ext_ps_ptrs) +
                     [name_vas[n] for n in new_ps_names] +
                     [name_vas[n] for n in new_main_names])
    assert len(new_main_ptrs) == total_videos
    new_main_table_va = extra_alloc(b"".join(struct.pack("<I", x) for x in new_main_ptrs), 4)
    put_va(VIDEO_EXTRA_VA, bytes(extra_buf))
    assert VIDEO_EXTRA_VA + len(extra_buf) <= LOAD_VA + BLOB_SIZE
    # 5b4) Cache de videos de fondo: EXTREME tiene 6 slots de 1 MiB en
    # base+0x600000; los scripts MAX/MAX2 usan hasta 14 clips distintos.
    # Se amplia a 10 slots: los descriptores 6..9 ocupan manager+0x4c..+0x7b
    # y todos los campos del manager desde el viejo +0x4c (a1/a2, struct,
    # +0x74..+0x9c) se desplazan +0x30 (a +0x7c..+0xcc); el manager reserva
    # 0x6000d0 bytes en vez de 0x6000a0. Buffers extra:
    # slot6=0x1660000, slot7=0x1760000, slot8=0x1cf0000, slot9=0x1de0000
    # (tamano maximo de video <= 0xef800 < 0xf0000). Stubs en PH1 (0x6DF000..).
    # OJO: STUB_INIT corre en el epilogo de 0x1ad100 y debe conservar v0
    # (=0x6000d0, tamano del bloque video que el llamador 0x12f7dc redondea
    # para avanzar el puntero global 0x65615c); se usa t0 en lugar de v0.
    # Tampoco se toca 0x1acbbc: alli sltiu v1,6 es el limite de la tabla
    # de saltos del FSM (estados 0..5), no un bucle de slots.
    VIDEO_SLOT_STUB_VA = 0x6DF000
    assert VIDEO_EXTRA_VA + len(extra_buf) <= VIDEO_SLOT_STUB_VA
    # Cada stub vive en su propia VA alineada a 0x100: los call sites
    # parcheados llaman a 0x6DF000 (LOAD), 0x6DF100 (BUF1), 0x6DF200 (BUF2)
    # y 0x6DF300 (INIT). No concatenar: dejaria los demas en direcciones
    # equivocadas. Palabras generadas/verificadas con work/analysis/gen_stubs.py
    slot_stub_load = [
        0x2A010006, 0x14200019, 0x00000000, 0x24010006, 0x1201000C, 0x00000000,
        0x24010007, 0x1201000C, 0x00000000, 0x24010008, 0x1201000C, 0x00000000,
        0x24010009, 0x1201000C, 0x00000000, 0x1000000B, 0x00000000, 0x3C050166,
        0x10000008, 0x00000000, 0x3C050176, 0x10000005, 0x00000000, 0x3C0501CF,
        0x10000002, 0x00000000, 0x3C0501DE, 0x08044A98, 0x00000000,
    ]
    slot_stub_buf1 = [
        0x28810006, 0x1420001B, 0x00000000, 0x24010006, 0x1081000C, 0x00000000,
        0x24010007, 0x1081000C, 0x00000000, 0x24010008, 0x1081000C, 0x00000000,
        0x24010009, 0x1081000C, 0x00000000, 0x1000000D, 0x00000000, 0x3C020166,
        0x03E00008, 0x00000000, 0x3C020176, 0x03E00008, 0x00000000, 0x3C0201CF,
        0x03E00008, 0x00000000, 0x3C0201DE, 0x03E00008, 0x00000000, 0x00041500,
        0x00621021, 0x03E00008, 0x00000000,
    ]
    # OJO: en BUF2 small hay que hacer sll v1,a0,0x14 (00041D00) y luego
    # addu v0,v0,v1, porque v0 trae la base del arena (00041500 pisaria v0).
    slot_stub_buf2 = [
        0x28810006, 0x1420001B, 0x00000000, 0x24010006, 0x1081000C, 0x00000000,
        0x24010007, 0x1081000C, 0x00000000, 0x24010008, 0x1081000C, 0x00000000,
        0x24010009, 0x1081000C, 0x00000000, 0x1000000D, 0x00000000, 0x3C020166,
        0x03E00008, 0x00000000, 0x3C020176, 0x03E00008, 0x00000000, 0x3C0201CF,
        0x03E00008, 0x00000000, 0x3C0201DE, 0x03E00008, 0x00000000, 0x00041D00,
        0x00431021, 0x03E00008, 0x00000000,
    ]
    # init descriptores slots 6..9 (contador/id/listo en manager+0x4c..+0x7b)
    slot_stub_init = [
        0x8F839E20, 0x3C010060, 0x00611821, 0x2408FFFF, 0xAC60004C, 0xAC680050,
        0xAC600054, 0xAC600058, 0xAC68005C, 0xAC600060, 0xAC600064, 0xAC680068,
        0xAC60006C, 0xAC600070, 0xAC680074, 0x03E00008, 0xAC600078,
    ]
    for i, st in enumerate((slot_stub_load, slot_stub_buf1, slot_stub_buf2, slot_stub_init)):
        assert len(st) * 4 <= 0x100
        put_va(VIDEO_SLOT_STUB_VA + i * 0x100, b"".join(struct.pack("<I", w) for w in st))
    # 5b4b) Espera de IDEC (0x114950 -> 0x114740): PCSX2 1e4f91a (y versiones
    # previas al commit 3ca4302b, 2026-12-13) deja el IDEC colgado en su check
    # "IPU0 isn't ready for data" cuando el slice tiene un MBA stray antes del
    # start code y el DMA ipu0 ya termino (qwc=0). El silicio real ve un
    # macroblock_type invalido, pone ECD y termina el comando. Workaround:
    # esperar BUSY con timeout (~4 ms); si sigue ocupado, escribir IPU_CMD=
    # 0x40000020 (FDEC skip 32, el mismo comando que usa el camino normal al
    # volver de 0x114958) para reemplazar el IDEC atascado y esperar su fin.
    # En hardware el IDEC legitimo termina en <1 ms y nunca entra al timeout.
    # El stub usa solo t0-t3 (caller-saved); conserva s-regs y sp.
    video_idec_wait_stub = [
        0x3C081000, 0x35082010,  # lui/ori t0, 0x10002010 (IPU_CTRL)
        0x3C091000, 0x35292000,  # lui/ori t1, 0x10002000 (IPU_CMD)
        0x3C0A0004,              # lui t2, 4 -> 0x00040000 iteraciones
        0x8D0B0000,              # loop: lw t3, 0(t0)
        0x0561000A, 0x00000000,  # bgez t3, done ; nop
        0x254AFFFF,              # addiu t2, t2, -1
        0x1540FFFB, 0x00000000,  # bne t2, zero, loop ; nop
        0x3C0B4000, 0x356B0020,  # lui/ori t3, 0x40000020 (FDEC skip 32)
        0xAD2B0000,              # sw t3, 0(t1) -> IPU_CMD
        0x8D0B0000,              # wait2: lw t3, 0(t0)
        0x0560FFFE, 0x00000000,  # bltz t3, wait2 ; nop
        0x03E00008, 0x00000000,  # done: jr ra ; nop
    ]
    assert len(video_idec_wait_stub) * 4 <= 0x100
    put_va(VIDEO_SLOT_STUB_VA + 0x400,
           b"".join(struct.pack("<I", w) for w in video_idec_wait_stub))
    print(f"tablas de video en PH1: extra={len(extra_buf)} B, frame_tbl={new_frame_table_va:#x}, "
          f"main_names={new_main_table_va:#x}, ps_names={new_ps_table_va:#x}, "
          f"total_videos={total_videos}, ps_total={new_ps_total}")

    # zona de ordenados/estado ya esta a cero por el zeroed; aseguramos
    assert all(b == 0 for b in elf[BLOB_FILE_OFF + (ORDERED_VA - LOAD_VA):
                                  BLOB_FILE_OFF + (INTTBL_VA - LOAD_VA) + 1024])

    # 4) actualizar entradas de tabla FILEDATA de packs 571/572/573
    file_table_off = base.profile.file_table + (PH0_FILE_OFF - ORIG_PH0_FILE_OFF)
    for fid, (label, blob_off, blob_len) in {
        571: ("pack571", off571, len(pack571_new)),
        572: ("pack572", off572, len(pack572_new)),
        573: ("pack573", off573, len(pack573_new)),
    }.items():
        e = entries[fid]
        fi = file_table_off + e.index * 8
        assert struct.unpack_from("<H", elf, fi)[0] == fid, (fid, e.index)
        assert blob_len % SECTOR == 0, (fid, blob_len)
        elf[fi + 2:fi + 5] = (blob_off // SECTOR).to_bytes(3, "little")
        elf[fi + 5:fi + 8] = (blob_len // SECTOR).to_bytes(3, "little")

    # 5) parches de referencias a tablas
    def patch_addr_pair(lui_va, addiu_va, new_va):
        hi = ((new_va + 0x8000) >> 16) & 0xFFFF
        lo = (new_va - (hi << 16)) & 0xFFFF
        o = va_to_off(lui_va); w = struct.unpack_from("<I", elf, o)[0]
        assert (w >> 26) == 0x0F, hex(lui_va)
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | hi)
        o = va_to_off(addiu_va); w = struct.unpack_from("<I", elf, o)[0]
        assert (w >> 26) in (0x09, 0x3F), hex(addiu_va)
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | lo)

    def patch_lui_imm(va, imm):
        o = va_to_off(va); w = struct.unpack_from("<I", elf, o)[0]
        assert (w >> 26) == 0x0F, hex(va)
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | (imm & 0xFFFF))

    def patch_imm16(va, imm, opcode=None):
        o = va_to_off(va); w = struct.unpack_from("<I", elf, o)[0]
        if opcode is not None:
            assert (w >> 26) == opcode, (hex(va), hex(w))
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | (imm & 0xFFFF))

    def patch_addr_load(lui_va, mem_va, new_va, opcode):
        hi = ((new_va + 0x8000) >> 16) & 0xFFFF
        lo = (new_va - (hi << 16)) & 0xFFFF
        patch_lui_imm(lui_va, hi)
        o = va_to_off(mem_va); w = struct.unpack_from("<I", elf, o)[0]
        assert (w >> 26) == opcode, (hex(mem_va), hex(w), hex(opcode))
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | lo)

    # meta: 25 pares lui/addiu (lui_va, addiu_va)
    meta_pairs = [
        (0x17DB68, 0x17DB6C), (0x17DB80, 0x17DB88), (0x17DBD0, 0x17DBD8),
        (0x17DC00, 0x17DC08), (0x17DD3C, 0x17DD44), (0x17F028, 0x17F030),
        (0x17F03C, 0x17F048), (0x17F134, 0x17F13C), (0x17F148, 0x17F154),
        (0x17F49C, 0x17F4A4), (0x17F5BC, 0x17F5C0), (0x17F7A4, 0x17F7B0),
        (0x17F844, 0x17F84C), (0x23C32C, 0x23C330), (0x2445D0, 0x2445D8),
        (0x24481C, 0x244824), (0x244CC8, 0x244CCC), (0x244DF4, 0x244DFC),
        (0x244F40, 0x244F48), (0x244FA8, 0x244FB0), (0x245038, 0x245040),
        (0x2450D0, 0x2450D8), (0x2451BC, 0x2451C4), (0x2452DC, 0x2452E0),
        (0x245380, 0x245384),
    ]
    for lui_va, addiu_va in meta_pairs:
        patch_addr_pair(lui_va, addiu_va, META_VA)
    # referencia directa a meta[0] con lui at,0x29 ; lb -0x34a0(at)
    meta_hi = ((META_VA + 0x8000) >> 16) & 0xFFFF
    meta_lo = (META_VA - (meta_hi << 16)) & 0xFFFF
    patch_lui_imm(0x17F7A0, meta_hi)
    patch_imm16(0x17F7A8, meta_lo)
    # preview (lui en 0x17F4AC, addiu en 0x17F4CC)
    patch_addr_pair(0x17F4AC, 0x17F4CC, PREVIEW_VA)
    # audio 3 pares
    for lui_va, addiu_va in [(0x1B6038, 0x1B6040), (0x1B6190, 0x1B619C), (0x1B61F0, 0x1B61FC)]:
        patch_addr_pair(lui_va, addiu_va, AUDIO_VA_OLD if False else AUDIO_VA)
    # bg 2 pares
    for lui_va, addiu_va in [(0x237EC0, 0x237ECC), (0x237F70, 0x237F7C)]:
        patch_addr_pair(lui_va, addiu_va, BG_VA)

    # lista ordenada: mover a ORDERED_VA y ampliar memset
    for lui_va, addiu_va in [(0x1D7940, 0x1D7948), (0x1D7964, 0x1D796C),
                             (0x1D798C, 0x1D7998), (0x1D79F4, 0x1D79FC)]:
        patch_addr_pair(lui_va, addiu_va, ORDERED_VA)
    patch_imm16(0x1D7974, 189 * 4, opcode=0x09)          # 0x1BC -> 0x2F4

    # 5b) reubicar tabla internal->record 0x5A29C0 -> INTTBL_VA
    #     (0x5A2BC0.. estaba ocupado por globals vivos; NO ampliar en sitio).
    for lui_va, addiu_va in [
        (0x17DB30, 0x17DB38), (0x17E634, 0x17E63C), (0x17E9D0, 0x17E9F0),
        (0x17EE50, 0x17EE58), (0x17F5EC, 0x17F5F4), (0x17F818, 0x17F820),
    ]:
        patch_addr_pair(lui_va, addiu_va, INTTBL_VA)
    # bucle de limpieza (0x17F574..): 256 entradas = 1024 B
    clear_end = INTTBL_VA + 1024 - 4
    clear_hi = ((clear_end + 0x8000) >> 16) & 0xFFFF
    clear_lo = (clear_end - (clear_hi << 16)) & 0xFFFF
    patch_lui_imm(0x17F574, clear_hi)
    patch_imm16(0x17F57C, clear_lo, opcode=0x09)

    # 5b2) tabla de generos ordenada (original 0x5A2760, 128 punteros =
    #      0x200 B justo antes de 0x5A2960). Con 189 canciones necesita
    #      189 punteros; se reubica a GENTBL_VA (0x400 B libres al final de
    #      PH1) y se actualizan todas sus referencias absolutas.
    for lui_va, addiu_va in [
        (0x159070, 0x159074),   # FUN_00158fa0: escritura de la tabla
        (0x16B5E8, 0x16B5F0),   # FUN_0016ac70: busqueda por genero (1)
        (0x16B604, 0x16B60C),   # FUN_0016ac70: busqueda por genero (2)
        (0x16B694, 0x16B698),   # FUN_0016ac70: busqueda por inicial
        (0x244F9C, 0x244FA4),   # FUN_00244f00: agrupacion por genero (1)
        (0x24502C, 0x245034),   # FUN_00244f00: agrupacion por genero (2)
    ]:
        patch_addr_pair(lui_va, addiu_va, GENTBL_VA)

    # 5b3) tablas de videos y nombres extendidas (videos MAX2 portados)
    #      FrameInfo table (original 307 -> total_videos)
    patch_addr_pair(0x1AC8C8, 0x1AC8D0, new_frame_table_va)
    #      main name lookup 0x1ad350 (base + limite)
    patch_addr_pair(0x1AD36C, 0x1AD370, new_main_table_va)
    patch_imm16(0x1AD3B4, total_videos)
    #      main name lookup 0x133480 (primer puntero con lw y base con addiu)
    patch_addr_load(0x133484, 0x13349C, new_main_table_va, 0x23)
    patch_addr_pair(0x1334AC, 0x1334B0, new_main_table_va)
    patch_imm16(0x1334BC, total_videos)
    #      lista ps: base de tabla en parser y en init de efectos
    patch_addr_pair(0x12F3FC, 0x12F404, new_ps_table_va)
    patch_addr_pair(0x12F66C, 0x12F678, new_ps_table_va)
    #      limite de indices ps en el parser (antes 0x39 = 57)
    patch_imm16(0x12F3F4, new_ps_total)

    # 5b4) cache de videos de fondo: 6 -> 10 slots (scripts MAX/MAX2).
    #      Solo los 7 bucles de slots (slti con contador y avance +0xc).
    #      0x1acbbc NO se toca: es el limite de la tabla de saltos del FSM.
    for va, op in [
        (0x1AC7FC, 0x0A), (0x1AC894, 0x0A), (0x1ACA8C, 0x0A),
        (0x1ACCF4, 0x0A), (0x1ACD84, 0x0A), (0x1ACE34, 0x0A), (0x1ACFD4, 0x0A),
    ]:
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert (w >> 26) == op and (w & 0xFFFF) == 6, (hex(va), hex(w))
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | 10)

    #      Los descriptores de slots 6..9 ocupan manager+0x4c..+0x7b.
    #      Para no pisar los campos reales del manager, se desplazan +0x30
    #      los campos antiguos +0x4c/+0x50 (a1/a2) y +0x74..+0x9c (FSM,
    #      contadores, structs): nuevos +0x7c/+0x80 y +0xa4..+0xcc.
    shift_imm = {0x4C, 0x50} | set(range(0x74, 0x9D))
    shifted = 0
    for va in range(0x1AC700, 0x1AD350, 4):
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        op = w >> 26
        rs = (w >> 21) & 31
        imm = w & 0xFFFF
        if op in (0x20, 0x21, 0x23, 0x24, 0x25, 0x28, 0x29, 0x2B) and rs == 1 and imm in shift_imm:
            struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | ((imm + 0x30) & 0xFFFF))
            shifted += 1
    assert shifted == 53, shifted
    #      Construcciones ori con offset del manager y tamano devuelto.
    for va, old, new in [
        (0x1AC744, 0xA0, 0xD0),  # init 0x1ac730: v0 = 0x6000d0
        (0x1AD12C, 0xA0, 0xD0),  # init 0x1ad100: v0 = 0x6000d0
        (0x1AC90C, 0x6C, 0x9C),  # puntero struct B a 0x24e0e0
        (0x1ACBAC, 0x84, 0xB4),  # dispatcher FSM lee estado +0xb4
        (0x1ACEF4, 0x8C, 0xBC),  # flag +0x8c -> +0xbc
        (0x1AD310, 0x54, 0x84),  # base struct A -> manager+0x84
    ]:
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert (w >> 26) == 0x0D and (w & 0xFFFF) == old, (hex(va), hex(w))
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | new)

    def set_jal(va, target):
        struct.pack_into("<I", elf, va_to_off(va),
                         0x0C000000 | ((target >> 2) & 0x03FFFFFF))

    def patch_j_word(va, target):
        struct.pack_into("<I", elf, va_to_off(va),
                         0x08000000 | ((target >> 2) & 0x03FFFFFF))

    # carga de FrameInfo al buffer del slot (slots 6..9 en buffers fijos)
    assert struct.unpack_from("<I", elf, va_to_off(0x1AC8E0))[0] == 0x0C044A98
    set_jal(0x1AC8E0, 0x6DF000)
    assert struct.unpack_from("<I", elf, va_to_off(0x1ACF24))[0] == 0x00041500
    set_jal(0x1ACF24, 0x6DF100)
    assert struct.unpack_from("<I", elf, va_to_off(0x1ACF2C))[0] == 0x00622021
    struct.pack_into("<I", elf, va_to_off(0x1ACF2C), 0x00402021)  # move a0,v0
    assert struct.unpack_from("<I", elf, va_to_off(0x1AD01C))[0] == 0x00041D00
    set_jal(0x1AD01C, 0x6DF200)
    assert struct.unpack_from("<I", elf, va_to_off(0x1AD030))[0] == 0x00432021
    struct.pack_into("<I", elf, va_to_off(0x1AD030), 0x00402021)  # move a0,v0
    assert struct.unpack_from("<I", elf, va_to_off(0x1AD344))[0] == 0x03E00008
    patch_j_word(0x1AD344, 0x6DF300)  # init slots 6..9 tras 0x1ad100
    # espera de IDEC en 0x114740: jal 0x103aa0 -> stub con timeout/recuperacion
    assert struct.unpack_from("<I", elf, va_to_off(0x114950))[0] == 0x0C040EA8
    set_jal(0x114950, VIDEO_SLOT_STUB_VA + 0x400)
    print(f"cache de videos: 10 slots (campos manager +0x30: {shifted} accesos; "
          f"buffers extra 0x1660000/0x1760000/0x1cf0000/0x1de0000)")

    # 5b5) Timeline de videos (prefetch) en 0x12f030:
    #      el builder de EXTREME interpreta los comandos 0x55 de los scripts
    #      MAX portados como bucles y expande el timeline (Cow Girl 55 en vez
    #      de 23; Dive 91 en vez de 43), desincronizando los contadores de
    #      slots respecto al VM del script, que los reproduce linealmente.
    #      Se anula ese caso especial cambiando addiu v0,zero,5 (0x12f218)
    #      por 16 (nunca coincide con un nibble 0..15). Los eventos se listan
    #      linealmente, como los ejecuta el VM; 0x95 (fin) se sigue tratando
    #      como terminador. Asi los slots se liberan por contador 0 y el
    #      prefetch puede recargar clips en canciones con >10 videos unicos.
    o = va_to_off(0x12F218)
    w = struct.unpack_from("<I", elf, o)[0]
    assert w == 0x24020005, hex(w)
    struct.pack_into("<I", elf, o, 0x24020010)
    print("timeline de videos: sin expansion de bucles 0x55 (lineal, como el VM)")

    # FUN_00158fa0 (constructor de la tabla de generos):
    #  - recorria solo los primeros 128 registros (0x80); con 189 canciones
    #    los registros 128..188 no entraban en la tabla y FUN_0016ac70
    #    (modo de ordenacion 2, "ABC" por genero) hacia *a3=0 en 0x16B630
    #    (TLB Miss al leer 0x8) al procesar esas canciones. Eso bloqueaba
    #    el selector para todas, incluso las originales.
    #  - la pila local del constructor (array en sp+0x70, 128 ints) se
    #    amplia de 0x270 a 0x3C0 bytes para alojar 189 punteros.
    patch_imm16(0x159054, 0xBD)                          # slti < 0x80 -> < 189
    patch_imm16(0x158FA0, (-0x3C0) & 0xFFFF, opcode=0x09)
    patch_imm16(0x159138, 0x3C0, opcode=0x09)

    # FUN_0016ac70: claves de ordenacion que usaban 0x80 como tope de
    # internal id / indice de generos; con ids hasta 190 y 189 generos se
    # amplian a 0xC0 para conservar el orden relativo y evitar negativos.
    for va in (0x16B570, 0x16B6CC, 0x16B6E0):
        patch_imm16(va, 0xC0)

    # 5c) reubicar el array de registros por cancion 0x2C58F0 (120 x 0x8C)
    #      a REC_NEW_BASE. Solo se parchean los sitios que realmente indexan
    #      ese array; otras referencias al ancla 0x2C58A0 son para globals
    #      distintos de la misma zona (0x2CB450, 0x2C9A90, 0x2CB1D0, etc.) y
    #      deben seguir apuntando a 0x2C58A0.
    #      Los sitios usan ancla 0x2C58A0 (base-0x50) o constantes directas
    #      0x2C5944 (base+0x54) / 0x2C596E (base+0x7E). Como la base nueva
    #      conserva los 16 bits bajos, basta cambiar el LUI 0x2C -> 0x3E.
    rec_lui_sites = [
        0x1257F4, 0x1258C4,              # FUN_001257b0/125880 (get score/grade)
        0x1801A4,                        # FUN_00180110 (check all songs)
        0x180514, 0x1805E8,              # FUN_001804a0 (constantes directas)
        0x199344, 0x1996F0,              # FUN_00199290 (dos bucles)
        0x19AE10,                        # FUN_0019ad10 (indice de cancion)
        0x19B13C,                        # FUN_0019b0e0 (init array)
        0x1BC664,                        # FUN_001bc650 (base directa 0x2C58F0)
    ]
    rec_new_hi = (REC_NEW_BASE >> 16) & 0xFFFF
    for va in rec_lui_sites:
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        if (w >> 26) != 0x0F:
            raise RuntimeError(f"LUI esperado en {va:#x}: {w:#010x}")
        patch_lui_imm(va, rec_new_hi)

    # 6) reubicacion de los destinos de carga de packs 573/574
    # pack573 -> PACK573_VA (0x1E10000) ; pack574 -> PACK574_VA (0x1E20000)
    p573_hi = (PACK573_VA >> 16) & 0xFFFF
    p573_lo = PACK573_VA & 0xFFFF
    patch_lui_imm(0x115A74, p573_hi)              # dest loader
    patch_imm16(0x115A80, p573_lo, opcode=0x0D)  # ori a1,v0,0x3000
    patch_lui_imm(0x17DF50, p573_hi)              # base datos scripts
    patch_imm16(0x17DF58, p573_lo, opcode=0x0D)  # ori v0,v0,0x3000
    # La tabla de offsets de 573 se lee con: lui at,HI; addu at,v1,at; lw v1,IMM(at)
    # (v1 = internal*4).  Para base 0x1E10000: at=0x1E10000, IMM=-4 (0xFFFC).
    patch_lui_imm(0x17DF5C, p573_hi)
    patch_imm16(0x17DF6C, 0xFFFC, opcode=0x23)   # lw v1,-4(at)
    p574_hi = (PACK574_VA >> 16) & 0xFFFF
    p574_lo = PACK574_VA & 0xFFFF
    patch_lui_imm(0x115AD4, p574_hi)              # dest loader
    patch_imm16(0x115AE0, p574_lo, opcode=0x0D)  # ori a1,v0,0x7c00
    patch_lui_imm(0x1AD0B0, p574_hi)              # base video
    patch_imm16(0x1AD0B8, p574_lo, opcode=0x0D)  # ori a0,v1,0x7c00

    # 7) limites/parches de bucles
    imm_patches = {
        # init / records totales = 190
        0x17F47C: 0xBE, 0x17F55C: 0xBE,
        0x17F578: 0xFF,
        0x17F5D0: 0x100,
        0x17DBA4: 0xBE, 0x17DBC0: 0xBE, 0x17DC2C: 0xBE,
        0x17F804: 0x100,
        # internal id < 0x100 en helpers 17E5F0 / 17E9C0 / 17EE30
        0x17E64C: 0x100, 0x17E774: 0x100,
        0x17EA54: 0x100, 0x17ED54: 0x100,
        0x17EE64: 0x100, 0x17F304: 0x100,
        # loops pack571 (190 chunks)
        0x17FC30: 0xBE, 0x17FCF0: 0xBE, 0x188988: 0xBE,
        # RANDOM / records
        0x14AB30: 0xBD, 0x14AB3C: 0xBC,
        0x164E14: 0xBE, 0x164E1C: 0xBD,
        0x164E60: 0xBE, 0x164E68: 0xBD,
        0x16511C: 0xBD, 0x16524C: 0xBD, 0x165304: 0xBD,
        0x16B3F0: 0xBD,
        0x1802E0: 0xBD, 0x180474: 0xBE, 0x180730: 0xBD,
        # listas de canciones reales = 189
        0x1D79CC: 0xBE, 0x1D7CFC: 0xBD,
        0x1E8F44: 0xBD, 0x1EEB44: 0xBD,
        0x1F1834: 0xBD, 0x1F1A6C: 0xBD, 0x1F1C7C: 0xBD,
        0x207F24: 0xBD, 0x219CBC: 0xBD,
        0x233F54: 0xBE,
        0x244568: 0xBD,
        0x244F74: 0xBD, 0x244FF4: 0xBD, 0x245004: 0xBD,
        0x245084: 0xBD, 0x245094: 0xBD,
        0x24532C: 0xBD, 0x24540C: 0xBD,
        # limites de indice de registro (0..119 original -> 0..189) en
        # funciones que usan el array de registros 0x2C58F0 o sus checks:
        0x1257D0: 0xBE, 0x1258A0: 0xBE,    # slti v1,v0,0x77 -> <190
        0x180274: 0xBE, 0x1806BC: 0xBE,    # bucles <120 -> <190
        0x198CFC: 0xBE,                    # bucle <120 -> <190
        0x1993A4: 0xBE, 0x1997AC: 0xBE,    # dos bucles <120 -> <190
        0x19AE04: 0xBE,                    # check indice <120 -> <190
        0x19B1FC: 0xBE,                    # bucle init <120 -> <190
        0x1BC044: 0xBD, 0x1BC7F4: 0xBD,    # ranking 111 -> 189 canciones
    }
    for va, imm in imm_patches.items():
        patch_imm16(va, imm)

    # 8) ampliar stack de 0x17E5F0 (tres arrays u16 de 128 -> 256 entradas)
    patch_imm16(0x17E5F0, (-0x6B0) & 0xFFFF)
    patch_imm16(0x17E62C, 0x2B0)
    patch_imm16(0x17E640, 0x4B0)
    patch_imm16(0x17E820, 0x4B0)   # lh v1,0x2b0(v1) -> 0x4b0(v1) en salida
    patch_imm16(0x17E83C, 0x2B0)   # lh v1,0x1b0(v1) -> 0x2b0(v1) en salida
    patch_imm16(0x17E848, 0x4B0)   # lh v1,0x2b0(v1) -> 0x4b0(v1) en salida
    patch_imm16(0x17E8A4, 0x6B0)
    # 9) ampliar stack de 0x17E8B0 (buffer u16 en sp+0x90, 128 -> 256)
    patch_imm16(0x17E8B0, (-0x290) & 0xFFFF)
    # epilogo: buscar addiu sp,sp,0x190? (verificamos en runtime)
    # localizar por patron en la funcion
    ep_found = []
    for va in range(0x17E8B0, 0x17EE30, 4):
        o = va_to_off(va); w = struct.unpack_from("<I", elf, o)[0]
        if (w >> 26) == 0x09 and ((w >> 21) & 0x1F) == 0x1D and ((w >> 16) & 0x1F) == 0x1D and (w & 0xFFFF) == 0x190:
            # solo el epilogo (no prologo; prologo ya parcheado a 0x290)
            struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | 0x290)
            ep_found.append(va)
    if len(ep_found) != 1:
        raise RuntimeError(f"epilogo 0x17E8B0 no localizado: {ep_found}")

    # 10) reubicar array de estado por internal 0x6531B4 -> STATUS_VA
    #     (256 bytes) y parchear todas sus referencias.
    # Mapeo: old effective = reg + 0x000B0000 + imm_old; nuevo = old + delta
    # delta = STATUS_VA - 0x6531B4 = 0x2D524C (+2D<<16 + 0x524C)
    old_status_base = 0x6531B4
    delta = STATUS_VA - old_status_base
    status_hi = 0x0B + (delta >> 16)
    status_lo_add = delta & 0xFFFF
    print(f"status relocation: delta={delta:#x} hi={status_hi:#x} lo_add={status_lo_add:#x}")

    def patch_at_b_refs(func_start, func_end, base_reg):
        # recorre instrucciones lineales de la funcion y parchea secuencias
        # lui at,0xb ; ... addu at,reg,at ; ... lb/sb ... imm(at)
        ins = []
        for insn in md.disasm(bytes(elf[va_to_off(func_start):va_to_off(func_end)]), func_start):
            if insn.id != 0:
                ins.append(insn)
        for k, insn in enumerate(ins):
            if insn.mnemonic == "lui" and insn.op_str.replace(" ", "") == "$at,0xb":
                # buscar siguiente addu $at, reg, $at y luego lb/sb ... imm($at)
                addu_ok = False; store = None
                for j in range(k + 1, min(k + 8, len(ins))):
                    s = ins[j]
                    if s.mnemonic == "addu" and s.op_str.replace(" ", "") == f"$at,{base_reg},$at":
                        addu_ok = True
                        continue
                    if addu_ok and s.mnemonic in ("lb", "sb", "lbu") and "($at)" in s.op_str:
                        store = s
                        break
                if store is None:
                    continue
                o = va_to_off(insn.address); w = struct.unpack_from("<I", elf, o)[0]
                struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | (status_hi & 0xFFFF))
                # parsear offset original de store
                op = store.op_str
                mem = op.split(",")[-1].strip()
                assert mem.endswith("($at)"), mem
                imm_old = int(mem[:-5], 0)
                imm_new = imm_old + status_lo_add
                assert -0x8000 <= imm_new <= 0x7FFF, (hex(store.address), imm_old, imm_new)
                o2 = va_to_off(store.address); w2 = struct.unpack_from("<I", elf, o2)[0]
                struct.pack_into("<I", elf, o2, (w2 & 0xFFFF0000) | (imm_new & 0xFFFF))
        return ins

    # necesita capstone
    from capstone import Cs, CS_ARCH_MIPS, CS_MODE_MIPS64, CS_MODE_LITTLE_ENDIAN
    md = Cs(CS_ARCH_MIPS, CS_MODE_MIPS64 | CS_MODE_LITTLE_ENDIAN)
    md.skipdata = True
    # 0x17EE30..0x17F314 base s0 ; 0x16B3E0..0x16B960 base s5 ; 0x16BB70..0x16BD20 base s7
    patch_at_b_refs(0x17EE30, 0x17F314, "$s0")
    patch_at_b_refs(0x16B3D0, 0x16B960, "$s5")
    patch_at_b_refs(0x16BB70, 0x16BD20, "$s7")
    patch_at_b_refs(0x1840F0, 0x184164, "$v0")
    patch_at_b_refs(0x1870A0, 0x187118, "$v1")
    # referencias directas 0x189594/0x1895a4 y 0x189a68/0x189a70
    patch_addr_pair(0x189594, 0x1895A4, STATUS_VA)
    patch_addr_pair(0x189A68, 0x189A70, STATUS_VA)

    # 12) reubicar el workspace de seleccion/ordenacion (puntero global
    #     0x2B467C -> 0x6CAF10) y ampliar sus listas de canciones.
    #     El objeto original ocupa ~0xB10 bytes y limita a 111 entradas.
    #     Se copia (a cero, es BSS) a 0x3DC000, con las listas A/B de 256
    #     bytes en +0x1000/+0x1200. El global 0x2B467C conserva su valor
    #     inicial 0x6CAF10; solo cambia el puntero.
    SORT_WS_NEW = 0x3DC000
    o = va_to_off(0x2B467C)
    assert struct.unpack_from("<I", elf, o)[0] == 0x006CAF10
    struct.pack_into("<I", elf, o, SORT_WS_NEW)
    # referencias a las listas: A (+0xB9..+0xC7) -> +0x1000, B (+0x144..+0x146) -> +0x1200
    ws_refs = [
        (0x002445A8, 0x1000),
        (0x00244634, 0x1000), (0x0024463C, 0x1001), (0x00244644, 0x1002),
        (0x00244648, 0x1003), (0x0024464C, 0x1004), (0x00244650, 0x1005),
        (0x00244654, 0x1006), (0x0024465C, 0x1007), (0x00244668, 0x1000),
        (0x00244670, 0x1000), (0x00244680, 0x1000), (0x00244688, 0x1000),
        (0x00244698, 0x1000), (0x002446A0, 0x1000), (0x002446B4, 0x1000),
        (0x00244708, 0x1000), (0x00244774, 0x1000), (0x0024477C, 0x1001),
        (0x00244784, 0x1000), (0x002447A4, 0x0FFF),
        (0x0023BC54, 0x1200), (0x0023BC8C, 0x1200), (0x0023BCBC, 0x1200),
        (0x0023BD0C, 0x1200), (0x0023BD74, 0x1200), (0x0023BEE8, 0x1200),
        (0x0023BF18, 0x1200), (0x0023BF68, 0x1200), (0x0023BFA8, 0x1200),
        (0x0023C018, 0x1200), (0x0023C060, 0x1200), (0x0023C098, 0x1200),
        (0x0023C0CC, 0x1200), (0x0023C118, 0x1200), (0x0023C17C, 0x1200),
        (0x0023C1DC, 0x1200), (0x0023C234, 0x1200), (0x0023C288, 0x1200),
        (0x00243E1C, 0x1200),
        (0x00244C78, 0x1200), (0x00244CC4, 0x1200), (0x00244D1C, 0x1200),
        (0x00244D70, 0x1200), (0x00244DAC, 0x1200), (0x00244DEC, 0x1200),
        (0x00244E2C, 0x1200), (0x00244E80, 0x1200), (0x00244EBC, 0x1200),
        (0x002446DC, 0x1200), (0x00244700, 0x1200),
        (0x00244F68, 0x1200), (0x00244FE4, 0x1200), (0x00245074, 0x1200),
        (0x002450C4, 0x1200), (0x00245118, 0x1200), (0x00245134, 0x1201),
        (0x0024513C, 0x1200), (0x00245160, 0x11FF), (0x002451AC, 0x1200),
        (0x00245244, 0x1200), (0x0024525C, 0x1201), (0x00245264, 0x1200),
        (0x00245288, 0x11FF), (0x0024531C, 0x1200),
    ]
    for va, newimm in ws_refs:
        patch_imm16(va, newimm)
    # bucle de limpieza de la lista A (0x67 -> 0xBD: limpia 199 bytes)
    patch_imm16(0x244640, 0xBD)

    # 13) reubicar el estado grande de seleccion de canciones (S=0x5A2BE0,
    #     W=S+0x14=0x5A2BF4) a 0x3D2000 y ampliar sus arrays por internal id.
    #     El objeto original termina en ~0x3D20 y solo hay ~0x42E0 bytes
    #     libres a continuacion; se usa un bloque propio de 0x8000 bytes.
    S_NEW = 0x3D2000
    # referencias absolutas al objeto S en el despachador de estado
    for va in [0x18203C, 0x18206C, 0x182098, 0x1820D4, 0x1820E4,
               0x182108, 0x182118, 0x18212C, 0x1821D4, 0x1821DC, 0x1821E0]:
        patch_lui_imm(va, 0x3D)
    s_mem = [
        (0x182044, 0x2010),  # S+0x10 (leia 0x5A2BF0)
        (0x1820A0, 0x2000), (0x1820CC, 0x2000), (0x1820D8, 0x2000),
        (0x1820EC, 0x2000), (0x18211C, 0x2000), (0x182128, 0x2000),
        (0x182130, 0x2000), (0x1821D8, 0x2000), (0x1821E8, 0x2000),
        (0x182200, 0x2000),
    ]
    for va, newimm in s_mem:
        patch_imm16(va, newimm)
    # a) mover la lista fuente W+0x116 (500 bytes original) a W+0x1B00
    #    (256 shorts = 512 bytes); la lista de salida W+0x16 queda en su
    #    sitio y puede crecer por la zona liberada 0x116..0x213.
    src_refs = [
        (0x0015B038, 0x1B00), (0x0015C24C, 0x1B00), (0x0015EAE0, 0x1B00),
        (0x0015F028, 0x1B00), (0x0015F15C, 0x1B00), (0x00163760, 0x1AFE),
        (0x00165828, 0x1AFE), (0x00165E0C, 0x1B00), (0x00167258, 0x1B00),
        (0x0016AAE0, 0x1B00), (0x0016AB10, 0x1B00), (0x0016AB3C, 0x1B00),
        (0x0016AB68, 0x1B00), (0x0016AB94, 0x1B00), (0x0016ABC8, 0x1B00),
        (0x0016ABE4, 0x1B00), (0x0016ABEC, 0x1B00), (0x0016AC18, 0x1B00),
        (0x0016AD20, 0x1B00), (0x0016AD24, 0x1B02), (0x0016AD2C, 0x1B04),
        (0x0016AD34, 0x1B06), (0x0016AD38, 0x1B08), (0x0016AD3C, 0x1B0A),
        (0x0016AD40, 0x1B0C), (0x0016AD44, 0x1B0E), (0x0016AF40, 0x1B00),
        (0x0016AF88, 0x1B00), (0x0016AFFC, 0x1B00), (0x0016B02C, 0x1B00),
        (0x0016B2C0, 0x1B00), (0x0016B300, 0x1B00), (0x0016B33C, 0x1B00),
        (0x0016B434, 0x1B00), (0x0016B9A0, 0x1B02), (0x0016B9A4, 0x1B00),
        (0x0016B9CC, 0x1B00), (0x0016B9D4, 0x1B02), (0x0016BA30, 0x1B02),
        (0x0016BA34, 0x1B00), (0x0016BA5C, 0x1B00), (0x0016BA64, 0x1B02),
        (0x0016BB14, 0x1B00), (0x0016BB50, 0x1B00), (0x0016BCB0, 0x1AFE),
        (0x0016BCBC, 0x1B00), (0x0016BCE4, 0x1B00), (0x0016BDD0, 0x1B00),
        (0x0016BE88, 0x1B00),
    ]
    for va, newimm in src_refs:
        patch_imm16(va, newimm)
    # b) array de 1 byte por internal id (W+0x918) -> W+0x1900
    patch_imm16(0x15ED3C, 0x1900)
    # c) array de 8 bytes por internal/diff (W+0x1398) -> W+0x4000.
    #    El array de 20 bytes por internal (W+0x998) se queda en su sitio:
    #    se amplia hasta 0x1898 sin chocar con el de 0x1398 ya movido.
    patch_imm16(0x15EE40, 0x4004)
    patch_imm16(0x15EE48, 0x4000)
    patch_imm16(0x16A3B0, 0x4000)

    # 14) limites de internal ids (0..127 original -> 0..190), RANDOM
    #     (internal 112/0x70 -> 190/0xBE) y sentinelas de seleccion.
    ui_const_patches = {
        # 0x80 como centinela/limite en el inicializador de seleccion
        0x1592E0: (0x80, 0xC0), 0x159314: (0x80, 0xC0), 0x159324: (0x80, 0xC0),
        # comprobaciones de internal id valido
        0x15AFF4: (0x80, 0xC0), 0x15BFB0: (0x80, 0xC0), 0x15C104: (0x80, 0xC0),
        0x15C240: (0x80, 0xC0), 0x15C7E0: (0x80, 0xC0), 0x15D46C: (0x80, 0xC0),
        0x15EFA8: (0x80, 0xC0), 0x1607B8: (0x80, 0xC0), 0x160870: (0x80, 0xC0),
        0x160B30: (0x80, 0xC0), 0x16119C: (0x80, 0xC0), 0x163F20: (0x80, 0xC0),
        0x1646A8: (0x80, 0xC0), 0x164A58: (0x81, 0xC0), 0x16501C: (0x80, 0xC0),
        0x16504C: (0x80, 0xC0), 0x1656B4: (0x80, 0xC0), 0x165CA0: (0x80, 0xC0),
        0x167100: (0x80, 0xC0), 0x167EB0: (0x80, 0xC0), 0x168758: (0x80, 0xC0),
        # RANDOM: comparacion/fallback internal 0x70 -> 0xBE
        0x15BF14: (0x70, 0xBE), 0x15D3D8: (0x70, 0xBE),
        0x15A268: (0x70, 0xBE),   # ruleta: fallback internal RANDOM 112 -> 190
        # bucles que recorren internal ids 0..0x7F
        0x15E8A4: (0x80, 0xC0), 0x15ED64: (0x80, 0xC0), 0x15EEAC: (0x80, 0xC0),
        0x16AD30: (0x80, 0xC0),   # limpiar fuente: 128 -> 192 shorts
        0x16B954: (0x80, 0xC0),   # filtro principal (s1<0x80 -> <0xC0)
        0x16BCFC: (0x80, 0xC0),   # segundo filtro
        # topes de la lista filtrada: max 198 (auStack_808[209], indice count+10)
        0x16AFBC: (0x7F, 0xC6), 0x16B060: (0x80, 0xC7),
        0x16B278: (0x7F, 0xC6), 0x16B3A0: (0x80, 0xC7),
    }
    for va, (old, new) in ui_const_patches.items():
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert (w & 0xFFFF) == old, (hex(va), hex(w), hex(old))
        patch_imm16(va, new)

    # 14a) FIX Nonstop/Challenge: el array de flags por internal id en W+0x3C24
    #      (128 entradas originales) se amplio a 192 con el parche 0x15E8A4
    #      (loop <0x80 -> <0xC0). Pero en W+0x3CC4 empieza el bloque de modo
    #      (flag de curso en W+0x3CC4, usado por 0x15E204 y por la precarga de
    #      etiquetas de curso 0x15E9xx/0x15E1xx); las entradas 160..191
    #      pisaban ese bloque y Challenge/Nonstop volvian a la UI de canciones.
    #      Se reubica el array a W+0x3E00 (hueco libre dentro del bloque S_NEW
    #      de 0x8000) y se actualizan el escritor del loop y los accesos
    #      directos a los indices 0x80 / 0x8E.
    INTFLAG_OLD, INTFLAG_NEW = 0x3C24, 0x3E00
    assert INTFLAG_NEW + 0xC0 <= 0x8000 - 0x14
    o = va_to_off(0x15E874)
    w = struct.unpack_from("<I", elf, o)[0]
    assert (w & 0xFFFF) == INTFLAG_OLD and (w >> 26) == 0x28, (hex(0x15E874), hex(w))
    patch_imm16(0x15E874, INTFLAG_NEW)              # sb v0, INTFLAG(v1)
    for va, old, idx in [(0x168FFC, 0x3CB2, 0x8E), (0x169008, 0x3CB2, 0x8E),
                         (0x169010, 0x3CA4, 0x80), (0x169018, 0x3CA4, 0x80),
                         (0x169028, 0x3CA4, 0x80)]:
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert (w & 0xFFFF) == old, (hex(va), hex(w), hex(old))
        patch_imm16(va, INTFLAG_NEW + idx)
    print(f"array flags internal W+{INTFLAG_OLD:#x} -> W+{INTFLAG_NEW:#x} "
          f"(192 B; evita pisar bloque curso W+0x3cc4)")

    # 14b) reubicar y ampliar el gestor de slots TCB (0x5265A0, 260 slots
    #      + 5 fuentes en 0x52AEC0). Con 189 canciones el registro de TCBs de
    #      pack571 supera los 260 slots y sobreescribe la tabla de fuentes en
    #      0x52AEC0; al iniciar cualquier cancion el loader de stage usa TCBs
    #      equivocados (labels de pack571) y el DMA GIF queda colgado.
    #      - array general -> TCB_SLOT_VA con capacidad TCB_SLOT_CAP (0x400)
    #      - tabla de fuentes -> TCB_FONT_VA = TCB_SLOT_VA + 0x400*0x48
    #      - bucles de 0x104 entradas -> 0x400
    #      - 0x11D550 usa indice fuente = a0 + 0x104 -> ori a0,a0,0x400
    #      - 0x11DC50 inicializa fuentes con base+0x4920/0x4940; se ajusta
    #        su base a (TCB_FONT_VA - 0x4920) para conservar esos offsets.
    # 14b) reubicar y ampliar el gestor de TCBs:
    #   - bloques auxiliares A (0x525530) y B (0x525D60): cabecera 0x10 +
    #     dos arrays de 0x104 u32 cada uno (offset segundo array 0x420).
    #   - slots TCB (0x5265A0, 260 x 0x48) y fuentes (0x52AEC0, 5 x 0x48).
    # Con 189 canciones los bucles de registro de pack571 llenan >260 slots:
    # se desbordan los arrays auxiliares/la tabla de fuentes y el DMA GIF de
    # carga de stage usa TCBs equivocados (cuelgue en cualquier cancion).
    # Nuevo layout en 0x3F0000..: A, B, slots (CAP=0x200), fuentes.
    A_OLD, B_OLD = 0x525530, 0x525D60
    A_NEW, B_NEW = TCB_BLK_A_VA, TCB_BLK_B_VA

    def patch_abs_ref(lui_va, imm_va, new_va):
        hi = ((new_va + 0x8000) >> 16) & 0xFFFF
        lo = (new_va - (hi << 16)) & 0xFFFF
        o = va_to_off(lui_va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert (w >> 26) == 0x0F, (hex(lui_va), hex(w))
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | hi)
        o = va_to_off(imm_va)
        w = struct.unpack_from("<I", elf, o)[0]
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | lo)

    for lui_va, imm_va, new_va in [
        (0x11C5D0, 0x11C5D8, A_NEW + 0x4),   # lw  -/A+4
        (0x11C5E4, 0x11C5F4, A_NEW),         # addiu t2,A
        (0x11C5E8, 0x11C610, B_NEW),         # addiu t1,B
        (0x11C604, 0x11C608, A_NEW + 0x8),   # lw  -/A+8
        (0x11C8E0, 0x11C8E8, A_NEW + 0xC),   # lw  -/A+0xC
        (0x11C8E4, 0x11C8EC, A_NEW),         # addiu t1,A
        (0x11C8F0, 0x11C8FC, B_NEW),         # addiu t0,B
        (0x11C908, 0x11C90C, A_NEW + 0x8),   # sw  -/A+8
        (0x11C914, 0x11C918, A_NEW + 0x4),   # sw  -/A+4
        (0x11C91C, 0x11C920, A_NEW + 0x4),   # lw  -/A+4
        (0x11C928, 0x11C92C, A_NEW),         # sw  -/A
        (0x11C580, 0x11C584, B_NEW + 0xC),   # getter B+0xC
        (0x11C590, 0x11C594, A_NEW + 0xC),   # getter A+0xC
        (0x11C5A4, 0x11C5A8, A_NEW + 0xC),   # setter A+0xC
        (0x11C5B4, 0x11C5B8, B_NEW + 0xC),   # setter B+0xC
        (0x11DED8, 0x11DEDC, A_NEW + 0xC),   # reset A+0xC
        (0x11DEE0, 0x11DEE4, B_NEW + 0xC),   # reset B+0xC
    ]:
        patch_abs_ref(lui_va, imm_va, new_va)

    # offsets del segundo array (0x420..0x43C) dentro de 0x11C5D0 y 0x11C8E0
    arr2_delta = TCB_ARR2_OFF_NEW - TCB_ARR2_OFF_OLD
    arr2_hits = 0
    for lo_va, hi_va in ((0x11C5D0, 0x11C840), (0x11C8E0, 0x11CA68)):
        for va in range(lo_va, hi_va, 4):
            o = va_to_off(va)
            w = struct.unpack_from("<I", elf, o)[0]
            op, imm = w >> 26, w & 0xFFFF
            if op in (0x09, 0x0D, 0x20, 0x21, 0x23, 0x24, 0x25, 0x28, 0x29, 0x2B) \
                    and 0x420 <= imm <= 0x43C:
                struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | (imm + arr2_delta))
                arr2_hits += 1
    assert arr2_hits >= 20, arr2_hits
    # bucles de limpieza de los arrays (antes 0xFC = 252 -> 256 entradas;
    # la cola desenrollada escribe 4 entradas extra tras el bucle).
    # OJO: los bucles incrementan de 8 en 8, por lo que con slti 0x1FC la
    # iteracion 0x1F8 se ejecuta y sale en 0x200 (512); por ello la cola
    # desenrollada de 4 palabras se desborda 16 bytes sobre TCB_BLK_B
    # (0x3F1010..0x3F101F, borrando B_NEW+0x0C) y tras TCB_BLK_B
    # (0x3F2020..0x3F202F). Se mantienen los limites 0x1FC (cubren 0..511)
    # y se anulan (NOP) los 8 sw $0 de cada cola desenrollada.
    for va in (0x11C940, 0x11C9E8):
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert (w & 0xFFFF) == 0xFC, (hex(va), hex(w))
        patch_imm16(va, TCB_SLOT_CAP - 4)
    for va in (
        0x11C990, 0x11C998, 0x11C9A0, 0x11C9A4,
        0x11C9A8, 0x11C9AC, 0x11C9B0, 0x11C9B4,
        0x11CA38, 0x11CA3C, 0x11CA40, 0x11CA44,
        0x11CA48, 0x11CA4C, 0x11CA50, 0x11CA54,
    ):
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert (w >> 26) == 0x2B and ((w >> 16) & 0x1F) == 0, (hex(va), hex(w))
        struct.pack_into("<I", elf, o, 0)
    print(f"TCB aux A/B: {A_OLD:#x}/{B_OLD:#x} -> {A_NEW:#x}/{B_NEW:#x} "
          f"(cap={TCB_SLOT_CAP}, arr2_off={TCB_ARR2_OFF_NEW:#x}, hits={arr2_hits}, tail NOPed)")

    font_init_base = TCB_FONT_VA - 0x4920
    tcb_ref_pairs = [
        (0x11C5E0, 0x11C5EC, 0x5265A0),
        (0x11C644, 0x11C64C, 0x5265B8),
        (0x11C7DC, 0x11C7E0, 0x5265C0),
        (0x11C844, 0x11C84C, 0x5265A0),
        (0x11C858, 0x11C85C, 0x5265B8),
        (0x11CA78, 0x11CA80, 0x5265C0),
        (0x11CAA4, 0x11CAB4, 0x5265A0),
        (0x11CC40, 0x11CC48, 0x5265A0),
        (0x11CCCC, 0x11CCE4, 0x5265A0),
        (0x11CD28, 0x11CD30, 0x5265E2),
        (0x11CDC4, 0x11CDD4, 0x5265A0),
        (0x11CE6C, 0x11CE74, 0x5265A0),
        (0x11D184, 0x11D18C, 0x5265A0),
        (0x11D194, 0x11D19C, 0x5265C0),
        (0x11D56C, 0x11D57C, 0x5265A0),
        (0x11D764, 0x11D76C, 0x5265C0),
        (0x11D7C8, 0x11D7CC, 0x5265A0),
        (0x11D85C, 0x11D86C, 0x5265C0),
        (0x11D8D0, 0x11D8D4, 0x5265A0),
        (0x11D9B8, 0x11D9C0, 0x5265A0),
        (0x11DA04, 0x11DA1C, 0x5265A0),
        (0x11DD10, 0x11DD18, 0x5265A0),
        (0x11DDD8, 0x11DDE0, 0x5265A0),
        (0x11DE40, 0x11DE48, 0x5265A0),
        (0x11DEA4, 0x11DEA8, 0x5265A0),
    ]
    for lui_va, addiu_va, old_val in tcb_ref_pairs:
        new_val = TCB_SLOT_VA + (old_val - TCB_SLOT_OLD)
        patch_addr_pair(lui_va, addiu_va, new_val)
    # 0x11DC50: bases para escribir la tabla de fuentes en +0x4920/+0x4940
    patch_addr_pair(0x11DC74, 0x11DC84, font_init_base)
    patch_addr_pair(0x11DCAC, 0x11DCB4, font_init_base)
    # 0x11DC50: 5 pares lui+sd que ponian a cero TCB_FONT_OLD[0..4]+0x20
    for idx, (lui_va, sd_va) in enumerate([
        (0x11DCA0, 0x11DCA4),
        (0x11DC98, 0x11DC9C),
        (0x11DC90, 0x11DC94),
        (0x11DC80, 0x11DC88),
        (0x11DC54, 0x11DC78),
    ]):
        patch_addr_pair(lui_va, sd_va, TCB_FONT_VA + 0x20 + idx * 0x48)
    # 0x11DD60: copia desde la tabla de fuentes (antes 0x52AEC0)
    patch_addr_pair(0x11DD68, 0x11DD70, TCB_FONT_VA)
    # 0x11D550: indice fuente = 0x104 + i -> 0x400 + i (ori)
    o = va_to_off(0x11D554)
    w = struct.unpack_from("<I", elf, o)[0]
    assert (w >> 26) == 0x09 and (w & 0xFFFF) == 0x104, hex(w)
    rs, rt = (w >> 21) & 0x1F, (w >> 16) & 0x1F
    struct.pack_into("<I", elf, o, (0x0D << 26) | (rs << 21) | (rt << 16) | TCB_SLOT_CAP)
    # limites de los bucles sobre slots TCB (antes 0x104 = 260)
    for va in (0x11C8CC, 0x11DD30, 0x11DD40, 0x11DE74, 0x11DEC4):
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert (w & 0xFFFF) == 0x104, (hex(va), hex(w))
        patch_imm16(va, TCB_SLOT_CAP)
    print(f"TCB slots: {TCB_SLOT_OLD:#x} (260) -> {TCB_SLOT_VA:#x} (cap={TCB_SLOT_CAP}); "
          f"fuentes {TCB_FONT_OLD:#x} -> {TCB_FONT_VA:#x}")

    # 11b) UI de records REACTIVADA (rama feat/mrecord-save):
    #      Se mantienen activos el icono de record/rango en Select Music
    #      (0x164934/0x164994), las barras de mejor puntuacion 1P/2P
    #      (0x1699F0/0x169E00), el texto "It's a New Record!" (0x1486D4/0x14B220)
    #      y la voz del anunciador (0x147AB8/0x147ABC/0x147C94).
    #      Se mantiene neutralizada FUN_001695b0 (0x1695B0) porque su cuerpo
    #      en 0x1695B8 aloja el cave del badge permanente de ordenacion.
    o = va_to_off(0x1695B0)
    assert struct.unpack_from("<I", elf, o)[0] == 0x27BDFEB0, hex(struct.unpack_from("<I", elf, o)[0])
    struct.pack_into("<I", elf, o, 0x03E00008)       # jr ra
    struct.pack_into("<I", elf, o + 4, 0x00C01021)   # addu v0,a2,zero
    print("UI de records reactivada (icono/barras/New Record/anunciador); 0x1695B0 sigue reservado para badge de ordenacion")

    # 14c) el TCB de UI 88x72 que devuelve FUN_001af6b0 (puntero 0x67f770) se
    #      registraba con id fijo 0xf4 (244) en 0x147754 y 0x17fd1c. Al ampliar
    #      las etiquetas de pack571 a 190 chunks, sus ids TCB pasan de 77..266
    #      y el chunk 167 (WITCH DOCTOR) usa el id 244: el TCB de UI lo pisaba
    #      y la fila del selector salia corrupta. Se mueve el TCB de UI al id
    #      libre 0x1f4 (500), dentro del cap 512 y fuera del rango de etiquetas.
    for va_tcb in (0x147754, 0x17FD1C):
        o = va_to_off(va_tcb)
        w = struct.unpack_from("<I", elf, o)[0]
        assert (w >> 26) == 0x09 and ((w >> 21) & 0x1F) == 0 and ((w >> 16) & 0x1F) == 5 \
            and (w & 0xFFFF) == 0xF4, (hex(va_tcb), hex(w))
        struct.pack_into("<I", elf, o, (w & 0xFFFF0000) | 0x1F4)
    print("TCB UI 88x72: id 0xf4 (244) -> 0x1f4 (500) para no pisar label WITCH DOCTOR")

    # 14d) FIX lista diferida de dibujo (banner de curso vacio en Challenge/
    #      Nonstop): las funciones que construyen entradas de la lista 4
    #      (0x119040, 0x119550, 0x119A00, 0x119DA0) empaquetan en la GIFtag
    #      (bits 16..31, ignorados por el GS) el slot+1 en 16 bits y las flags
    #      s4 (0..15) a partir del bit 24, solapando el byte alto del slot.
    #      El volcado 0x117D70 leia solo el byte 2 (lbu), de modo que con los
    #      slots nuevos >= 0x100 el indice se truncaba (0x112 -> 0x12) y el
    #      banner recibia la textura del slot 0x12. Se mueve s4 a los bits
    #      32..35 (libres) y el lector usa el slot+1 de 16 bits y s4 de byte4.
    for va in (0x1190F0, 0x1195F0):
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert w == 0x00021638, (hex(va), hex(w))      # dsll v0,v0,0x18
        struct.pack_into("<I", elf, o, 0x0002103C)     # dsll32 v0,v0,0
    for va in (0x119A50, 0x119DF0):
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert w == 0x00121E00, (hex(va), hex(w))      # sll v1,s2,0x18
        struct.pack_into("<I", elf, o, 0x0012183C)     # dsll32 v1,s2,0
    for va, old, new in (
        (0x117DF8, 0x92910002, 0x96910002),            # lbu s1,2(s4) -> lhu s1,2(s4)
        (0x117E04, 0x3090000F, 0x92900004),            # andi s0,a0,0xf -> lbu s0,4(s4)
        # NO tocar 0x117E08/0x117E10/0x117E1C ni 0x117E24..0x117EFC: esa rama
        # emite el DMA CALL (0x1164A0) que sube los glifos Shift-JIS a VRAM 0x2460!
    ):
        o = va_to_off(va)
        w = struct.unpack_from("<I", elf, o)[0]
        assert w == old, (hex(va), hex(w))
        struct.pack_into("<I", elf, o, new)
    print("dibujo diferido lista 4: slot+1 16 bits y s4 en bits 32..35 "
          "(fix banner curso vacio con slots >= 0x100)")

    # 15) FUN_00233eb0: dos arrays locales int[112] -> int[190]; ampliar
    #     frame 0x440 -> 0x6C0 (array A en sp+0xC0, B en sp+0x3C0).
    patch_imm16(0x233EB0, (-0x6C0) & 0xFFFF)
    patch_imm16(0x234424, 0x6C0)
    patch_imm16(0x233F18, 0x3C0)
    patch_imm16(0x233F94, 0x3C0)
    patch_imm16(0x2342B8, 0xBE)   # modulo RANDOM: 112 -> 190 registros
    # verificar que el rango nuevo de S y del workspace queda a cero en el ELF
    for chk_base, length in ((S_NEW, 0x8000), (SORT_WS_NEW, 0x1400)):
        o = va_to_off(chk_base)
        assert all(x == 0 for x in elf[o:o + length]), hex(chk_base)
    print(f"relocalizados: S={S_NEW:#x} (W={S_NEW+0x14:#x}), "
          f"sort_ws={SORT_WS_NEW:#x}, arrays S: src+0x1B00 A1+0x1900 A3+0x4000")

    # 11) savedata desactivada (comportamiento arcade): las dos corrutinas
    #     de carga/guardado de datos de memoria card (FUN_001AD670 y
    #     FUN_001ADB00) se sustituyen por un retorno inmediato 1 ("terminado").
    #     No se lee ni escribe el fichero de save en memory card, no aparece la
    #     pantalla de guardado y los records/scores no persisten.
    #     Probado en PCSX2: el titulo/selector/canciones funcionan y
    #     Mcd001.ps2 no se modifica.
    for va_save in (0x1AD670, 0x1ADB00):
        o = va_to_off(va_save)
        w0 = struct.unpack_from("<I", elf, o)[0]
        assert (w0 >> 26) == 0x09 and ((w0 >> 21) & 0x1F) == 0x1D, (hex(va_save), hex(w0))
        struct.pack_into("<III", elf, o, 0x24020001, 0x03E00008, 0x00000000)
    print("savedata desactivada: corrutinas 0x1AD670/0x1ADB00 -> return 1")
    # 11c) saltar tambien el chequeo de memory card del arranque (0x1BDB80
    #      estado 1, tras 0x1BDC64): fuerza la rama 0x1BDC7C -> 0x1BDCB0
    #      (estado 13, arranque normal), evitando el dialogo cyan vacio cuando
    #      no hay memory card o no esta formateada.
    o_mc_boot = va_to_off(0x1BDC7C)
    assert struct.unpack_from("<I", elf, o_mc_boot)[0] == 0x1080000C
    struct.pack_into("<I", elf, o_mc_boot, 0x1000000C)
    print("boot memory card dialog desactivado: 0x1BDC7C -> b 0x1bdcb0 (estado 13)")

    # 11d) menu principal limpio: ocultar DIET(1), LESSON(2), RECORDS(6),
    #      INFORMATION(7), CREDITS(9). Mantiene GAME(0), TRAINING(3), EDIT(4),
    #      OPTIONS(5) y ENDLESS(8 si desbloqueado). Mascaras: 0x0039 / 0x0139.
    menu_patches = [
        # Centrado vertical en 0x18f8c0 (5 items: v1=35, 4 items: v1=50)
        (0x18F910, 0x30640200, 0x10000005),
        (0x18F914, 0x2402FFE7, 0x24030023),
        (0x18F924, 0x2403FFF6, 0x24030032),
        # Filtro de dibujo en 0x18f8c0
        (0x18F9E0, 0x16840009, 0xA0650000),
        (0x18F9E4, 0xA0650000, 0x3C01002D),
        (0x18F9E8, 0x3C01002D, 0x8C23B454),
        (0x18F9EC, 0x8C23B454, 0x30630400),
        (0x18F9F0, 0x30630400, 0x24040039),
        (0x18F9F4, 0x10600010, 0x24070139),
        (0x18F9F8, 0x00000000, 0x00E3200B),
        (0x18F9FC, 0x1000000E, 0x02842006),
        (0x18FA00, 0x24070001, 0x30870001),
        (0x18FA04, 0x00000000, 0x1000000C),
        (0x18FA08, 0x24030009, 0x00000000),
        # Filtro de navegacion ARRIBA en 0x18fe20
        (0x18FF68, 0x14450005, 0x24010039),
        (0x18FF6C, 0x0000502D, 0x240A0139),
        (0x18FF70, 0x1100000B, 0x0148080B),
        (0x18FF74, 0x00000000, 0x00410806),
        (0x18FF78, 0x10000009, 0x302A0001),
        (0x18FF7C, 0x240A0001, 0x10000008),
        (0x18FF80, 0x14440005, 0x00000000),
        # Filtro de navegacion ABAJO en 0x18fe20
        (0x190038, 0x14450005, 0x24010039),
        (0x19003C, 0x0000502D, 0x240A0139),
        (0x190040, 0x1100000B, 0x0148080B),
        (0x190044, 0x00000000, 0x00410806),
        (0x190048, 0x10000009, 0x302A0001),
        (0x19004C, 0x240A0001, 0x10000008),
        (0x190050, 0x14440005, 0x00000000),
        # Ocultar iconos NEW! parpadeantes en el menu principal (jal 0x18f250)
        (0x18FDE4, 0x0C063C94, 0x00000000),
    ]
    for va, old, new in menu_patches:
        o = va_to_off(va)
        cur = struct.unpack_from("<I", elf, o)[0]
        assert cur == old, (hex(va), hex(cur), hex(old))
        struct.pack_into("<I", elf, o, new)
    print("menu principal limpiado: GAME/TRAINING/EDIT/OPTIONS/ENDLESS (ocultos DIET/LESSON/RECORDS/INFO/CREDITS)")

    # 11e) reciclar modo de ordenacion 4 (BEST, 0x16B588) en orden por dificultad
    #      (pies 1..10 ascendente): usa Heavy SP (bits 8..11 de META+0x24) y
    #      cae a Challenge SP (bits 12..15) si Heavy==0 (19 temas *3 de MAX2).
    sort_feet_patch = [
        (0x16B588, 0x0220202D, 0x94440024),  # lhu a0, 0x24(v0)
        (0x16B58C, 0x0C05FE14, 0x00041A02),  # srl v1, a0, 8
        (0x16B590, 0x24050004, 0x3063000F),  # andi v1, v1, 0xf
        (0x16B594, 0xAE620000, 0x00042302),  # srl a0, a0, 12
        (0x16B598, 0x24020001, 0x0083180A),  # movz v1, a0, v1
        (0x16B59C, 0x100000E8, 0x10000005),  # b 0x16b5b4 (reusa epilogo BPM)
        (0x16B5A0, 0xAE420000, 0x00000000),  # nop
    ]
    for va, old, new in sort_feet_patch:
        o = va_to_off(va)
        cur = struct.unpack_from("<I", elf, o)[0]
        assert cur == old, (hex(va), hex(cur), hex(old))
        struct.pack_into("<I", elf, o, new)
    print("ordenacion modo 4 (BEST) -> SORT FEET (Heavy SP, fallback Challenge)")

    # 11f) quitar carpetas/SERIES (modo 8) del ciclo de ordenacion en Select Music:
    #      [1, 8, 2, 3, 4] (mod 5) -> [1, 2, 3, 4, 4] (mod 4)
    #      (DEFAULT -> ABC -> BPM -> SORT FEET)
    folder_remove_patches = [
        (0x2841C4, 8, 2),
        (0x2841C8, 2, 3),
        (0x2841CC, 3, 4),
        (0x15AFA0, 0x2CA20005, 0x2CA20004),  # sltiu v0, a1, 5 -> 4
        (0x15AFB4, 0x24030005, 0x24030004),  # li v1, 5 -> 4
    ]
    for va, old, new in folder_remove_patches:
        o = va_to_off(va)
        cur = struct.unpack_from("<I", elf, o)[0]
        assert cur == old, (hex(va), hex(cur), hex(old))
        struct.pack_into("<I", elf, o, new)
    print("carpetas SERIES (modo 8) eliminadas del ciclo de ordenacion: DEFAULT/ABC/BPM/FEET")

    # 11g) desactivar el popup vacio de FOLDER SELECT / Edit Data / LibraryData
    #      en Select Music (0x15D988/0x15D684 -> salida normal 0x15DB48, y
    #      0x15C130/0x15C134 impide activar el modo LibraryData 0x908(s4)).
    folder_popup_patches = [
        (0x15D988, 0x24020001, 0x1000006F),  # b 0x15db48
        (0x15D98C, 0xA282090A, 0x00000000),  # nop
        (0x15D684, 0x24030004, 0x10000130),  # b 0x15db48
        (0x15D688, 0x24020001, 0x00000000),  # nop
        (0x15C130, 0x0C049674, 0x00000000),  # nop (no SE)
        (0x15C134, 0xA2820908, 0xA2800908),  # sb zero, 0x908(s4) (no LibraryData)
    ]
    for va, old, new in folder_popup_patches:
        o = va_to_off(va)
        cur = struct.unpack_from("<I", elf, o)[0]
        assert cur == old, (hex(va), hex(cur), hex(old))
        struct.pack_into("<I", elf, o, new)
    print("popup FOLDER SELECT / Edit Data desactivado en Select Music")

    # 11g2) redirigir Cross (X, 0x0040) hacia el ciclo de filtros (igual que Start)
    #       y evitar que corte el audio de preview en Select Music.
    cross_sort_patches = [
        (0x15AE6C, 0x30420800, 0x30420840),  # P1: Start | Cross
        (0x15AE98, 0x30420800, 0x30420840),  # P2: Start | Cross
        (0x15BFE0, 0x0C049654, 0x00000000),  # no cortar preview con Cross
    ]
    for va, old, new in cross_sort_patches:
        o = va_to_off(va)
        cur = struct.unpack_from("<I", elf, o)[0]
        assert cur == old, (hex(va), hex(cur), hex(old))
        struct.pack_into("<I", elf, o, new)
    print("boton Cross (X) redirigido al ciclo de filtros (sin cortar preview)")

    # 11h) badge permanente discreto del modo de tri activo en Select Music
    #      (barra superior: x=77, y=-202, h=30, centrado entre '// Select Music'
    #      y '++ / 99'; usando sprite 570[34] slot 0x3B y tabla UV nativa
    #      0x283EF0). Code cave en .text muerto 0x1695B8 (PH0 RWX), enganchado
    #      desde 0x15FFA0 (ya neutralizado).
    BADGE_HOOK_VA = 0x15FFA0
    BADGE_CAVE_VA = 0x1695B8
    badge_cave = [
        0x27BDFF40,  # addiu sp, sp, -0xc0
        0xFFBF00B0,  # sd ra, 0xb0(sp)
        0x7FB200A0,  # sq s2, 0xa0(sp)
        0x7FB10090,  # sq s1, 0x90(sp)
        0x7FB00080,  # sq s0, 0x80(sp)
        0x00C0902D,  # daddu s2, a2, zero
        0x3C02005B,  # lui v0, 0x5b
        0x8043AC3B,  # lb v1, -0x53c5(v0)  ; 0x5BAC3B active sort mode
        0x24020004,  # addiu v0, zero, 4
        0x1062000A,  # beq v1, v0, mode_ok
        0x0000882D,  # daddu s1, zero, zero ; idx=0 (FEET)
        0x24020002,  # addiu v0, zero, 2
        0x10620007,  # beq v1, v0, mode_ok
        0x24110001,  # addiu s1, zero, 1    ; idx=1 (ABC)
        0x24020008,  # addiu v0, zero, 8
        0x10620004,  # beq v1, v0, mode_ok
        0x24110002,  # addiu s1, zero, 2    ; idx=2 (SERIES)
        0x24020003,  # addiu v0, zero, 3
        0x14620030,  # bne v1, v0, done
        0x24110003,  # addiu s1, zero, 3    ; idx=3 (BPM)
        # mode_ok (+0x050):
        0x0C048F44,  # jal 0x123d10
        0x2404003B,  # addiu a0, zero, 0x3b ; TCB slot 0x3B (570[34])
        0x1040002C,  # beq v0, zero, done
        0x0040802D,  # daddu s0, v0, zero
        0x86050000,  # lh a1, 0x0(s0)
        0x0C047614,  # jal 0x11d850
        0x03A0202D,  # daddu a0, sp, zero
        0x3C080028,  # lui t0, 0x28
        0x25083EF0,  # addiu t0, t0, 0x3ef0 ; sort badge UV table
        0x001148C0,  # sll t1, s1, 3
        0x01094021,  # addu t0, t0, t1
        0x8D0A0000,  # lw t2, 0x0(t0)       ; u_off
        0x8D0B0004,  # lw t3, 0x4(t0)       ; width
        0x240C004D,  # addiu t4, zero, 77   ; screen X (centered between '// Select Music' and '++ / 99')
        0x448C0000,  # mtc1 t4, $f0
        0x240DFF36,  # addiu t5, zero, -202 ; screen Y (top bar)
        0x448D0800,  # mtc1 t5, $f1
        0x46800020,  # cvt.s.w $f0, $f0
        0x46800860,  # cvt.s.w $f1, $f1
        0xE7A00050,  # swc1 $f0, 0x50(sp)
        0xE7A10054,  # swc1 $f1, 0x54(sp)
        0x240C3600,  # addiu t4, zero, 0x3600
        0xAFAC0058,  # sw t4, 0x58(sp)
        0x448B1000,  # mtc1 t3, $f2
        0x240D001E,  # addiu t5, zero, 30   ; height 30 px
        0x448D1800,  # mtc1 t5, $f3
        0x468010A0,  # cvt.s.w $f2, $f2
        0x468018E0,  # cvt.s.w $f3, $f3
        0xE7A2005C,  # swc1 $f2, 0x5c(sp)
        0xE7A30060,  # swc1 $f3, 0x60(sp)
        0x860C0004,  # lh t4, 0x4(s0)
        0x018A6021,  # addu t4, t4, t2
        0x860D0006,  # lh t5, 0x6(s0)
        0x25AD00B0,  # addiu t5, t5, 0xb0
        0x448C0000,  # mtc1 t4, $f0
        0x448D0800,  # mtc1 t5, $f1
        0x46800020,  # cvt.s.w $f0, $f0
        0x46800860,  # cvt.s.w $f1, $f1
        0xE7A00064,  # swc1 $f0, 0x64(sp)
        0xE7A10068,  # swc1 $f1, 0x68(sp)
        0x3C0C8080,  # lui t4, 0x8080
        0x358C8080,  # ori t4, t4, 0x8080
        0xAFAC006C,  # sw t4, 0x6c(sp)
        0x240C0100,  # addiu t4, zero, 0x100
        0xAFAC0070,  # sw t4, 0x70(sp)
        0x0C046758,  # jal 0x119d60
        0x27A40050,  # addiu a0, sp, 0x50
        # done (+0x10C):
        0x02401021,  # addu v0, s2, zero
        0xDFBF00B0,  # ld ra, 0xb0(sp)
        0x7BB200A0,  # lq s2, 0xa0(sp)
        0x7BB10090,  # lq s1, 0x90(sp)
        0x7BB00080,  # lq s0, 0x80(sp)
        0x03E00008,  # jr ra
        0x27BD00C0,  # addiu sp, sp, 0xc0
    ]
    o_hook = va_to_off(BADGE_HOOK_VA)
    assert struct.unpack_from("<I", elf, o_hook)[0] == 0x0C05A56C
    struct.pack_into("<I", elf, o_hook, (3 << 26) | (BADGE_CAVE_VA >> 2))
    o_cave = va_to_off(BADGE_CAVE_VA)
    struct.pack_into(f"<{len(badge_cave)}I", elf, o_cave, *badge_cave)
    print(f"badge permanente de ordenacion instalado en {BADGE_CAVE_VA:#x} ({len(badge_cave)*4} B), hook {BADGE_HOOK_VA:#x}")

    # 11i) Persistencia de MRecord (0x3E58F0, 0x6900 B) en archivo companero
    #      /BISLPM-65358omni/mrecord.bin usando libmc 2.5 (sin tocar
    #      BISLPM-65358system ni los 11 sitios 0x8E58).
    #      Instalado en PH1 (0x6DC100.., tras unlock_cave_a/b/c).
    #      OJO: 0x1AD670 = SAVE (ctx gp-0x7E48), 0x1ADB00 = LOAD (ctx gp-0x7E44).
    MREC_CAVE_VA = 0x6DC100
    MREC_CAVE_END = 0x6E0000
    SCE_MC_GETINFO = 0x1113B0
    SCE_MC_OPEN    = 0x110BF8
    SCE_MC_MKDIR   = 0x110D20
    SCE_MC_CLOSE   = 0x110D58
    SCE_MC_READ    = 0x110F78
    SCE_MC_WRITE   = 0x111090
    SCE_MC_SYNC    = 0x111278
    MREC_SIZE      = 0x6900
    SAVEDATA_VA    = 0x2C58A0
    SAVEDATA_SIZE  = 0x8E58

    # Helpers MIPS minimos
    def _j(va): return (0x02 << 26) | (va >> 2)
    def _jal(va): return (0x03 << 26) | (va >> 2)
    def _lui(rt, imm): return (0x0F << 26) | (rt << 16) | (imm & 0xFFFF)
    def _ori(rt, rs, imm): return (0x0D << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
    def _addiu(rt, rs, imm): return (0x09 << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
    def _lw(rt, off, rs): return (0x23 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
    def _ld(rt, off, rs): return (0x37 << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
    def _sd(rt, off, rs): return (0x3F << 26) | (rs << 21) | (rt << 16) | (off & 0xFFFF)
    def _slti(rt, rs, imm): return (0x0A << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
    def _bltz(rs, rel): return (0x01 << 26) | (rs << 21) | (0 << 16) | (rel & 0xFFFF)
    def _beq(rs, rt, rel): return (0x04 << 26) | (rs << 21) | (rt << 16) | (rel & 0xFFFF)
    def _bne(rs, rt, rel): return (0x05 << 26) | (rs << 21) | (rt << 16) | (rel & 0xFFFF)
    def _move(rd, rs): return (rs << 21) | (rd << 11) | 0x2D
    def _jr_ra(): return 0x03E00008
    def _la(rt, addr):
        hi = ((addr + 0x8000) >> 16) & 0xFFFF
        lo = (addr - (hi << 16)) & 0xFFFF
        return [_lui(rt, hi), _addiu(rt, rt, lo)]

    # Strings embebidos al principio del cave (alineados a 4 bytes)
    dir_str = b"/BISLPM-65358omni\x00"
    dir_str += b"\x00" * ((4 - len(dir_str) % 4) % 4)
    file_str = b"/BISLPM-65358omni/mrecord.bin\x00"
    file_str += b"\x00" * ((4 - len(file_str) % 4) % 4)
    dir_va = MREC_CAVE_VA
    file_va = dir_va + len(dir_str)
    code_va = file_va + len(file_str)

    # Registros: sp=29, ra=31, s0=16, v0=2, v1=3, a0=4, a1=5, a2=6, a3=7, t0=8, zero=0
    # Frame 0x30: 0x00=type, 0x04=free, 0x08=fmt, 0x0C=cmd, 0x10=res, 0x20=s0, 0x28=ra
    def _build_mrec_fn(fn_va, is_save):
        words, labels, patches = [], {}, []
        def pc(): return fn_va + len(words) * 4
        def emit(w): words.append(w)
        def label(name): labels[name] = pc()
        def br(kind, r1, r2, target):
            patches.append((len(words), kind, r1, r2, target))
            emit(0)

        emit(_addiu(29, 29, -0x30))
        emit(_sd(31, 0x28, 29))
        emit(_sd(16, 0x20, 29))

        # Drenar cualquier comando libmc async pendiente antes de sceMcGetInfo
        emit(_move(4, 0)); emit(_addiu(5, 29, 0x0C)); emit(_addiu(6, 29, 0x10))
        emit(_jal(SCE_MC_SYNC)); emit(0)

        # sceMcGetInfo(0, 0, &type, &free, &fmt)
        emit(_move(4, 0)); emit(_move(5, 0))
        emit(_addiu(6, 29, 0x00)); emit(_addiu(7, 29, 0x04)); emit(_addiu(8, 29, 0x08))
        emit(_jal(SCE_MC_GETINFO)); emit(0)
        br("bltz", 2, 0, "done"); emit(0)
        emit(_move(4, 0)); emit(_addiu(5, 29, 0x0C)); emit(_addiu(6, 29, 0x10))
        emit(_jal(SCE_MC_SYNC)); emit(0)
        # if res < -1 || type != 2 || fmt == 0 -> done
        emit(_lw(2, 0x10, 29)); emit(_slti(3, 2, -1))
        br("bne", 3, 0, "done"); emit(0)
        emit(_lw(2, 0x00, 29)); emit(_addiu(3, 0, 2))
        br("bne", 2, 3, "done"); emit(0)
        emit(_lw(2, 0x08, 29))
        br("beq", 2, 0, "done"); emit(0)

        if is_save:
            emit(_move(4, 0)); emit(_move(5, 0))
            for w in _la(6, dir_va): emit(w)
            emit(_jal(SCE_MC_MKDIR)); emit(0)
            br("bltz", 2, 0, "skip_mkdir_sync"); emit(0)
            emit(_move(4, 0)); emit(_addiu(5, 29, 0x0C)); emit(_addiu(6, 29, 0x10))
            emit(_jal(SCE_MC_SYNC)); emit(0)
            label("skip_mkdir_sync")

        # sceMcOpen(0, 0, file_va, mode)  (1=RDONLY, 0x202=WRONLY|CREAT)
        emit(_move(4, 0)); emit(_move(5, 0))
        for w in _la(6, file_va): emit(w)
        emit(_jal(SCE_MC_OPEN)); emit(_addiu(7, 0, 0x202 if is_save else 1))
        br("bltz", 2, 0, "done"); emit(0)
        emit(_move(4, 0)); emit(_addiu(5, 29, 0x0C)); emit(_addiu(6, 29, 0x10))
        emit(_jal(SCE_MC_SYNC)); emit(0)
        emit(_lw(16, 0x10, 29))      # s0 = fd
        br("bltz", 16, 0, "done"); emit(0)

        # sceMcWrite / sceMcRead (s0, REC_NEW_BASE, 0x6900)
        emit(_move(4, 16))
        for w in _la(5, REC_NEW_BASE): emit(w)
        emit(_jal(SCE_MC_WRITE if is_save else SCE_MC_READ)); emit(_addiu(6, 0, MREC_SIZE))
        emit(_move(4, 0)); emit(_addiu(5, 29, 0x0C)); emit(_addiu(6, 29, 0x10))
        emit(_jal(SCE_MC_SYNC)); emit(0)

        # Tambien guardar/cargar SaveData (0x2C58A0, 0x8E58 B): opciones,
        # records de courses Oni/Nonstop, high_score, etc.
        emit(_move(4, 16))
        for w in _la(5, SAVEDATA_VA): emit(w)
        emit(_jal(SCE_MC_WRITE if is_save else SCE_MC_READ)); emit(_ori(6, 0, SAVEDATA_SIZE))
        emit(_move(4, 0)); emit(_addiu(5, 29, 0x0C)); emit(_addiu(6, 29, 0x10))
        emit(_jal(SCE_MC_SYNC)); emit(0)

        if not is_save:
            # Re-aplicar los 44 desbloqueos tras cargar SaveData
            for w in _la(9, 0x2CB450): emit(w)
            emit(_addiu(10, 0, -1)); emit(0xAD2A0000)
            emit(_ori(10, 0, 0xFFFF)); emit(0xAD2A0004)
            for w in _la(9, 0x2C25F0): emit(w)
            emit(_addiu(10, 0, -1)); emit(0xAD2A0000)
            emit(_ori(10, 0, 0xFFFF)); emit(0xAD2A0004)

        # sceMcClose(s0)
        emit(_jal(SCE_MC_CLOSE)); emit(_move(4, 16))
        emit(_move(4, 0)); emit(_addiu(5, 29, 0x0C)); emit(_addiu(6, 29, 0x10))
        emit(_jal(SCE_MC_SYNC)); emit(0)

        # Marcar exito en ctx->0x5C (0x1AD670=SAVE uses gp-0x7E48; 0x1ADB00=LOAD uses gp-0x7E44)
        if is_save:
            emit(0x8F8381B8)  # lw v1, -0x7e48(gp)
            emit(0x24020001)  # addiu v0, zero, 1
            emit(0xAC62005C)  # sw v0, 0x5c(v1)
        else:
            emit(0x8F8381BC)  # lw v1, -0x7e44(gp)
            emit(0x24020001)  # addiu v0, zero, 1
            emit(0xAC62005C)  # sw v0, 0x5c(v1)
            emit(0xAC600058)  # sw zero, 0x58(v1)

        label("done")
        emit(_addiu(2, 0, 1))
        emit(_ld(31, 0x28, 29))
        emit(_ld(16, 0x20, 29))
        emit(_jr_ra())
        emit(_addiu(29, 29, 0x30))

        for idx, kind, r1, r2, target in patches:
            rel = (labels[target] - (fn_va + (idx + 1) * 4)) >> 2
            if kind == "bltz": words[idx] = _bltz(r1, rel)
            elif kind == "beq": words[idx] = _beq(r1, r2, rel)
            elif kind == "bne": words[idx] = _bne(r1, r2, rel)
        return words

    load_va = code_va
    load_words = _build_mrec_fn(load_va, is_save=False)
    save_va = load_va + len(load_words) * 4
    save_words = _build_mrec_fn(save_va, is_save=True)
    mrec_end_va = save_va + len(save_words) * 4
    assert mrec_end_va <= MREC_CAVE_END, (hex(mrec_end_va), hex(MREC_CAVE_END))

    o_mrec = va_to_off(MREC_CAVE_VA)
    blob = dir_str + file_str + struct.pack(f"<{len(load_words)}I", *load_words) + struct.pack(f"<{len(save_words)}I", *save_words)
    assert all(b == 0 for b in elf[o_mrec:o_mrec + len(blob)])
    elf[o_mrec:o_mrec + len(blob)] = blob

    # Redirigir 0x1AD670 (SAVE) -> save_va y 0x1ADB00 (LOAD) -> load_va
    struct.pack_into("<III", elf, va_to_off(0x1AD670), _j(save_va), 0, 0)
    struct.pack_into("<III", elf, va_to_off(0x1ADB00), _j(load_va), 0, 0)

    # Auto-load al arranque (hook en 0x1BDCB0, tras el bypass 0x1BDC7C -> b 0x1bdcb0)
    # y auto-save tras cada cancion (hook en 0x19B0B0, fin del update de MRecord).
    boot_load_va = mrec_end_va
    boot_load_words = [
        _jal(load_va), 0,
        _jal(0x1BE9F0), _addiu(4, 0, 0xD),
        _j(0x1BE970), 0,
    ]
    auto_save_va = boot_load_va + len(boot_load_words) * 4
    auto_save_words = [
        _addiu(29, 29, -0x10), _sd(31, 0x00, 29),
        _jal(0x199290), 0,
        _jal(save_va), 0,
        _ld(31, 0x00, 29),
        _jr_ra(), _addiu(29, 29, 0x10),
    ]
    mrec_total_end = auto_save_va + len(auto_save_words) * 4
    assert mrec_total_end <= MREC_CAVE_END, (hex(mrec_total_end), hex(MREC_CAVE_END))
    extra_mrec = struct.pack(f"<{len(boot_load_words)}I", *boot_load_words) \
               + struct.pack(f"<{len(auto_save_words)}I", *auto_save_words)
    elf[va_to_off(boot_load_va):va_to_off(boot_load_va) + len(extra_mrec)] = extra_mrec
    struct.pack_into("<I", elf, va_to_off(0x1BDCB0), _j(boot_load_va))
    struct.pack_into("<I", elf, va_to_off(0x1BDCB4), 0)
    struct.pack_into("<I", elf, va_to_off(0x19B0B0), _jal(auto_save_va))
    print(f"MRecord companion save instalado en PH1 {MREC_CAVE_VA:#x}..{mrec_total_end:#x}: "
          f"save={save_va:#x} (0x1AD670), load={load_va:#x} (0x1ADB00), "
          f"boot_load={boot_load_va:#x} (0x1BDCB0), auto_save={auto_save_va:#x} (0x19B0B0)")

    # 14e) desbloqueo por defecto: se marcan los 44 ids en el bitset de SaveData
    #      (0x2CB450/0x2CB454 = FFFFFFFF/0000FFFF) y en su copia shadow
    #      (0x2C25F0/0x2C25F4), porque 0x1B1C00 restaura save desde shadow.
    #      IMPORTANTE: los stubs se instalan en PH1 (0x6DC000, zona libre tras
    #      video_extra) y NO en 0x117E24..0x117EFC, que es la rama DMA CALL de
    #      los glifos Shift-JIS (0x1164C0 / VRAM 0x2460).
    unlock_cave_a = [
        0x27BDFFF0, 0xFFBF0000,          # addiu sp,-16 ; sd ra,0(sp)
        0x0C09246E, 0x00000000,          # jal 0x2491b8 (memset) ; nop
        0x3C02002D, 0x2442B450,          # lui v0,0x2d ; addiu v0,-0x4bb0 (0x2cb450)
        0x2403FFFF, 0xAC430000,          # addiu v1,-1 ; sw 0(v0)
        0x3403FFFF, 0xAC430004,          # ori v1,0xffff ; sw 4(v0)
        0x3C02002C, 0x244225F0,          # lui v0,0x2c ; addiu v0,0x25f0 (0x2c25f0 shadow)
        0x2403FFFF, 0xAC430000,          # addiu v1,-1 ; sw 0(v0)
        0x3403FFFF, 0xAC430004,          # ori v1,0xffff ; sw 4(v0)
        0xDFBF0000, 0x03E00008, 0x27BD0010,  # ld ra,0(sp) ; jr ra ; addiu sp,16
    ]
    unlock_cave_b = [
        0x3C02002D, 0x2442B450,          # save 0x2cb450
        0x2403FFFF, 0xAC430000, 0x3403FFFF, 0xAC430004,
        0x3C02002C, 0x244225F0,          # shadow 0x2c25f0
        0x2403FFFF, 0xAC430000, 0x3403FFFF, 0xAC430004,
        0x8F828104, 0x24030001, 0xAC4301AC,  # lw v0,-0x7efc(gp); li v1,1; sw 0x1ac(v0)
        0x03E00008, 0x00000000,          # jr ra ; nop
    ]
    # stub C: marca save + shadow ANTES de memcpy(0xF46C00, 0x2C58A0, 0x8E58)
    unlock_cave_c = [
        0x27BDFFF0, 0xFFBF0000,          # addiu sp,-16 ; sd ra,0(sp)
        0x3C08002D, 0x2508B450,          # t0 = 0x2cb450 (preserva a0/a1/a2)
        0x2409FFFF, 0xAD090000, 0x3409FFFF, 0xAD090004,
        0x3C08002C, 0x250825F0,          # t0 = 0x2c25f0 (shadow)
        0x2409FFFF, 0xAD090000, 0x3409FFFF, 0xAD090004,
        0x0C092466, 0x00000000,          # jal 0x249198 (memcpy) ; nop
        0xDFBF0000, 0x03E00008, 0x27BD0010,
    ]
    UNLOCK_CAVE_A_VA = 0x6DC000
    assert VIDEO_EXTRA_VA + len(extra_buf) <= UNLOCK_CAVE_A_VA
    UNLOCK_CAVE_B_VA = UNLOCK_CAVE_A_VA + len(unlock_cave_a) * 4
    UNLOCK_CAVE_C_VA = UNLOCK_CAVE_B_VA + len(unlock_cave_b) * 4
    UNLOCK_END_VA = UNLOCK_CAVE_C_VA + len(unlock_cave_c) * 4
    assert UNLOCK_END_VA <= LOAD_VA + BLOB_SIZE
    o_uc = BLOB_FILE_OFF + (UNLOCK_CAVE_A_VA - LOAD_VA)
    assert all(b == 0 for b in elf[o_uc:o_uc + (UNLOCK_END_VA - UNLOCK_CAVE_A_VA)])
    struct.pack_into(f"<{len(unlock_cave_a)}I", elf, o_uc, *unlock_cave_a)
    struct.pack_into(f"<{len(unlock_cave_b)}I", elf, o_uc + len(unlock_cave_a) * 4, *unlock_cave_b)
    struct.pack_into(f"<{len(unlock_cave_c)}I", elf, o_uc + (len(unlock_cave_a) + len(unlock_cave_b)) * 4, *unlock_cave_c)

    unlock_patch = [
        _jal(UNLOCK_CAVE_B_VA),
        0x00000000,  # nop
        0x10000008,  # b 0x1b10a8
        0x00000000,  # nop
        0, 0, 0, 0, 0, 0, 0,
    ]
    o = va_to_off(0x1B107C)
    old_unlock = struct.unpack_from("<7I", elf, o)
    assert old_unlock[0] == 0x8C22B450 and old_unlock[1] == 0x30420001 \
        and old_unlock[2] == 0x10400008, [hex(x) for x in old_unlock]
    struct.pack_into("<11I", elf, o, *unlock_patch)
    o = va_to_off(0x1BDE30)
    assert struct.unpack_from("<I", elf, o)[0] == 0x0C092466
    struct.pack_into("<I", elf, o, _jal(UNLOCK_CAVE_C_VA))
    o = va_to_off(0x19B104)
    assert struct.unpack_from("<I", elf, o)[0] == 0x0C09246E
    struct.pack_into("<I", elf, o, _jal(UNLOCK_CAVE_A_VA))
    # courses: FUN_00236ac0 (chequeo de desbloqueo de course) -> siempre 1
    o = va_to_off(0x236AC0)
    assert struct.unpack_from("<3I", elf, o) == (0x8F83A03C, 0x00041080, 0x00431021)
    struct.pack_into("<3I", elf, o, 0x24020001, 0x03E00008, 0x00000000)
    print(f"desbloqueo por defecto en PH1 ({UNLOCK_CAVE_A_VA:#x}..{UNLOCK_END_VA:#x}): bitset SaveData+0x5bb0/shadow = 44 ids activos; 0x117E24..0x117EFC intacto")

    print(f"ELF parcheado; tables: meta={META_VA:#x} preview={PREVIEW_VA:#x} "
          f"audio={AUDIO_VA:#x} bg={BG_VA:#x} synth={SYNTH_VA:#x} ordered={ORDERED_VA:#x}")

    # anadir segmentos PT_LOAD extra (chunks nuevos de pack571) al ELF
    finalize_elf_segments(elf, pack571_extra_segments)

    # ------------------------------------------------------- escribir el ISO
    if ELF_ONLY:
        out_elf = OUT_ISO
        out_elf.parent.mkdir(parents=True, exist_ok=True)
        out_elf.write_bytes(elf)
        print(f"ELF parcheado escrito en {out_elf} (sin reconstruir ISO)")
        INFO_PATH.write_text(
            json.dumps(dict(
                meta_va=META_VA, preview_va=PREVIEW_VA, audio_va=AUDIO_VA,
                bg_va=BG_VA, ordered_va=ORDERED_VA, status_va=STATUS_VA,
                gentbl_va=GENTBL_VA, rec_new_base=REC_NEW_BASE, rec_new_anchor=REC_NEW_ANCHOR,
                pack573_va=PACK573_VA, pack574_va=PACK574_VA,
                append_lba=append_lba, append_off=append_off,
                fd_new_size=new_fd_size, new_sd_lba=new_sd_lba,
                new_sd_size=sd_old_size + len(sd_new_slots) * SD_PREVIEW_SLOT,
                new_total_sectors=None,
                pack571=layout["pack571"], pack572=layout["pack572"],
                pack573=layout["pack573"],
                audio_desc=audio_desc, bg_desc=bg_desc,
                preview_base_value=415,
                svag_jobs=[(x[0], x[1], x[3], x[4]) for x in svag_copy_jobs],
                bg_jobs=[(x[0], x[1], x[3], x[4]) for x in bg_copy_jobs],
                video_jobs=[(vid, dst_off, sz) for vid, src_ent, dst_off, sz in video_copy_jobs],
                pack571_extra=[(va, len(data)) for va, data in pack571_extra_segments],
                total_videos=total_videos,
                video_extra_va=VIDEO_EXTRA_VA,
                video_extra_bytes=len(extra_buf),
                frame_tbl_va=new_frame_table_va,
                main_names_va=new_main_table_va,
                ps_names_va=new_ps_table_va,
                ps_total=new_ps_total,
                savedata_patches=[0x1AD670, 0x1ADB00],
            ), indent=2), encoding="utf-8")
        for g in donors.values():
            g.close()
        base.close()
        return
    os.makedirs(OUT_ISO.parent, exist_ok=True)
    print("copiando ISO base...", flush=True)
    shutil.copyfile(BASE_ISO, OUT_ISO)
    print("copiado; escribiendo cambios...", flush=True)

    # Hoja arcade READY/HERE WE GO/CLEARED/FAILED (FILEDATA id 570): OPCIONAL.
    # Solo se sustituye si el usuario aporta los 4 PNG en --arcade-dir o en
    # assets/arcade/ (ready.png, here we go.png, cleared.png, failed.png).
    sheet_ent = base.entry_by_id(570)
    sheet = build_arcade_ready_stream(base, ARCADE_DIR)
    if sheet:
        sheet_off, sheet_avail, sheet_comp = sheet
        print(f"hoja READY arcade opcional: FILEDATA id 570 off {sheet_ent.offset:#x}+{sheet_off:#x} "
              f"comp {len(sheet_comp)}/{sheet_avail} B", flush=True)
    else:
        print("hoja READY arcade: sin PNG opcionales, se conserva la hoja original de EXTREME", flush=True)

    # Donantes: ventanas de datos
    donor_iso_lba = {}
    for key in ("SLPM_652.77", "SLPM_621.54"):
        gd = donors[key]
        donor_iso_lba[key] = dict(
            iso_path=str(gd.iso_path),
            fd_lba=gd.iso.files["DATA/FILEDATA.BIN"].lba,
        )

    with open(OUT_ISO, "r+b") as f:
        # FILEDATA: packs al inicio del area de append
        f.seek(fd_lba * SECTOR + off571); f.write(pack571_new)
        f.seek(fd_lba * SECTOR + off572); f.write(pack572_new)
        f.seek(fd_lba * SECTOR + off573); f.write(pack573_new)
        # hoja READY arcade opcional (mismo offset/tamano; conserva el resto)
        if sheet:
            f.seek(fd_lba * SECTOR + sheet_ent.offset + sheet_off)
            f.write(sheet_comp + b"\0" * (sheet_avail - len(sheet_comp)))
        # logo titulo/menu DDR EXTREME オムニミックス (pack 569[8], mismo offset/tamano)
        omni_title = build_omnimix_title_stream(base)
        if omni_title:
            t_off, t_avail, t_comp = omni_title
            t_ent = base.entry_by_id(569)
            f.seek(fd_lba * SECTOR + t_ent.offset + t_off)
            f.write(t_comp + b"\0" * (t_avail - len(t_comp)))
            print(f"logo DDR EXTREME オムニミックス escrito: {len(t_comp)}/{t_avail} B")
        # fondo compartido Select Style/Difficulty/Music/Course (pack 566[18])
        omni_bg = build_omnimix_bg_stream(base)
        if omni_bg:
            b_off, b_avail, b_comp = omni_bg
            b_ent = base.entry_by_id(566)
            f.seek(fd_lba * SECTOR + b_ent.offset + b_off)
            f.write(b_comp + b"\0" * (b_avail - len(b_comp)))
            print(f"fondo DDR オムニミックス escrito: {len(b_comp)}/{b_avail} B")
        # etiqueta SORT FEET en lugar de PLAYER'S BEST (pack 570[34])
        sort_sheet = build_omnimix_sort_sheet_stream(base)
        if sort_sheet:
            s_off, s_avail, s_comp = sort_sheet
            s_ent = base.entry_by_id(570)
            f.seek(fd_lba * SECTOR + s_ent.offset + s_off)
            f.write(s_comp + b"\0" * (s_avail - len(s_comp)))
            print(f"etiqueta SORT FEET escrita: {len(s_comp)}/{s_avail} B")
        # videos FrameInfo nuevos (desde FILEDATA de MAX2)
        info_m2 = donor_iso_lba["SLPM_652.77"]
        for vid, src_ent, dst_off, sz in video_copy_jobs:
            copy_file_range(info_m2["iso_path"], info_m2["fd_lba"] * SECTOR + src_ent.offset,
                            f, fd_lba * SECTOR + dst_off, sz)
        # BG TCB reales (MAX2: entradas TCB; MAX: stream bg del pack 407)
        for new_idx, key, src_off, dst_off, sz, did in bg_copy_jobs:
            gd = donors[key]
            raw = gd.read_filedata(src_off, sz)
            f.seek(fd_lba * SECTOR + dst_off)
            f.write(raw)
            pad = align_up(sz, SECTOR) - sz
            if pad:
                f.write(b"\0" * pad)
        # SVAGs nuevos (stream desde donantes)
        for new_idx, key, src_off, dst_off, sz, did in svag_copy_jobs:
            info = donor_iso_lba[key]
            copy_file_range(info["iso_path"], info["fd_lba"] * SECTOR + src_off,
                            f, fd_lba * SECTOR + dst_off, sz)

        # SD.BIN nuevo: copiar SD base y anadir previews
        old_sd = base.iso.files["DATA/SOUND/SD.BIN"]
        copy_file_range(str(BASE_ISO), old_sd.lba * SECTOR, f, new_sd_lba * SECTOR,
                        old_sd.size)
        # BGM Nonstop/Challenge: E04T1J8F (SVAG nativo de MAX2 SD.BIN entrada 27)
        # en la entrada 38 de SD.BIN (offset 0x11BE800, antes 1067 sectores).
        sd_m2 = donors["SLPM_652.77"].iso.files["DATA/SOUND/SD.BIN"]
        with open(MAX2_ISO, "rb") as mf:
            mf.seek(sd_m2.lba * SECTOR + 3848192)
            e04_slot = mf.read(606208)
        assert e04_slot[:4] == b"Svag" and len(e04_slot) == 606208
        bgm_off = new_sd_lba * SECTOR + 0x11BE800
        f.seek(bgm_off); f.write(e04_slot)
        f.write(b"\0" * (1067 * SECTOR - len(e04_slot)))
        p = new_sd_lba * SECTOR + old_sd.size
        f.seek(p)
        for slot in sd_new_slots:
            assert len(slot) == SD_PREVIEW_SLOT
            f.write(slot)
        new_sd_size = old_sd.size + len(sd_new_slots) * SD_PREVIEW_SLOT
        # ELF nuevo y SD_CALL.IRX ampliado se colocan al final, despues de
        # SD.BIN, actualizando sus registros de directorio ISO.
        new_elf_lba = new_sd_lba + align_up(new_sd_size, SECTOR) // SECTOR
        f.seek(new_elf_lba * SECTOR)
        f.write(elf)
        new_irx_lba = new_elf_lba + align_up(len(elf), SECTOR) // SECTOR
        f.seek(new_irx_lba * SECTOR)
        f.write(sd_call_new)
        new_total_sectors = new_irx_lba + align_up(len(sd_call_new), SECTOR) // SECTOR

        # registros de directorio
        rec = elf_dir_info
        f.seek(rec["rec_off"]); r = bytearray(f.read(rec["rec_len"]))
        struct.pack_into("<I", r, 2, new_elf_lba)
        struct.pack_into(">I", r, 6, new_elf_lba)
        struct.pack_into("<I", r, 10, len(elf))
        struct.pack_into(">I", r, 14, len(elf))
        f.seek(rec["rec_off"]); f.write(r)
        rec = irx_dir_info
        f.seek(rec["rec_off"]); r = bytearray(f.read(rec["rec_len"]))
        struct.pack_into("<I", r, 2, new_irx_lba)
        struct.pack_into(">I", r, 6, new_irx_lba)
        struct.pack_into("<I", r, 10, len(sd_call_new))
        struct.pack_into(">I", r, 14, len(sd_call_new))
        f.seek(rec["rec_off"]); f.write(r)
        rec = fd_info_base
        f.seek(rec["rec_off"]); r = bytearray(f.read(rec["rec_len"]))
        struct.pack_into("<I", r, 10, new_fd_size)
        struct.pack_into(">I", r, 14, new_fd_size)
        f.seek(rec["rec_off"]); f.write(r)
        rec = sd_info_base
        f.seek(rec["rec_off"]); r = bytearray(f.read(rec["rec_len"]))
        struct.pack_into("<I", r, 2, new_sd_lba)
        struct.pack_into(">I", r, 6, new_sd_lba)
        struct.pack_into("<I", r, 10, new_sd_size)
        struct.pack_into(">I", r, 14, new_sd_size)
        f.seek(rec["rec_off"]); f.write(r)
        # PVD: volume space size
        f.seek(16 * SECTOR + 80)
        f.write(struct.pack("<I", new_total_sectors) + struct.pack(">I", new_total_sectors))
        f.flush()
        f.truncate(new_total_sectors * SECTOR)

    print(f"ISO escrito: {OUT_ISO} ({new_total_sectors} sectores = "
          f"{new_total_sectors * SECTOR / (1024**3):.3f} GiB), "
          f"SD lba {sd_lba}->{new_sd_lba}, size {sd_old_size}->{new_sd_size}, "
          f"ELF lba {elf_info.lba}->{new_elf_lba}, size {len(elf)}")

    # guardar metadatos para validacion / debugging
    build_info = dict(
        meta_va=META_VA, preview_va=PREVIEW_VA, audio_va=AUDIO_VA, bg_va=BG_VA,
        synth_va=SYNTH_VA, ordered_va=ORDERED_VA, status_va=STATUS_VA,
        gentbl_va=GENTBL_VA,
        append_lba=append_lba, append_off=append_off,
        fd_new_size=new_fd_size, new_sd_lba=new_sd_lba, new_sd_size=new_sd_size,
        new_total_sectors=new_total_sectors,
        pack571=layout["pack571"], pack572=layout["pack572"], pack573=layout["pack573"],
        audio_desc=audio_desc, bg_desc=bg_desc,
        preview_base_value=415,
        svag_jobs=[(x[0], x[1], x[3], x[4]) for x in svag_copy_jobs],
        bg_jobs=[(x[0], x[1], x[3], x[4]) for x in bg_copy_jobs],
        video_jobs=[(vid, dst_off, sz) for vid, src_ent, dst_off, sz in video_copy_jobs],
        pack571_extra=[(va, len(data)) for va, data in pack571_extra_segments],
        total_videos=total_videos,
        video_extra_va=VIDEO_EXTRA_VA,
        video_extra_bytes=len(extra_buf),
        frame_tbl_va=new_frame_table_va,
        main_names_va=new_main_table_va,
        ps_names_va=new_ps_table_va,
        ps_total=new_ps_total,
        savedata_patches=[0x1AD670, 0x1ADB00],
    )
    INFO_PATH.write_text(
        json.dumps(build_info, indent=2), encoding="utf-8")
    print(f"elapsed {time.time() - t0:.1f}s")
    for g in donors.values():
        g.close()
    base.close()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest().upper()


def _identify_iso(path: Path, expected: dict) -> tuple[bool, str]:
    """Comprueba que `path` sea la ISO PS2 esperada (por ELF y numero de canciones)."""
    try:
        g = Game(str(path))
    except Exception as exc:  # ISO invalida, no PS2, etc.
        return False, f"no se pudo abrir como ISO PS2 ({exc})"
    try:
        p = g.profile
        if p.elf_name == expected["elf"] and p.song_count == expected["songs"]:
            return True, f"{p.title} ({p.elf_name}, {p.song_count} canciones)"
        return False, (
            f"se esperaba {expected['label']} ({expected['elf']}, "
            f"{expected['songs']} canciones) y se encontro {p.title} "
            f"({p.elf_name}, {p.song_count} canciones)"
        )
    finally:
        try:
            g.close()
        except Exception:
            pass


def _scan_iso_candidates() -> list[Path]:
    dirs = []
    for d in (Path.cwd(), Path.cwd() / "iso", APP_DIR, APP_DIR / "iso"):
        try:
            rd = d.resolve()
        except OSError:
            continue
        if rd not in dirs and rd.is_dir():
            dirs.append(rd)
    out, seen = [], set()
    for d in dirs:
        try:
            entries = sorted(d.iterdir())
        except OSError:
            continue
        for p in entries:
            try:
                if not p.is_file() or p.suffix.lower() not in (".iso", ".bin", ".img"):
                    continue
                if p.stat().st_size < 100 * 1024 * 1024:
                    continue
                rp = p.resolve()
            except OSError:
                continue
            if rp not in seen:
                seen.add(rp)
                out.append(rp)
    return out


def _resolve_inputs(args) -> dict[str, Path]:
    supplied = {
        "extreme": Path(args.extreme).expanduser() if args.extreme else None,
        "max": Path(args.max).expanduser() if args.max else None,
        "max2": Path(args.max2).expanduser() if args.max2 else None,
    }
    paths: dict[str, Path | None] = dict(supplied)

    # 1) Buscar automaticamente las que falten entre las ISOs cercanas.
    missing = [k for k in ("extreme", "max", "max2") if paths[k] is None]
    if missing:
        candidates = _scan_iso_candidates()
        used = {p.resolve() for p in paths.values() if p is not None and p.exists()}
        for key in list(missing):
            exp = EXPECTED_INPUTS[key]
            for cand in candidates:
                if cand in used:
                    continue
                ok, _detail = _identify_iso(cand, exp)
                if ok:
                    paths[key] = cand
                    used.add(cand)
                    missing.remove(key)
                    print(f"  Detectada automaticamente {exp['label']}: {cand}")
                    break

    # 2) Pedir por consola las que sigan faltando.
    for key in ("extreme", "max", "max2"):
        if paths[key] is not None:
            continue
        exp = EXPECTED_INPUTS[key]
        while True:
            try:
                raw = input(
                    f"Ruta de la ISO de {exp['label']} ({exp['elf']}, {exp['songs']} canciones): "
                ).strip().strip('"').strip("'")
            except (EOFError, KeyboardInterrupt):
                raise SystemExit(
                    f"ERROR: faltan ISOs de entrada. Usa --extreme, --max y --max2 "
                    f"(falta {exp['label']})."
                )
            if not raw:
                print("  (ruta vacia; escribe la ruta o pulsa Ctrl+C para cancelar)")
                continue
            p = Path(raw).expanduser()
            if not p.is_file():
                print(f"  No existe el fichero: {p}")
                continue
            ok, detail = _identify_iso(p, exp)
            if ok:
                paths[key] = p
                break
            print(f"  ISO incorrecta: {detail}")

    # 3) Validacion final de las 3 entradas.
    resolved: dict[str, Path] = {}
    for key in ("extreme", "max", "max2"):
        p = paths[key]
        exp = EXPECTED_INPUTS[key]
        if p is None or not p.is_file():
            raise SystemExit(f"ERROR: no se encontro la ISO de {exp['label']}.")
        ok, detail = _identify_iso(p, exp)
        if not ok:
            raise SystemExit(f"ERROR con la ISO de {exp['label']} ({p}): {detail}")
        resolved[key] = p.resolve()
        print(f"  OK {exp['label']}: {resolved[key]} -> {detail}")
    if len(set(resolved.values())) != 3:
        raise SystemExit("ERROR: las 3 ISOs de entrada deben ser ficheros distintos.")
    return resolved


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=(
            "Crea DDR EXTREME OMNIMIX (189 canciones: 111 base + 78 de DDRMAX/DDRMAX2) "
            "a partir de tus propias ISOs de PS2 de DDR EXTREME JP, DDRMAX JP y DDRMAX2 JP."
        ),
        epilog=(
            "Ejemplo:\n"
            "  python build_omnimix.py --extreme \"SLPM_653.58.DDR EXTREME JP.iso\" \\\n"
            "      --max \"SLPM_621.54.DDRMAX JP.iso\" --max2 \"SLPM_652.77.DDRMAX2 JP.iso\" \\\n"
            "      -o \"DDR_EXTREME_OMNIMIX.iso\"\n\n"
            "Si omites rutas, se buscan automaticamente en la carpeta del programa, "
            "en ./iso y en el directorio actual; si no aparecen, se piden por consola."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--extreme", metavar="ISO", help="ISO de DDR EXTREME JP (SLPM_653.58, 111 canciones)")
    ap.add_argument("--max", metavar="ISO", help="ISO de DDRMAX JP (SLPM_621.54, 44 canciones)")
    ap.add_argument("--max2", metavar="ISO", help="ISO de DDRMAX2 JP (SLPM_652.77, 74 canciones)")
    ap.add_argument("-o", "--output", default="DDR_EXTREME_OMNIMIX.iso",
                    help="ruta de la ISO de salida (por defecto: ./DDR_EXTREME_OMNIMIX.iso)")
    ap.add_argument("--elf-only", action="store_true",
                    help="solo genera el ELF parcheado (depuracion; salida .elf)")
    ap.add_argument("--arcade-dir", metavar="DIR", default=None,
                    help="carpeta opcional con ready.png, 'here we go.png', cleared.png, "
                         "failed.png para la hoja arcade (si se omite se busca en "
                         "assets/arcade/ y se conserva la hoja original si no existe)")
    ap.add_argument("--debug", action="store_true", help="mostrar traza completa si hay error")
    return ap


def run_cli(args) -> int:
    global BASE_ISO, MAX_ISO, MAX2_ISO, OUT_ISO, INFO_PATH, ELF_ONLY, ARCADE_DIR

    print("== DDR EXTREME OMNIMIX 189 - creador de ISO ==")
    print("Se necesitan tus propias copias legales de las 3 ISOs de PS2:")
    print("  - DDR EXTREME JP (SLPM_653.58)")
    print("  - DDRMAX JP (SLPM_621.54)")
    print("  - DDRMAX2 JP (SLPM_652.77)\n")
    inputs = _resolve_inputs(args)

    output = Path(args.output).expanduser()
    if not output.is_absolute():
        output = Path.cwd() / output
    output = output.resolve()
    if not args.elf_only and output.suffix.lower() == "":
        output = output.with_suffix(".iso")
    if output in inputs.values():
        raise SystemExit("ERROR: la salida no puede ser uno de los ficheros de entrada.")
    if output.exists() and output.is_dir():
        raise SystemExit(f"ERROR: la salida es una carpeta: {output}")

    ELF_ONLY = bool(args.elf_only)
    BASE_ISO, MAX_ISO, MAX2_ISO = inputs["extreme"], inputs["max"], inputs["max2"]
    ARCADE_DIR = None if ELF_ONLY else resolve_arcade_dir(args.arcade_dir)
    output.parent.mkdir(parents=True, exist_ok=True)
    INFO_PATH = output.parent / (output.name + ".build-info.json")

    if ELF_ONLY:
        OUT_ISO = output
    else:
        need = inputs["extreme"].stat().st_size + 600 * 1024 * 1024
        free = shutil.disk_usage(str(output.parent)).free
        if free < need:
            raise SystemExit(
                f"ERROR: falta espacio libre en {output.parent}: hay {free / 1e9:.2f} GB "
                f"y se necesitan al menos {need / 1e9:.2f} GB."
            )
        OUT_ISO = output.with_name(output.name + ".part")
        if OUT_ISO.exists():
            OUT_ISO.unlink()

    final_output = output
    try:
        main()
    except Exception as exc:
        if not ELF_ONLY and OUT_ISO is not None and OUT_ISO.exists():
            try:
                OUT_ISO.unlink()
            except OSError:
                pass
        if args.debug:
            raise
        print(f"\nERROR: {exc}")
        if not ELF_ONLY:
            print("No se ha reemplazado ninguna ISO de salida anterior.")
        return 1

    if not ELF_ONLY:
        if not OUT_ISO.exists() or OUT_ISO.stat().st_size == 0:
            print("ERROR: el build termino pero no se genero la ISO.")
            return 1
        os.replace(OUT_ISO, final_output)

    size = final_output.stat().st_size
    print("\n=== COMPLETADO ===")
    print(f"Archivo: {final_output}")
    print(f"Tamano:  {size} bytes ({size / (1024 ** 3):.3f} GiB)")
    print(f"SHA-256: {_sha256(final_output)}")
    print(f"Info:    {INFO_PATH}")
    if not ELF_ONLY:
        print("\nListo. Copia la ISO a tu metodo habitual (HDD/OPL/MMCE, PCSX2 o grabacion).")
    return 0


if __name__ == "__main__":
    parser = build_parser()
    parsed = parser.parse_args()
    try:
        rc = run_cli(parsed)
    except SystemExit:
        raise
    except KeyboardInterrupt:
        print("\nCancelado por el usuario.")
        rc = 130
    sys.exit(rc)
