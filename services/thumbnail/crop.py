from __future__ import annotations

from io import BytesIO
from typing import Any, Literal, TypedDict

from PIL import Image, ImageStat

Axis = Literal["col", "row"]


class _BgEstimate(TypedDict):
    bg: tuple[int, ...]
    far: float
    sides: list[str]


def _maxdiff(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    return max(abs(x - y) for x, y in zip(a, b))


def _hist_stats(
    hist: list[int], nbands: int, far_tol: int
) -> tuple[tuple[int, ...], float]:
    meds: list[int] = []
    fars: list[float] = []
    for b in range(nbands):
        h = hist[b * 256 : (b + 1) * 256]
        total = sum(h)
        if not total:
            meds.append(0)
            fars.append(0.0)
            continue
        acc = 0
        med = 0
        for v, c in enumerate(h):
            acc += c
            if acc * 2 >= total:
                med = v
                break
        far = sum(c for v, c in enumerate(h) if abs(v - med) > far_tol)
        meds.append(med)
        fars.append(far / total)
    return tuple(meds), max(fars)


def _line_hist(rgb: Image.Image, axis: Axis, i: int) -> list[int]:
    w, h = rgb.size
    box = (i, 0, i + 1, h) if axis == "col" else (0, i, w, i + 1)
    return rgb.crop(box).histogram()


def _estimate_background(
    rgb: Image.Image,
    *,
    inset_frac: float = 0.01,
    band: int = 8,
    far_tol: int = 30,
    far_max: float = 0.05,
    bg_range: int = 60,
) -> _BgEstimate | None:
    w, h = rgb.size
    nb = len(rgb.getbands())
    inset = max(4, round(min(w, h) * inset_frac))
    band = max(1, min(band, min(w, h) // 16))
    strips: dict[str, Image.Image] = {
        "left": rgb.crop((inset, h // 4, inset + band, 3 * h // 4)),
        "right": rgb.crop((w - inset - band, h // 4, w - inset, 3 * h // 4)),
        "top": rgb.crop((w // 4, inset, 3 * w // 4, inset + band)),
        "bottom": rgb.crop((w // 4, h - inset - band, 3 * w // 4, h - inset)),
    }
    stats: dict[str, tuple[tuple[int, ...], float]] = {}
    for side, strip in strips.items():
        med, far = _hist_stats(strip.histogram(), nb, far_tol)
        stats[side] = (med, far)
    primary = min(stats, key=lambda s: stats[s][1])
    pmed, pfar = stats[primary]
    if pfar > far_max:
        return None
    included: list[str] = [primary]
    for side, (med, far) in stats.items():
        if side in included:
            continue
        if far <= far_max and _maxdiff(med, pmed) <= bg_range:
            included.append(side)
    total_hist: list[int] = [0] * (256 * nb)
    for side in included:
        hh = strips[side].histogram()
        for i, c in enumerate(hh):
            total_hist[i] += c
    bg, bfar = _hist_stats(total_hist, nb, far_tol)
    return {"bg": bg, "far": round(bfar, 4), "sides": included}


def _walk_from_edge(
    rgb: Image.Image,
    axis: Axis,
    n: int,
    *,
    bg: tuple[int, ...] | None,
    bg_range: int,
    far_tol: int,
    far_max: float,
    step_tol: int,
    reverse: bool,
) -> int | None:
    nb = len(rgb.getbands())
    prev: tuple[int, ...] | None = None
    idxs = range(n - 1, -1, -1) if reverse else range(n)
    for i in idxs:
        med, far = _hist_stats(_line_hist(rgb, axis, i), nb, far_tol)
        uniform = far <= far_max
        near_bg = bg is None or _maxdiff(med, bg) <= bg_range
        step_ok = prev is None or _maxdiff(med, prev) <= step_tol
        if not (uniform and (near_bg or step_ok)):
            return i
        prev = med
    return None


def _normalize_mode(img: Image.Image) -> Image.Image:
    has_alpha = img.mode in ("RGBA", "LA") or (
        img.mode == "P" and "transparency" in img.info
    )
    if img.mode == "P":
        return img.convert("RGBA" if has_alpha else "RGB")
    if img.mode == "LA":
        return img.convert("RGBA")
    if img.mode not in ("RGB", "RGBA"):
        return img.convert("RGB")
    return img


def _find_crop_box(
    img: Image.Image,
    *,
    far_tol: int = 30,
    far_max: float = 0.05,
    bg_range: int = 60,
    step_tol: int = 25,
    min_content_std: float = 10,
) -> tuple[Image.Image, tuple[int, int, int, int], bool]:
    img = _normalize_mode(img)
    w, h = img.size
    rgb = img.convert("RGB")
    est = _estimate_background(rgb, far_tol=far_tol, far_max=far_max, bg_range=bg_range)
    if est is None:
        left, top, right, bot = 0, 0, w - 1, h - 1
    else:
        bg = est["bg"]
        left_maybe = _walk_from_edge(
            rgb,
            "col",
            w,
            bg=bg,
            bg_range=bg_range,
            far_tol=far_tol,
            far_max=far_max,
            step_tol=step_tol,
            reverse=False,
        )
        right_maybe = _walk_from_edge(
            rgb,
            "col",
            w,
            bg=bg,
            bg_range=bg_range,
            far_tol=far_tol,
            far_max=far_max,
            step_tol=step_tol,
            reverse=True,
        )
        top_maybe = _walk_from_edge(
            rgb,
            "row",
            h,
            bg=bg,
            bg_range=bg_range,
            far_tol=far_tol,
            far_max=far_max,
            step_tol=step_tol,
            reverse=False,
        )
        bot_maybe = _walk_from_edge(
            rgb,
            "row",
            h,
            bg=bg,
            bg_range=bg_range,
            far_tol=far_tol,
            far_max=far_max,
            step_tol=step_tol,
            reverse=True,
        )
        if (
            left_maybe is None
            or right_maybe is None
            or top_maybe is None
            or bot_maybe is None
        ):
            return img, (0, 0, w, h), False
        if left_maybe >= right_maybe or top_maybe >= bot_maybe:
            return img, (0, 0, w, h), False
        left, top, right, bot = left_maybe, top_maybe, right_maybe, bot_maybe
    cw, ch = right - left + 1, bot - top + 1
    aspect = cw / ch
    center_err = abs(left - (w - 1 - right)) / w
    region = rgb.crop((left, top, right + 1, bot + 1))
    stds = ImageStat.Stat(region).stddev
    content_std = max(stds) if stds else 0.0
    ok = 0.85 <= aspect <= 1.15 and center_err < 0.05 and content_std > min_content_std
    return img, (left, top, right + 1, bot + 1), ok


def crop_square(
    image_bytes: bytes,
    *,
    output_format: str = "PNG",
    quality: int = 95,
    pad_to_square: bool = False,
    pad_color: tuple[int, int, int] = (0, 0, 0),
    force: bool = False,
    far_tol: int = 30,
    far_max: float = 0.05,
    bg_range: int = 60,
    step_tol: int = 25,
    min_content_std: float = 10,
) -> bytes | None:
    try:
        img = Image.open(BytesIO(image_bytes))
        img.load()
    except Exception:  # noqa: BLE001
        return None
    img, box, ok = _find_crop_box(
        img,
        far_tol=far_tol,
        far_max=far_max,
        bg_range=bg_range,
        step_tol=step_tol,
        min_content_std=min_content_std,
    )
    if not ok and not force:
        return None
    cropped = img.crop(box)
    if pad_to_square:
        cw, ch = cropped.size
        side = max(cw, ch)
        canvas_mode = "RGBA" if cropped.mode == "RGBA" else "RGB"
        canvas_bg: tuple[int, ...] = (
            (0, 0, 0, 0) if cropped.mode == "RGBA" else pad_color
        )
        canvas = Image.new(canvas_mode, (side, side), canvas_bg)
        canvas.paste(cropped, ((side - cw) // 2, (side - ch) // 2))
        cropped = canvas
    fmt = output_format.upper()
    save_kwargs: dict[str, Any] = {}
    if fmt in ("JPEG", "WEBP"):
        if cropped.mode == "RGBA":
            cropped = cropped.convert("RGB")
        save_kwargs["quality"] = quality
    buf = BytesIO()
    try:
        cropped.save(buf, format=fmt, **save_kwargs)
    except Exception:  # noqa: BLE001
        return None
    return buf.getvalue()
