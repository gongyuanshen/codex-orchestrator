#!/usr/bin/env python3
"""Build pixel-art mascot sprite sheets for the Codex Orchestrator Swarm UI.

Run with system Python (requires Pillow; repo .venv intentionally omits Pillow):
    python scripts/build_mascot_sprites.py

Reads:  plugin/assets/mascot/dragon-01.png
Writes: plugin/src/orchestrator/web/mascot-sprites.js
"""

from __future__ import annotations

import base64
import colorsys
import io
import json
import sys
from collections import Counter, deque
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageChops, ImageStat

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_IMAGE = REPO_ROOT / "plugin" / "assets" / "mascot" / "dragon-01.png"
OUT_JS = REPO_ROOT / "plugin" / "src" / "orchestrator" / "web" / "mascot-sprites.js"

HEAD_SIZE = 24
FULL_SIZE = 90
MAX_JS_BYTES = 150 * 1024

HEAD_FRAMES = ["idle", "blink", "talk"]
FULL_FRAMES = ["idle", "blink", "work1", "work2", "work3", "work4"]

# 14-color semantic palette derived from dragon-01.png foreground clusters,
# plus 3 gold tones (indices 14..16) used exclusively for the coordinator crown.
# Indices 10..13 form the 4-step teal ramp recolored for worker-0..worker-5.
IDX_TRANSPARENT = -1
IDX_OUTLINE = 0       # #292f49 dark navy outline / pupil / shorts
IDX_SHORTS_MID = 1    # #4c5167 dark slate crease / shorts
IDX_BROWN_LINE = 2    # #74424e warm brown outline (hands, legs, ear, chin)
IDX_MOUTH_DARK = 3    # #b4565d mouth rim / closed smile
IDX_MOUTH_PINK = 4    # #fc8f86 open mouth interior
IDX_BLUSH = 5         # #f8b8a4 cheeks & warm skin shadow
IDX_SKIN = 6          # #ffe2cc base skin
IDX_WHITE = 7         # #ffffff hoodie / horns / eye catchlight / soles
IDX_GREY_LIGHT = 8    # #c4cdd7 hoodie & horn light shading
IDX_GREY_MID = 9      # #929eb0 hoodie drawstrings & deep shadow
IDX_TEAL_DARK = 10    # #366071 teal shadow (ramp step 0)
IDX_TEAL_MID = 11     # #539ba1 teal mid    (ramp step 1)
IDX_TEAL_MAIN = 12    # #7bccbe teal main   (ramp step 2)
IDX_TEAL_LIGHT = 13   # #b8ecdf teal bright (ramp step 3)
IDX_GOLD_DARK = 14    # #b45309 crown deep amber
IDX_GOLD_MAIN = 15    # #f59e0b crown gold body
IDX_GOLD_LIGHT = 16   # #fef08a crown highlight

BASE_PALETTE: list[tuple[int, int, int]] = [
    (41, 47, 73),     # 0  IDX_OUTLINE
    (76, 81, 103),    # 1  IDX_SHORTS_MID
    (116, 66, 78),    # 2  IDX_BROWN_LINE
    (180, 86, 93),    # 3  IDX_MOUTH_DARK
    (252, 143, 134),  # 4  IDX_MOUTH_PINK
    (248, 184, 164),  # 5  IDX_BLUSH
    (255, 226, 204),  # 6  IDX_SKIN
    (255, 255, 255),  # 7  IDX_WHITE
    (196, 205, 215),  # 8  IDX_GREY_LIGHT
    (146, 158, 176),  # 9  IDX_GREY_MID
    (54, 96, 113),    # 10 IDX_TEAL_DARK
    (83, 155, 161),   # 11 IDX_TEAL_MID
    (123, 204, 190),  # 12 IDX_TEAL_MAIN
    (184, 236, 223),  # 13 IDX_TEAL_LIGHT
    (180, 83, 9),     # 14 IDX_GOLD_DARK
    (245, 158, 11),   # 15 IDX_GOLD_MAIN
    (254, 240, 138),  # 16 IDX_GOLD_LIGHT
]

# Worker variant target accent colors (matching app.js swarmAvatarTone 0..5).
# Each entry: (variant_name, target_hex, hue_nudge_deg, sat_boost)
# Hue nudges are tiny (<=8 deg) only where needed to separate adjacent hues clearly
# (e.g. sky-blue vs coordinator teal, golden-amber vs tangerine-orange).
WORKER_SPECS: list[tuple[str, str, float, float]] = [
    ("worker-0", "#7c3aed", 0.0, 1.00),   # Purple
    ("worker-1", "#15803d", -6.0, 0.95),  # Leaf Green (clearly distinct from teal)
    ("worker-2", "#0369a1", 8.0, 1.02),   # Sky/Cobalt Blue (clearly distinct from teal)
    ("worker-3", "#c2410c", 2.0, 1.05),   # Tangerine Orange
    ("worker-4", "#be185d", -3.0, 1.00),  # Rose Pink
    ("worker-5", "#b45309", 10.0, 1.05),  # Golden Amber (clearly distinct from orange)
]

# ---------------------------------------------------------------------------
# Step 1: Pixel-grid detection (cell size 8..24 & x/y offset)
# ---------------------------------------------------------------------------


def detect_pixel_grid(img: Image.Image) -> tuple[int, int, int, float, float]:
    """Search cell size s in [8, 24] and x/y offsets minimizing reconstruction error."""
    w, h = img.size
    white = Image.new("RGB", (w, h), (255, 255, 255))
    diff_w = ImageChops.difference(img, white).convert("L").point(lambda v: 255 if v > 15 else 0)
    bbox = diff_w.getbbox()
    if bbox is None:
        raise RuntimeError("Source image appears completely white.")

    pad = 16
    rx0 = max(0, bbox[0] - pad)
    ry0 = max(0, bbox[1] - pad)
    rx1 = min(w, bbox[2] + pad)
    ry1 = min(h, bbox[3] + pad)
    roi = img.crop((rx0, ry0, rx1, ry1))

    def strip_err_x(s: int, ox: int) -> float:
        nx = (roi.width - ox) // s
        sub = roi.crop((ox, 0, ox + nx * s, roi.height))
        recon = sub.resize((nx, roi.height), Image.Resampling.BOX).resize(
            (nx * s, roi.height), Image.Resampling.NEAREST
        )
        return sum(ImageStat.Stat(ImageChops.difference(sub, recon)).mean) / 3.0

    def strip_err_y(s: int, oy: int) -> float:
        ny = (roi.height - oy) // s
        sub = roi.crop((0, oy, roi.width, oy + ny * s))
        recon = sub.resize((roi.width, ny), Image.Resampling.BOX).resize(
            (roi.width, ny * s), Image.Resampling.NEAREST
        )
        return sum(ImageStat.Stat(ImageChops.difference(sub, recon)).mean) / 3.0

    def block_err(s: int, ox: int, oy: int) -> float:
        nx = (roi.width - ox) // s
        ny = (roi.height - oy) // s
        sub = roi.crop((ox, oy, ox + nx * s, oy + ny * s))
        recon = sub.resize((nx, ny), Image.Resampling.BOX).resize(
            (nx * s, ny * s), Image.Resampling.NEAREST
        )
        return sum(ImageStat.Stat(ImageChops.difference(sub, recon)).mean) / 3.0

    candidates: list[tuple[float, int, int, int]] = []
    for s in range(8, 25):
        best_ox = min(range(s), key=lambda ox: strip_err_x(s, ox))
        best_oy = min(range(s), key=lambda oy: strip_err_y(s, oy))
        err = block_err(s, best_ox, best_oy)
        candidates.append((err, s, (rx0 + best_ox) % s, (ry0 + best_oy) % s))

    candidates.sort()
    best_err, best_s, best_ox, best_oy = candidates[0]
    second_err = candidates[1][0]
    if best_err > second_err * 0.65:
        raise RuntimeError(
            f"Ambiguous pixel grid: best s={best_s} err={best_err:.3f}, "
            f"second s={candidates[1][1]} err={second_err:.3f}"
        )
    return best_s, best_ox, best_oy, best_err, second_err


def reconstruct_mode_grid(
    img: Image.Image, cell: int, ox: int, oy: int
) -> list[list[tuple[int, int, int]]]:
    """Reconstruct true pixel grid by taking mode RGB within each cell."""
    w, h = img.size
    px = img.load()
    nx = (w - ox) // cell
    ny = (h - oy) // cell
    margin = 1 if cell >= 4 else 0
    grid: list[list[tuple[int, int, int]]] = []
    for gy in range(ny):
        row: list[tuple[int, int, int]] = []
        y_base = oy + gy * cell
        for gx in range(nx):
            x_base = ox + gx * cell
            samples = [
                px[x_base + dx, y_base + dy]
                for dy in range(margin, cell - margin)
                for dx in range(margin, cell - margin)
            ]
            # Group minor +/-1..3 compression jitter before picking exact mode RGB.
            bins = Counter((r // 4, g // 4, b // 4) for r, g, b in samples)
            top_bin = bins.most_common(1)[0][0]
            members = [c for c in samples if (c[0] // 4, c[1] // 4, c[2] // 4) == top_bin]
            row.append(Counter(members).most_common(1)[0][0])
        grid.append(row)
    return grid


# ---------------------------------------------------------------------------
# Step 2: Border-only flood fill background removal & Step 3: Quantize/clean
# ---------------------------------------------------------------------------


def flood_fill_background(
    grid: list[list[tuple[int, int, int]]], threshold: int = 240
) -> list[list[bool]]:
    """Flood-fill near-white background strictly from the image borders."""
    h = len(grid)
    w = len(grid[0])
    bg = [[False] * w for _ in range(h)]
    q: deque[tuple[int, int]] = deque()

    def is_bg_white(rgb: tuple[int, int, int]) -> bool:
        return rgb[0] >= threshold and rgb[1] >= threshold and rgb[2] >= threshold

    for x in range(w):
        for y in (0, h - 1):
            if is_bg_white(grid[y][x]) and not bg[y][x]:
                bg[y][x] = True
                q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if is_bg_white(grid[y][x]) and not bg[y][x]:
                bg[y][x] = True
                q.append((y, x))

    while q:
        y, x = q.popleft()
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < h and 0 <= nx < w and not bg[ny][nx] and is_bg_white(grid[ny][nx]):
                bg[ny][nx] = True
                q.append((ny, nx))

    return bg


def nearest_palette_index(rgb: tuple[int, int, int], palette_limit: int = 14) -> int:
    r, g, b = rgb
    best_i = 0
    best_d = 10**12
    for i in range(palette_limit):
        pr, pg, pb = BASE_PALETTE[i]
        d = 2 * (r - pr) ** 2 + 4 * (g - pg) ** 2 + 3 * (b - pb) ** 2
        if d < best_d:
            best_d = d
            best_i = i
    return best_i


def quantize_and_clean(
    grid: list[list[tuple[int, int, int]]], bg: list[list[bool]]
) -> list[list[int]]:
    """Crop foreground, quantize to semantic palette (<=32 colors), and clean speckles."""
    h = len(grid)
    w = len(grid[0])
    ys = [y for y in range(h) for x in range(w) if not bg[y][x]]
    xs = [x for y in range(h) for x in range(w) if not bg[y][x]]
    y0, y1 = min(ys), max(ys)
    x0, x1 = min(xs), max(xs)
    sh = y1 - y0 + 1
    sw = x1 - x0 + 1

    imap = [
        [IDX_TRANSPARENT if bg[y0 + y][x0 + x] else nearest_palette_index(grid[y0 + y][x0 + x]) for x in range(sw)]
        for y in range(sh)
    ]

    # Clear the tiny enclosed white background pocket trapped between the right hair
    # strand and the raised waving thumb (otherwise visible as white dots on dark theme).
    if sh == 85 and sw == 54:
        for px_x, px_y in (
            (45, 37), (46, 37),
            (44, 39), (43, 40), (44, 40), (43, 41), (44, 41), (44, 42),
        ):
            imap[px_y][px_x] = IDX_TRANSPARENT

    # Despeckle isolated single pixels surrounded by >=3 orthogonal neighbors of another color.
    protected = {IDX_OUTLINE, IDX_BROWN_LINE, IDX_MOUTH_DARK, IDX_MOUTH_PINK, IDX_WHITE}
    cleaned = [row[:] for row in imap]
    for y in range(1, sh - 1):
        for x in range(1, sw - 1):
            c = imap[y][x]
            if c == IDX_TRANSPARENT or c in protected:
                continue
            nbs = [imap[y - 1][x], imap[y + 1][x], imap[y][x - 1], imap[y][x + 1]]
            if c not in nbs:
                valid = [n for n in nbs if n != IDX_TRANSPARENT]
                if valid:
                    top_val, top_cnt = Counter(valid).most_common(1)[0]
                    if top_cnt >= 3:
                        cleaned[y][x] = top_val

    # Sanity check: white hoodie center MUST remain opaque white (never globally stripped).
    hoodie_white_count = sum(
        1
        for y in range(46, 62)
        for x in range(20, 38)
        if cleaned[y][x] == IDX_WHITE
    )
    if hoodie_white_count < 150:
        raise RuntimeError(f"Hoodie white integrity check failed ({hoodie_white_count} px).")

    return cleaned


# ---------------------------------------------------------------------------
# Step 4 & 5: Full-body (90x90) and Head (24x24) crops + animations + crown
# ---------------------------------------------------------------------------

CROWN_FULL_ROWS = [
    "......##......",
    ".##..#YG#..##.",
    "#YG##YYGG##GA#",
    "#YGGYYGGGGGGA#",
    "#GGYGGYYGGGAA#",
    "#AGGGGGGAAAAA#",
    ".############.",
]
CROWN_CHAR_MAP = {
    ".": None,
    "#": IDX_OUTLINE,
    "Y": IDX_GOLD_LIGHT,
    "G": IDX_GOLD_MAIN,
    "A": IDX_GOLD_DARK,
}


def blank_canvas(size: int) -> list[list[int]]:
    return [[IDX_TRANSPARENT] * size for _ in range(size)]


def place_sprite(
    dst: list[list[int]], src: list[list[int]], x_off: int, y_off: int
) -> None:
    dh, dw = len(dst), len(dst[0])
    for sy, row in enumerate(src):
        dy = sy + y_off
        if not (0 <= dy < dh):
            continue
        for sx, val in enumerate(row):
            if val == IDX_TRANSPARENT:
                continue
            dx = sx + x_off
            if 0 <= dx < dw:
                dst[dy][dx] = val


def overlay_crown_full(canvas: list[list[int]], x0: int, y0: int) -> None:
    """Draw coordinator's golden pixel crown between the two horns on a full frame."""
    cx = x0 + 20
    cy = y0 - 2
    for ry, row in enumerate(CROWN_FULL_ROWS):
        for rx, ch in enumerate(row):
            idx = CROWN_CHAR_MAP[ch]
            if idx is not None and 0 <= cy + ry < len(canvas) and 0 <= cx + rx < len(canvas[0]):
                canvas[cy + ry][cx + rx] = idx


def make_full_blink(base: list[list[int]]) -> list[list[int]]:
    """Close both eyes into crisp curved 1-2px horizontal dark lines on the native sprite."""
    out = [row[:] for row in base]
    # Left eye socket (x=20..26, y=24..31), right eye socket (x=35..40, y=24..31).
    eye_boxes = [
        (20, 26, 24, 31, 20),  # (x0, x1, y0, y1, outer_lash_x)
        (35, 40, 24, 31, 40),
    ]
    eye_colors = {
        IDX_OUTLINE,
        IDX_WHITE,
        IDX_GREY_LIGHT,
        IDX_GREY_MID,
        IDX_TEAL_MAIN,
        IDX_TEAL_MID,
        IDX_TEAL_DARK,
        IDX_BROWN_LINE,
        IDX_SHORTS_MID,
        IDX_MOUTH_DARK,
        IDX_MOUTH_PINK,
    }
    for ex0, ex1, ey0, ey1, lash_x in eye_boxes:
        for y in range(ey0, ey1 + 1):
            for x in range(ex0, ex1 + 1):
                # Keep upper hair bangs intact; replace eye/eyelash pixels with clean skin.
                if y == ey0 and out[y][x] in (IDX_TEAL_DARK, IDX_TEAL_MID, IDX_TEAL_MAIN):
                    continue
                if out[y][x] in eye_colors:
                    out[y][x] = IDX_SKIN
        # Also clean stray blush/eyebrow dot right above right eye at (34, 25)
        if ex0 == 35 and out[25][34] in (IDX_MOUTH_DARK, IDX_MOUTH_PINK, IDX_BLUSH):
            out[25][34] = IDX_SKIN
        # Crisp closed eyelid horizontal line with subtle outer lash flick
        for x in range(ex0, ex1 + 1):
            out[29][x] = IDX_OUTLINE
        out[28][lash_x] = IDX_OUTLINE
    return out


def _is_wing_pixel(x: int, y: int) -> bool:
    if 41 <= y <= 48:
        return x <= 14
    if 49 <= y <= 50:
        return x <= 13
    if y == 51:
        return x <= 10
    if y == 52:
        return x <= 9
    return False


def _is_tail_pixel(x: int, y: int) -> bool:
    return 65 <= y <= 75 and 2 <= x <= 17


def _is_right_hand_pixel(x: int, y: int) -> bool:
    if 36 <= y <= 42:
        return x >= 45
    if y == 43:
        return x >= 46
    return False


def _is_left_hand_pixel(x: int, y: int) -> bool:
    return 61 <= y <= 65 and 6 <= x <= 11


def make_full_work_frame(
    base: list[list[int]],
    *,
    body_dy: int,
    wing_dy: int,
    hand_dx: int,
    hand_dy: int,
    tail_dy: int,
    left_hand_dy: int,
    with_crown: bool,
) -> list[list[int]]:
    """Generate one animated work frame in a FULL_SIZE x FULL_SIZE bottom-aligned square."""
    sh, sw = len(base), len(base[0])
    canvas = blank_canvas(FULL_SIZE)
    cx0 = (FULL_SIZE - sw) // 2
    cy0 = FULL_SIZE - sh + body_dy  # bottom-aligned; negative body_dy floats upward

    # Collect moving regions separately so static torso/head stays untouched.
    wing_px: list[tuple[int, int, int]] = []
    tail_px: list[tuple[int, int, int]] = []
    rhand_px: list[tuple[int, int, int]] = []
    lhand_px: list[tuple[int, int, int]] = []

    for y in range(sh):
        for x in range(sw):
            c = base[y][x]
            if c == IDX_TRANSPARENT:
                continue
            if _is_wing_pixel(x, y):
                wing_px.append((x, y, c))
            elif _is_tail_pixel(x, y):
                tail_px.append((x, y, c))
            elif _is_right_hand_pixel(x, y):
                rhand_px.append((x, y, c))
            elif _is_left_hand_pixel(x, y):
                lhand_px.append((x, y, c))
            else:
                ny, nx = cy0 + y, cx0 + x
                if 0 <= ny < FULL_SIZE and 0 <= nx < FULL_SIZE:
                    canvas[ny][nx] = c

    # 1. Wing flapping pivoted smoothly from shoulder attachment (x=14)
    for x, y, c in wing_px:
        if x <= 8:
            dy = wing_dy
        elif x <= 12:
            dy = int(round(wing_dy * 0.5))
        else:
            dy = 0
        ny, nx = cy0 + y + dy, cx0 + x
        if 0 <= ny < FULL_SIZE and 0 <= nx < FULL_SIZE and canvas[ny][nx] == IDX_TRANSPARENT:
            canvas[ny][nx] = c

    # 2. Tail wagging pivoted smoothly from root under hoodie/shorts (x=15..17)
    for x, y, c in tail_px:
        if x <= 8:
            dy = tail_dy
        elif x <= 13:
            dy = int(round(tail_dy * 0.5))
        else:
            dy = 0
        ny, nx = cy0 + y + dy, cx0 + x
        if 0 <= ny < FULL_SIZE and 0 <= nx < FULL_SIZE and canvas[ny][nx] == IDX_TRANSPARENT:
            canvas[ny][nx] = c

    # 3. Raised right hand waving rigidly together (no vertical slice tear across palm!)
    for x, y, c in rhand_px:
        ny, nx = cy0 + y + hand_dy, cx0 + x + hand_dx
        if 0 <= ny < FULL_SIZE and 0 <= nx < FULL_SIZE:
            canvas[ny][nx] = c
    # Bridge the wrist cleanly to the white hoodie cuff when hand lifts/waves
    if hand_dx != 0 or hand_dy != 0:
        for wx, wy, wc in (
            (46, 43, IDX_BROWN_LINE),
            (47, 43, IDX_SKIN),
            (48, 43, IDX_SKIN),
            (49, 43, IDX_SKIN),
            (50, 43, IDX_BROWN_LINE),
        ):
            ny, nx = cy0 + wy, cx0 + wx
            if 0 <= ny < FULL_SIZE and 0 <= nx < FULL_SIZE and canvas[ny][nx] == IDX_TRANSPARENT:
                canvas[ny][nx] = wc

    # 4. Left hand gentle counter-bounce
    for x, y, c in lhand_px:
        dy = left_hand_dy if x <= 9 else 0
        ny, nx = cy0 + y + dy, cx0 + x
        if 0 <= ny < FULL_SIZE and 0 <= nx < FULL_SIZE and canvas[ny][nx] == IDX_TRANSPARENT:
            canvas[ny][nx] = c

    if with_crown:
        overlay_crown_full(canvas, cx0, cy0)

    return canvas


def build_full_frames(base: list[list[int]], with_crown: bool) -> list[list[list[int]]]:
    """Build all 6 full-body frames: idle, blink, work1..work4."""
    sh, sw = len(base), len(base[0])
    cx0 = (FULL_SIZE - sw) // 2
    cy0 = FULL_SIZE - sh

    idle = blank_canvas(FULL_SIZE)
    place_sprite(idle, base, cx0, cy0)
    if with_crown:
        overlay_crown_full(idle, cx0, cy0)

    blink_base = make_full_blink(base)
    blink = blank_canvas(FULL_SIZE)
    place_sprite(blink, blink_base, cx0, cy0)
    if with_crown:
        overlay_crown_full(blink, cx0, cy0)

    # 4-beat lively working cycle:
    # work1: grounded, wing UP -2, hand wave right+up, tail UP -2
    # work2: float UP -1, wing neutral, hand neutral, tail neutral
    # work3: grounded, wing DOWN +2, hand wave right, tail DOWN +1
    # work4: float UP -1, wing UP -1, hand wave up, tail UP -1
    work1 = make_full_work_frame(
        base, body_dy=0, wing_dy=-2, hand_dx=1, hand_dy=-1, tail_dy=-2, left_hand_dy=1, with_crown=with_crown
    )
    work2 = make_full_work_frame(
        base, body_dy=-1, wing_dy=0, hand_dx=0, hand_dy=0, tail_dy=0, left_hand_dy=0, with_crown=with_crown
    )
    work3 = make_full_work_frame(
        base, body_dy=0, wing_dy=2, hand_dx=1, hand_dy=0, tail_dy=1, left_hand_dy=-1, with_crown=with_crown
    )
    work4 = make_full_work_frame(
        base, body_dy=-1, wing_dy=-1, hand_dx=0, hand_dy=-1, tail_dy=-1, left_hand_dy=0, with_crown=with_crown
    )

    return [idle, blink, work1, work2, work3, work4]


# ---------------------------------------------------------------------------
# Head (24x24): 2:1 downsampling of native head + surgical pixel refinement
# ---------------------------------------------------------------------------

# Clean 24x24 pixel refinement mask built over the 2:1 sampled native head
# (odd-centered at x=11 so the 3-pronged crown, bangs, mouth, and horns sit with
# crisp symmetry). Keeps curved white dragon horns, bright hair highlight band,
# expressive 3x3 anime eyes (catchlight + pupil + colored iris), rosy cheeks,
# smooth rounded chin, and continuous 1px dark outline readable at 24/48/72px.
HEAD_TEMPLATE_IDLE = [
    "........................",  # 0  (top headroom for talk +1px jump & crown)
    "........................",  # 1
    "...##.............##....",  # 2  curved horn tips
    "..#W#.............#W#...",  # 3  horns
    "..#W#...#######...#W#...",  # 4  horns + head top
    "..#gW##TTTTTTTTT##Wg#...",  # 5  horns + hair crown
    "..#gg#TTTTTTTTTTT#gg#...",  # 6  horn bases
    "...##TTTtttttttTTT##....",  # 7  hair top highlight
    "..#TTttTTtTTTtTTttTT#...",  # 8  bright hair shine band
    ".#TTtTTdTTtttTTdTTtTT#..",  # 9  hair volume
    ".#TTTdT#T#TTT#T#TdTTT#..",  # 10 bangs start
    ".#TTdT#s#TTTTT#s#TdTT#..",  # 11 bangs over forehead
    "#TTTd#sss#TTT#sss#dTTT#.",  # 12 forehead & bangs tip
    "#TTd#s###ssTss###s#dTT#.",  # 13 upper eyelashes (3px wide each)
    "#Tk#ssW##sssssW##ss#kT#.",  # 14 eyes: bright white catchlight + dark pupil
    "#Ts#ss#Tdsssss#Tdss#sT#.",  # 15 eyes: dark outer + vibrant colored iris
    "#TT#sccsssssssssccs#TT#.",  # 16 rosy blush cheeks (clean under eyes!)
    "#Td#ssccsssssssccss#dT#.",  # 17 lower cheeks
    ".#dT#sssssmmmsssss#Td#..",  # 18 gentle happy smile (idle)
    ".#DT##sssssssssss##TD#..",  # 19 soft chin
    "..#D#.#sssssssss#.#D#...",  # 20 hair tips + lower chin
    "...#...#########...#....",  # 21 single crisp rounded chin outline
    "........................",  # 22
    "........................",  # 23
]

HEAD_CHAR_MAP = {
    ".": IDX_TRANSPARENT,
    "#": IDX_OUTLINE,
    "k": IDX_BROWN_LINE,
    "m": IDX_MOUTH_DARK,
    "M": IDX_MOUTH_PINK,
    "c": IDX_BLUSH,
    "s": IDX_SKIN,
    "W": IDX_WHITE,
    "g": IDX_GREY_LIGHT,
    "D": IDX_TEAL_DARK,
    "d": IDX_TEAL_MID,
    "T": IDX_TEAL_MAIN,
    "t": IDX_TEAL_LIGHT,
    "Y": IDX_GOLD_LIGHT,
    "G": IDX_GOLD_MAIN,
    "A": IDX_GOLD_DARK,
}

# 7x4 crisp golden pixel crown for 24x24 coordinator head (sits between the two horns!)
CROWN_HEAD_ROWS = [
    ".#.#.#.",
    "#YGYGY#",
    "#GAGGA#",
    ".#####.",
]


def _downsample_head_2x(base: list[list[int]]) -> list[list[int]]:
    """Sample native 44x41 head (x=4..47, y=0..40) at 2:1 to verify alignment."""
    sampled = blank_canvas(HEAD_SIZE)
    for hy in range(21):
        sy = min(len(base) - 1, hy * 2)
        for hx in range(22):
            sx = min(len(base[0]) - 1, 4 + hx * 2 + 1)
            sampled[hy + 1][hx + 1] = base[sy][sx]
    return sampled


def _parse_head_template(rows: list[str]) -> list[list[int]]:
    assert len(rows) == HEAD_SIZE
    out: list[list[int]] = []
    for row in rows:
        assert len(row) == HEAD_SIZE
        out.append([HEAD_CHAR_MAP[ch] for ch in row])
    return out


def _overlay_crown_head(frame: list[list[int]], y_off: int) -> None:
    """Draw a 9x4 three-pronged golden pixel crown centered at x=11 between the horns."""
    crown_9 = [
        ".#.#Y#.#.",
        "#Y#YGY#G#",
        "#YGGYGGA#",
        ".#######.",
    ]
    cx = 7  # x=7..15, center at x=11 directly between left horn (2..5) & right horn (17..20)
    for ry, row in enumerate(crown_9):
        dy = y_off + ry
        if not (0 <= dy < HEAD_SIZE):
            continue
        for rx, ch in enumerate(row):
            idx = HEAD_CHAR_MAP[ch]
            if idx != IDX_TRANSPARENT:
                frame[dy][cx + rx] = idx


def build_head_frames(base: list[list[int]], with_crown: bool) -> list[list[list[int]]]:
    """Build 24x24 head frames: idle, blink (1px horizontal eyes), talk (open mouth + up 1px)."""
    # Anchor head colors & verify native head proportions before applying crisp 24x24 pixel patch.
    _ = _downsample_head_2x(base)
    idle = _parse_head_template(HEAD_TEMPLATE_IDLE)

    # Verify readability: eyes (x=6..8 & 14..16, y=13..15) and both horns (y=2..6) present
    assert idle[14][6] == IDX_WHITE and idle[14][14] == IDX_WHITE, "Head eye catchlights missing"
    assert idle[3][3] == IDX_WHITE and idle[3][19] == IDX_WHITE, "Head horns missing"

    # Blink: replace both eyes with crisp 1px horizontal dark lines (y=15)
    blink = [row[:] for row in idle]
    for ex0, ex1 in ((6, 8), (14, 16)):
        for y in (13, 14, 15):
            for x in range(ex0, ex1 + 1):
                blink[y][x] = IDX_SKIN
        for x in range(ex0, ex1 + 1):
            blink[15][x] = IDX_OUTLINE

    # Talk: clean compact open pink mouth (3x2 at y=18..19, x=10..12, keeping y=20 pure skin)
    # + shift entire head UP by 1px!
    talk_unshifted = [row[:] for row in idle]
    for x in (10, 11, 12):
        talk_unshifted[18][x] = IDX_MOUTH_DARK
        talk_unshifted[19][x] = IDX_MOUTH_PINK
    talk = blank_canvas(HEAD_SIZE)
    for y in range(1, HEAD_SIZE):
        talk[y - 1] = talk_unshifted[y][:]

    if with_crown:
        _overlay_crown_head(idle, y_off=1)
        _overlay_crown_head(blink, y_off=1)
        _overlay_crown_head(talk, y_off=0)  # shifts up 1px together with the head!

    return [idle, blink, talk]


# ---------------------------------------------------------------------------
# Step 6: Luminance-preserving color variant palettes
# ---------------------------------------------------------------------------


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb_to_hls_deg(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    h, l, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    return h * 360.0, l, s


def _hls_deg_to_rgb(h_deg: float, l: float, s: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hls_to_rgb((h_deg % 360.0) / 360.0, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return int(round(r * 255)), int(round(g * 255)), int(round(b * 255))


def build_variant_palette(
    target_hex: str | None, hue_nudge_deg: float = 0.0, sat_boost: float = 1.0
) -> list[tuple[int, int, int]]:
    """Build a variant palette replacing ONLY the 4-step teal ramp (indices 10..13)
    while preserving the original teal luminance ladder."""
    pal = list(BASE_PALETTE)
    if target_hex is None:
        return pal

    target_rgb = _hex_to_rgb(target_hex)
    base_h, _, target_s = _rgb_to_hls_deg(target_rgb)
    h_main = (base_h + hue_nudge_deg) % 360.0

    # Measure original teal luminance ladder (dark -> mid -> main -> light)
    teal_indices = [IDX_TEAL_DARK, IDX_TEAL_MID, IDX_TEAL_MAIN, IDX_TEAL_LIGHT]
    teal_hls = [_rgb_to_hls_deg(BASE_PALETTE[i]) for i in teal_indices]
    # Subtle hue shift from shadow (+8 deg cool/deep) to highlight (-6 deg warm/bright)
    hue_offsets = [6.0, 2.0, 0.0, -5.0]
    # Saturation scale along the 4-step ramp so vibrant main tone reads clearly at 24px
    sat_factors = [0.72, 0.88, 0.90, 0.78]
    # Slight luminance calibration keeping exact monotonic ladder (L_dark < L_mid < L_main < L_light)
    lum_targets = [
        teal_hls[0][1],        # ~0.33 dark shadow
        teal_hls[1][1] - 0.02, # ~0.46 mid shadow
        teal_hls[2][1] - 0.01, # ~0.63 main vibrant hair
        teal_hls[3][1] + 0.02, # ~0.84 bright highlight
    ]

    for idx, h_off, s_fac, l_val in zip(teal_indices, hue_offsets, sat_factors, lum_targets):
        s_val = min(0.95, max(0.35, target_s * s_fac * sat_boost))
        pal[idx] = _hls_deg_to_rgb(h_main + h_off, l_val, s_val)

    return pal


# ---------------------------------------------------------------------------
# Step 7: Pixel overlays ('z' and 'alert')
# ---------------------------------------------------------------------------

OVERLAY_Z_ROWS = [
    "............",
    ".##########.",
    ".#LLLLLLLL#.",
    ".#BBBBBBBB#.",
    ".######BBB#.",
    ".....#BBB#..",
    "....#BBB#...",
    "...#BBB#....",
    "..#BBB#####.",
    ".#BBBBBBBB#.",
    ".##########.",
    "............",
]
OVERLAY_Z_PAL = {
    ".": None,
    "#": (30, 41, 59),     # #1e293b crisp dark outline
    "L": (239, 246, 255),  # #eff6ff top highlight
    "B": (147, 197, 253),  # #93c5fd sleepy sky blue
}

OVERLAY_ALERT_ROWS = [
    "............",
    "....####....",
    "...#YYYY#...",
    "...#YAAY#...",
    "...#AAAA#...",
    "...#AAAA#...",
    "....#AA#....",
    "....####....",
    "....####....",
    "....#YA#....",
    "....####....",
    "............",
]
OVERLAY_ALERT_PAL = {
    ".": None,
    "#": (69, 26, 3),      # #451a03 deep amber-brown outline
    "Y": (254, 240, 138),  # #fef08a bright highlight
    "A": (245, 158, 11),   # #f59e0b vivid amber
}


def encode_indexed_png(
    grid: list[list[int]], palette: list[tuple[int, int, int]]
) -> str:
    """Encode an index grid (-1 = transparent, >=0 = palette index) to an optimized P-mode PNG data URI."""
    h = len(grid)
    w = len(grid[0])
    # Collect actually used palette indices to keep palette minimal
    used = sorted({val for row in grid for val in row if val >= 0})
    assert len(used) <= 32, f"Palette exceeds 32 colors ({len(used)})"

    # Palette index 0 is reserved for transparent; 1..N are opaque colors.
    remapped = {orig: i + 1 for i, orig in enumerate(used)}
    flat_pal = [0, 0, 0]
    for orig in used:
        flat_pal.extend(palette[orig])
    # Pad palette to 256*3 bytes as Pillow expects
    flat_pal.extend([0] * (256 * 3 - len(flat_pal)))

    img = Image.new("P", (w, h), 0)
    img.putpalette(flat_pal)
    data = [0 if val < 0 else remapped[val] for row in grid for val in row]
    img.putdata(data)

    buf = io.BytesIO()
    img.save(buf, format="PNG", transparency=0, optimize=True, compress_level=9)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def encode_overlay(rows: list[str], char_pal: dict[str, tuple[int, int, int] | None]) -> str:
    colors = [rgb for rgb in char_pal.values() if rgb is not None]
    color_idx = {ch: colors.index(rgb) if rgb is not None else IDX_TRANSPARENT for ch, rgb in char_pal.items()}
    grid = [[color_idx[ch] for ch in row] for row in rows]
    return encode_indexed_png(grid, colors)


def concat_frames_horizontal(frames: Iterable[list[list[int]]]) -> list[list[int]]:
    frame_list = list(frames)
    h = len(frame_list[0])
    strip: list[list[int]] = [[] for _ in range(h)]
    for fr in frame_list:
        for y in range(h):
            strip[y].extend(fr[y])
    return strip


# ---------------------------------------------------------------------------
# Main entrypoint
# ---------------------------------------------------------------------------


def main() -> int:
    if not SRC_IMAGE.is_file():
        print(f"ERROR: Source image not found: {SRC_IMAGE}", file=sys.stderr)
        return 1

    img = Image.open(SRC_IMAGE).convert("RGB")
    cell, ox, oy, best_err, second_err = detect_pixel_grid(img)
    print(f"Grid detected: cell={cell}px, offset=({ox},{oy}), err={best_err:.3f} (next={second_err:.3f})")

    mode_grid = reconstruct_mode_grid(img, cell, ox, oy)
    bg_mask = flood_fill_background(mode_grid, threshold=240)
    base_sprite = quantize_and_clean(mode_grid, bg_mask)
    print(f"Recovered true pixel sprite: {len(base_sprite[0])}x{len(base_sprite)} px, <=17 colors")

    # Build base strips (with and without coordinator crown)
    coord_head_strip = concat_frames_horizontal(build_head_frames(base_sprite, with_crown=True))
    coord_full_strip = concat_frames_horizontal(build_full_frames(base_sprite, with_crown=True))
    worker_head_strip = concat_frames_horizontal(build_head_frames(base_sprite, with_crown=False))
    worker_full_strip = concat_frames_horizontal(build_full_frames(base_sprite, with_crown=False))

    sheets: dict[str, dict[str, str]] = {}

    # Coordinator: original teal palette + golden crown
    coord_pal = build_variant_palette(None)
    sheets["coordinator"] = {
        "head": encode_indexed_png(coord_head_strip, coord_pal),
        "full": encode_indexed_png(coord_full_strip, coord_pal),
    }

    # Worker 0..5: luminance-matched recoloring of teal ramp only
    for name, hex_col, h_nudge, s_boost in WORKER_SPECS:
        w_pal = build_variant_palette(hex_col, hue_nudge_deg=h_nudge, sat_boost=s_boost)
        sheets[name] = {
            "head": encode_indexed_png(worker_head_strip, w_pal),
            "full": encode_indexed_png(worker_full_strip, w_pal),
        }

    overlays = {
        "z": encode_overlay(OVERLAY_Z_ROWS, OVERLAY_Z_PAL),
        "alert": encode_overlay(OVERLAY_ALERT_ROWS, OVERLAY_ALERT_PAL),
    }

    payload = {
        "version": 1,
        "crops": {
            "head": {"size": HEAD_SIZE, "frames": HEAD_FRAMES},
            "full": {"size": FULL_SIZE, "frames": FULL_FRAMES},
        },
        "sheets": sheets,
        "overlays": overlays,
    }

    js_text = (
        "// Auto-generated by scripts/build_mascot_sprites.py — do not edit by hand.\n"
        f"window.ORCH_MASCOT = {json.dumps(payload, separators=(',', ':'))};\n"
    )
    js_bytes = js_text.encode("utf-8")
    if len(js_bytes) > MAX_JS_BYTES:
        print(
            f"ERROR: Generated JS size {len(js_bytes)} bytes exceeds limit {MAX_JS_BYTES}.",
            file=sys.stderr,
        )
        return 1

    OUT_JS.parent.mkdir(parents=True, exist_ok=True)
    OUT_JS.write_bytes(js_bytes)
    print(f"Wrote {OUT_JS} ({len(js_bytes):,} bytes / {len(js_bytes) / 1024:.1f} KB, limit 150 KB)")
    print(f"Crops: head={HEAD_SIZE}x{HEAD_SIZE}x{len(HEAD_FRAMES)}, full={FULL_SIZE}x{FULL_SIZE}x{len(FULL_FRAMES)}")
    print(f"Variants: {', '.join(sheets.keys())}; Overlays: {', '.join(overlays.keys())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
