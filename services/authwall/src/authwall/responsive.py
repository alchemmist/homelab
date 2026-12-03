"""Pre-render lossless screen sizes. Square center crops omit off-screen pixels on phones."""

from __future__ import annotations

import io
import json
from typing import Final, Protocol, cast

from PIL import Image, ImageOps

WIDTHS: Final = (480, 768, 1280, 1920, 2560)
INDEX_ROOT: Final = "responsive"
INDEX_NAME: Final = "index.json"
WEBP_SUFFIX: Final = ".webp"
SQUARE_TAG: Final = "s"
WIDTH_TAG: Final = "w"
WEBP_FORMAT: Final = "WEBP"
IMAGE_WEBP: Final = "image/webp"
APPLICATION_JSON: Final = "application/json"
ICC_PROFILE_KEY: Final = "icc_profile"
ALPHA_BAND: Final = "A"
TRANSPARENCY_KEY: Final = "transparency"
MODE_RGB: Final = "RGB"
MODE_RGBA: Final = "RGBA"
PORTRAIT: Final = "(orientation: portrait)"
NO_PREFIX: Final = ""
PORTRAIT_PREFIX: Final = PORTRAIT + " and "
MIN_HEIGHT: Final = 1
RESOLUTION_STEPS: Final = (1, 1.5, 2, 3, 4)
ENCODER_METHOD: Final = 3
NO_PROFILE: Final = b""


def index_key(wallpaper_id: str) -> str:
    """Return the object key holding one wallpaper's responsive manifest."""
    return f"{INDEX_ROOT}/{wallpaper_id}/{INDEX_NAME}"


class MediaStore(Protocol):
    """The two object-store operations this module uses.

    Structurally authwall.store.Store, declared locally for the same reason the
    sibling module cannot be annotated from here either: this configuration cannot
    resolve `authwall.*` at all. Both the filesystem store and the bucket store
    satisfy it, so the caller still decides where the bytes land.
    """

    def get(self, key: str) -> bytes:
        """Return the stored bytes held under key."""
        ...

    def put(self, key: str, body: bytes, content_type: str) -> None:
        """Store body under key, tagged with its media type."""
        ...


def key(wallpaper_id: str, tag: str) -> str:
    """Return the object key holding one pre-rendered size of one wallpaper."""
    return f"{INDEX_ROOT}/{wallpaper_id}/{tag}{WEBP_SUFFIX}"


def generate(store: MediaStore, wallpaper_id: str, raw: bytes) -> None:
    """Write every pre-rendered size of one upload, plus the manifest naming them.

    Landscape uploads also get square centre crops, because a portrait phone shows
    only the middle band of a wide photo. Every manifest entry is a
    [tag, width, height] triple, which is the shape rules() and the wallpaper delete
    path both read back.
    """
    with Image.open(io.BytesIO(raw)) as image:
        original = ImageOps.exif_transpose(image).convert(
            MODE_RGBA
            if ALPHA_BAND in image.getbands() or TRANSPARENCY_KEY in image.info
            else MODE_RGB
        )
        profile = image.info.get(ICC_PROFILE_KEY, NO_PROFILE)
    manifest: list[list[object]] = []
    for square in (False, True):
        if square and original.width <= original.height:
            continue
        base = ImageOps.fit(original, (original.height, original.height)) if square else original
        widths = [w for w in WIDTHS if w < base.width]
        if square:
            widths.append(base.width)
        for w in widths:
            h = max(MIN_HEIGHT, round(w * base.height / base.width))
            tag = (SQUARE_TAG if square else WIDTH_TAG) + str(w)
            result = base.resize((w, h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            result.save(
                buf,
                WEBP_FORMAT,
                lossless=True,
                exact=True,
                method=ENCODER_METHOD,
                icc_profile=profile,
            )
            store.put(key(wallpaper_id, tag), buf.getvalue(), IMAGE_WEBP)
            manifest.append([tag, w, h])
    store.put(index_key(wallpaper_id), json.dumps(manifest).encode(), APPLICATION_JSON)


def variants(store: MediaStore, wallpaper_id: str) -> list[list[object]]:
    """Return the stored manifest, or nothing when it is missing or unreadable.

    A wallpaper whose manifest never landed must still delete and still render, so a
    storage or decoding failure degrades to no sizes rather than a failed request.
    Entries stay [tag, width, height] triples exactly as generate() wrote them.
    """
    try:
        loaded = json.loads(store.get(index_key(wallpaper_id)))
        return cast("list[list[object]]", loaded)
    except Exception:
        return []


def rules(wallpaper_id: str, manifest: list[list[object]]) -> str:
    """Return the scene CSS that picks the best pre-rendered size for a viewport.

    Widths come first, largest down, so a square crop can win a portrait viewport;
    the newest square is the one flagged native, since it is the sharpest crop of the
    set. A tag names an entry, and only the square ones depend on orientation.
    """
    out = []
    for tag, w, h in reversed(manifest):
        if str(tag).startswith(SQUARE_TAG):
            continue
        out.append(rule(wallpaper_id, tag, w, h, NO_PREFIX))
    for tag, w, h in reversed(manifest):
        if str(tag).startswith(SQUARE_TAG):
            out.append(
                rule(
                    wallpaper_id,
                    tag,
                    w,
                    h,
                    PORTRAIT_PREFIX,
                    native=(tag == manifest[-1][0]),
                )
            )
    return "".join(out)


def rule(
    wallpaper_id: str,
    tag: object,
    w: object,
    h: object,
    prefix: object,
    native: bool = False,
) -> str:
    """Return the one @media block that selects this size.

    Every resolution step divides the CSS pixel box, so one file serves a 1x laptop
    and a 4x phone without always asking for the largest render. A native square crop
    needs no box at all: the browser crop is already the right one.
    """
    w = cast("float", w)
    h = cast("float", h)
    query = (
        PORTRAIT
        if native
        else ",".join(
            f"{prefix}(max-resolution:{d}dppx) and "
            f"(max-width:{w / d:g}px) and "
            f"(max-height:{h / d:g}px)"
            for d in RESOLUTION_STEPS
        )
    )
    return f'@media {query}{{body::before{{--wp-photo:url("/wallpapers/media/{wallpaper_id}-{tag}.webp")}}}}\n'
