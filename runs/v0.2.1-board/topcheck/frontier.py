"""Does smoothing the index map at matched colour counts move the PNG frontier?

`png/palette/flat` walks the whole COLOURS ladder; `png/palette/smooth` is
pinned to 256. If a smoothed rung is smaller than the flat rung of the same
colour count at comparable quality, the frontier moves down-right and the
floor picks a better point on its own — no aim rule anywhere.

Measurement only. Nothing here ships.
"""
import shutil, subprocess, sys, tempfile
from pathlib import Path
import numpy as np
from forja import codecs, metric, palette, source

COLOURS = (32, 64, 128, 256)
REL = 6
CASES = [
    "png/infographic_awhi_selfie_infographic_general.png",
    "png/map_topographic_topographic_map_of_liangzhu_site.png",
    "png/elevation_dem_dem_baikal_lake.png",
    "png/astro_starfield_sparse_bright_points.png",
    "png/game_screenshot_prune_video_game_screenshot_2.png",
    "png/science_heatmap_bike_share_trip_map_june2024_3600x2300.png",
]
SHIPPED = {  # what the board run emitted, and what the rival did
    "infographic_awhi": (343512, 76.14, 1198063, 85.08),
    "map_topographic_topographic_map_of_liangzhu": (763073, 76.18, 1559285, 89.70),
    "elevation_dem_dem_baikal": (1214857, 76.05, 1884632, 87.18),
    "astro_starfield_sparse": (1080303, 75.16, 1572155, 84.36),
    "game_screenshot_prune": (1246183, 75.30, 1946052, 83.69),
    "science_heatmap_bike": (1051925, 75.04, 1631609, 83.88),
}


def quant(src, colours, out, dither):
    cmd = ["pngquant", f"--floyd={dither}" if dither else "--nofs", "--speed", "1",
           "--strip", "--force", "--output", str(out), str(colours), "--",
           str(src.reference)]
    return subprocess.run(cmd, capture_output=True, timeout=900).returncode in (0, 98, 99)


for name in CASES:
    d, base = name.split("/", 1)
    work = Path(tempfile.mkdtemp(prefix="front-"))
    try:
        src = source.load(Path("/corpus/original") / d / base, work / "src")
        key = next(k for k in SHIPPED if k in name)
        was_b, was_q, tb, tq = SHIPPED[key]
        print(f"\n=== {base[:60]}")
        print(f"  shipped {was_b:9d}@{was_q:6.2f}   tinify {tb:9d}@{tq:6.2f}")
        raster = None
        for c in COLOURS:
            row = []
            for tag, dither, smoothed in (("flat", 0, False), ("smooth", 1.0, True)):
                out = work / f"{tag}-{c}.png"
                if not quant(src, c, out, dither):
                    row.append(f"{tag}: quantiser failed"); continue
                if smoothed:
                    got = palette.read(out)
                    if got is None:
                        row.append(f"{tag}: not paletted"); continue
                    index, rgb, alpha = got
                    if raster is None:
                        raster = palette.magick_rgba(
                            src.reference, (index.shape[1], index.shape[0]))
                    if raster is None:
                        row.append(f"{tag}: no raster"); continue
                    palette.write(palette.smooth(index, rgb, alpha, raster, REL),
                                  rgb, alpha, out)
                codecs._oxipng(out)
                codecs.png_restore_colour(out, src)
                b = out.stat().st_size
                try:
                    q = metric.quality(src.display, out, "png", work, tag=f"{tag}{c}")
                except metric.MetricError as e:
                    row.append(f"{tag}: unjudged"); continue
                row.append(f"{tag:6s} {b:9d}@{q:6.2f}"
                           + ("  <= clears 75 and beats them" if b <= tb and q >= tq else ""))
            print(f"  {c:4d} colours   " + "   |   ".join(row))
    finally:
        shutil.rmtree(work, ignore_errors=True)
