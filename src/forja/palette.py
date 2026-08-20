"""Re-drawing a palette PNG's index map so deflate can see its shapes.

pngquant picks each pixel's palette entry by colour alone, so two entries a
hair apart tile a flat panel with noise — invisible to any judge, poison to
LZ77. TinyPNG's whole remaining edge on UI screenshots lived there: at the
same 204 colours its index map cost 28% fewer bytes than pngquant's while the
judges called the pictures the same. This module takes the map back: after
quantisation, a pixel may adopt its left or top neighbour's palette entry —
lengthening the runs and matches deflate feeds on — under three conditions,
each doing one job:

  * the neighbour's entry must suit the original pixel about as well as the
    entry being replaced (within `rel`, the lane's knob) — so the swap costs
    at most the noise the quantiser already accepted;
  * it must suit it in absolute terms too (within `24*rel`) — the relative
    test alone let anti-aliased line art swap "equally bad but different",
    erasing edges: measured q 48.3 on a comic, −14.0 on soft alpha edges,
    both healthy again under the cap (95.5 / 87.9);
  * the original must be locally flat there (3×3 luma range ≤ 6) — smoothing
    a gradient turns its dither into diagonal terraces; gating on flatness
    kept butteraugli within 0.02 of the unsmoothed base (0.899 → 0.916)
    where the ungated pass paid 0.71.

Measured on the 437-pair corpus's two lost PNGs and three spot checks
(2026-08-20, pngquant 4.0.3 host build, oxipng 10.1.1, judged by the native
ssimulacra2 and butteraugli_main binaries against the originals; probe
scripts smooth2.py/smooth3.py/smooth4.py of that session's log):

  ui_screenshot_dark_ubuntu (1920×1080): reference compressor 242,038 B at
  q 87.48; base pngquant 256c dithered 319,403 B at 88.43; rel=4 142,014 B
  at 88.20; rel=6 91,932 B at 88.00 — both smaller *and* better than the
  reference, at butteraugli 0.910/0.916 against its 0.775.
  chart_flat_color_thin_lines: every rung smaller and better (469 KB/85.3
  vs 499 KB/83.1, butteraugli 0.32 vs 0.46).
  astro_nebula_smooth_dark_falloff: rel=6 1,405,560 B/70.2 vs 1,445,247/64.6.
  comic_strip (pngquant reproduces it exactly): every smoothed rung bigger
  and worse than the exact base — the walk discards them, nothing shipped.
  alpha_soft_antialiased_edges: within ±0.5% of the base — inert, safe.

The raster work is numpy; every decode is ImageMagick's, the same decoder
the rest of the pipeline trusts, streamed as raw RGBA so no second image
library gets an opinion. The PNG written here is deliberately artless —
filter 0, zlib 6 — because oxipng immediately re-optimises it.
"""

from __future__ import annotations

import struct
import subprocess
import zlib
from pathlib import Path

import numpy as np

#: The map may only change where the original is locally flat: 3×3 luma range
#: at or under this. Measured beside 2 on the ubuntu screenshot — 6 was
#: smaller and better (143,565/88.13 vs 146,448/88.08 at gate 2) — and both
#: held butteraugli within 0.02 of the unsmoothed base.
GATE = 6

#: Absolute error ceiling as a multiple of the knob: a neighbour's entry is
#: never adopted beyond `CAP × rel`, however bad the current one is. This is
#: the edge-preservation half of the algorithm; see the module docstring.
CAP = 24

#: Snap passes. Two covers the reach the measurements were taken at; more
#: moved nothing on the probe files.
PASSES = 2


def magick_rgba(png: Path, size: tuple[int, int]) -> np.ndarray | None:
    """A PNG's pixels as an (H, W, 4) uint8 array, decoded by ImageMagick.

    Raw RGBA over a pipe: the one trusted decoder, no intermediate file, and
    nothing for a second imaging library to reinterpret.
    """
    w, h = size
    try:
        r = subprocess.run(
            ["magick", str(png), "-quiet", "-depth", "8", "RGBA:-"],
            capture_output=True, timeout=900)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or len(r.stdout) != w * h * 4:
        return None
    return np.frombuffer(r.stdout, np.uint8).reshape(h, w, 4)


def ihdr(data: bytes) -> tuple[int, int, int, int] | None:
    """(width, height, bit depth, colour type), or None when it is not a PNG."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    w, h = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return w, h, data[24], data[25]


def _plte(data: bytes) -> tuple[np.ndarray, np.ndarray] | None:
    """A palette PNG's PLTE and tRNS as (K, 3) and (K,) int16 arrays."""
    rgb = alpha = None
    i = 8
    while i + 8 <= len(data):
        length = int.from_bytes(data[i : i + 4], "big")
        kind = data[i + 4 : i + 8]
        if kind == b"PLTE":
            rgb = np.frombuffer(data[i + 8 : i + 8 + length], np.uint8)
            rgb = rgb.reshape(-1, 3).astype(np.int16)
        elif kind == b"tRNS" and rgb is not None:
            alpha = np.full(rgb.shape[0], 255, np.int16)
            t = np.frombuffer(data[i + 8 : i + 8 + length], np.uint8)
            alpha[: len(t)] = t
        elif kind == b"IDAT":
            break
        i += 12 + length
    if rgb is None:
        return None
    if alpha is None:
        alpha = np.full(rgb.shape[0], 255, np.int16)
    return rgb, alpha


def read(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """A palette PNG as (index map, palette RGB, palette alpha), or None.

    The index map is rebuilt from ImageMagick's decode of the file rather
    than by unfiltering IDAT here: one decoder for everything. Every pixel
    must match a palette entry exactly — palette decode is lossless, so a
    miss means the file is not what it claims and the caller walks away.
    Duplicate palette entries collapse onto their first occurrence, which
    renders identically by construction.
    """
    data = path.read_bytes()
    head = ihdr(data)
    if head is None or head[3] != 3:
        return None
    w, h = head[0], head[1]
    parsed = _plte(data)
    if parsed is None:
        return None
    rgb, alpha = parsed
    raster = magick_rgba(path, (w, h))
    if raster is None:
        return None
    packed_pal = ((rgb[:, 0].astype(np.uint32) << 24)
                  | (rgb[:, 1].astype(np.uint32) << 16)
                  | (rgb[:, 2].astype(np.uint32) << 8)
                  | alpha.astype(np.uint32))
    packed_px = ((raster[:, :, 0].astype(np.uint32) << 24)
                 | (raster[:, :, 1].astype(np.uint32) << 16)
                 | (raster[:, :, 2].astype(np.uint32) << 8)
                 | raster[:, :, 3].astype(np.uint32))
    order = np.argsort(packed_pal, kind="stable")
    at = np.searchsorted(packed_pal[order], packed_px)
    at = np.minimum(at, len(order) - 1)
    index = order[at].astype(np.uint8)
    if not (packed_pal[index] == packed_px).all():
        return None
    return index, rgb, alpha


def write(index: np.ndarray, rgb: np.ndarray, alpha: np.ndarray,
          out: Path) -> None:
    """The map back on disk as a minimal palette PNG, for oxipng to re-pack."""
    h, w = index.shape

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (len(payload).to_bytes(4, "big") + kind + payload
                + zlib.crc32(kind + payload).to_bytes(4, "big"))

    rows = index.astype(np.uint8, copy=False)
    raw = b"".join(b"\x00" + rows[y].tobytes() for y in range(h))
    parts = [b"\x89PNG\r\n\x1a\n",
             chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 3, 0, 0, 0)),
             chunk(b"PLTE", np.clip(rgb, 0, 255).astype(np.uint8).tobytes())]
    if (alpha != 255).any():
        last = int(np.max(np.nonzero(alpha != 255)[0])) + 1
        parts.append(chunk(b"tRNS",
                           np.clip(alpha[:last], 0, 255).astype(np.uint8).tobytes()))
    parts += [chunk(b"IDAT", zlib.compress(raw, 6)), chunk(b"IEND", b"")]
    out.write_bytes(b"".join(parts))


def _distance(rgb: np.ndarray, a: np.ndarray, pal: np.ndarray,
              pala: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """Weighted squared distance from original pixels to their entries.

    Luma-shaped channel weights (2, 4, 1) with alpha counted heavily: the
    units every threshold in this module is measured in.
    """
    d = rgb - pal[idx]
    e = ((d[..., 0].astype(np.int64) ** 2) * 2
         + (d[..., 1].astype(np.int64) ** 2) * 4
         + (d[..., 2].astype(np.int64) ** 2))
    return e + ((a - pala[idx]).astype(np.int64) ** 2) * 8


def _flat(reference: np.ndarray) -> np.ndarray:
    """Where the original is locally flat: 3×3 luma range at or under GATE."""
    r = reference.astype(np.int32)
    luma = (r[:, :, 0] * 299 + r[:, :, 1] * 587 + r[:, :, 2] * 114) // 1000
    lo = hi = luma
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy == 0 and dx == 0:
                continue
            shifted = np.roll(np.roll(luma, dy, 0), dx, 1)
            lo, hi = np.minimum(lo, shifted), np.maximum(hi, shifted)
    return (hi - lo) <= GATE


def smooth(index: np.ndarray, rgb: np.ndarray, alpha: np.ndarray,
           reference: np.ndarray, rel: int) -> np.ndarray:
    """The index map with its runs lengthened, under the three guards."""
    orig_rgb = reference[:, :, :3].astype(np.int16)
    orig_a = reference[:, :, 3].astype(np.int16)
    allow = _flat(reference)
    out = index.copy()
    err = _distance(orig_rgb, orig_a, rgb, alpha, out)
    cap = CAP * rel
    h, w = out.shape
    for _ in range(PASSES):
        for x in range(1, w):
            cand = out[:, x - 1]
            e = _distance(orig_rgb[:, x], orig_a[:, x], rgb, alpha, cand)
            take = (allow[:, x] & (cand != out[:, x])
                    & (e <= err[:, x] + rel) & (e <= cap))
            if take.any():
                out[take, x] = cand[take]
                err[take, x] = e[take]
        for y in range(1, h):
            cand = out[y - 1, :]
            e = _distance(orig_rgb[y], orig_a[y], rgb, alpha, cand)
            take = (allow[y, :] & (cand != out[y, :])
                    & (e <= err[y, :] + rel) & (e <= cap))
            if take.any():
                out[y, take] = cand[take]
                err[y, take] = e[take]
    return out
