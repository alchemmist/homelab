#!/usr/bin/env python3
"""Build reviewed, metadata-free WebP derivatives from the owner's dotfiles Nature set.

Local source changes only; never modifies dotfiles or deploys anything.
Requires Pillow with WebP support. Re-run with the same Pillow/libwebp versions for byte parity.
The gate's Pillow venv is stubbed; the real annotated class covers every
operation the builders use, including `info` clearing and in-place thumbnails.
AVIF is the preferred transfer, with the reviewed WebP kept as fallback, and
AVIF's inherited ICC info is stripped explicitly so AVIF, WebP and preview all
share the same metadata-free RGB data.
"""

import argparse
import base64
import hashlib
import io
import json
import subprocess
from pathlib import Path
from typing import NamedTuple, cast

from PIL import Image, ImageOps, features
from PIL import __version__ as pillow_version

type PILImage = Image.Image


class SceneContext(NamedTuple):
    """Shared facts about the source photo being processed for the scene."""

    record: dict[str, object]
    manifest: dict[str, dict[str, str]]
    dest: Path
    image: PILImage
    path: Path
    ident: str


def _collect_files(source: Path) -> list[Path]:
    """List the Nature wallpapers to derive, ordered deterministically."""
    folder = source / "wallpapers/nature/images"
    files = sorted(
        p for p in folder.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
    )
    if not files:
        message = "No Nature images found"
        raise ValueError(message)
    return files


def _ensure_single_frame(image: PILImage) -> None:
    """Reject animated sources so scenes cannot become scripted or multi-state."""
    if getattr(image, "n_frames", 1) != 1:
        message = "Animated images are not allowed"
        raise ValueError(message)


def _encode_webp(derivative: PILImage, cap: int, name: str) -> tuple[bytes, int]:
    """Encode the largest WebP derivative that fits the review byte budget."""
    for quality in [80, 76, 72, 68]:
        buf = io.BytesIO()
        derivative.save(buf, format="WEBP", quality=quality, method=6)
        content = buf.getvalue()
        if len(content) <= cap:
            return content, quality
    message = "Derivative too large: " + name
    raise ValueError(message)


def _encode_avif(derivative: PILImage, label: str) -> tuple[bytes, int]:
    """Encode the AVIF transfer copy under its per-format byte budget."""
    cap = 220000 if label == "desktop" else 100000
    for avif_quality in [45, 42, 38, 34]:
        buf = io.BytesIO()
        derivative.save(buf, format="AVIF", quality=avif_quality, speed=6)
        avif_content = buf.getvalue()
        if len(avif_content) <= cap:
            return avif_content, avif_quality
    message = "AVIF derivative exceeds transfer budget"
    raise ValueError(message)


def _reject_metadata(avif_content: bytes) -> None:
    """Ensure the AVIF encoder did not inherit EXIF/XMP/ICC from the source."""
    with Image.open(io.BytesIO(avif_content)) as decoded:
        if any(decoded.info.get(k) for k in ["exif", "xmp", "icc_profile"]):
            message = "AVIF output must not inherit source metadata"
            raise ValueError(message)


def _add_derivative(
    scene: SceneContext,
    label: str,
    width: int,
    cap: int,
) -> None:
    """Write one responsive size plus its AVIF transfer copy and manifest keys."""
    record, manifest, dest, image, path, ident = (
        scene.record,
        scene.manifest,
        scene.dest,
        scene.image,
        scene.path,
        scene.ident,
    )
    """Encode one reviewed WebP derivative plus its preferred AVIF transfer.

    AVIF is the preferred transfer while the reviewed WebP fallback
    is kept.
    """
    derivative = image.copy()
    derivative.thumbnail((width, width), Image.Resampling.LANCZOS)
    content, quality = _encode_webp(derivative, cap, path.name)
    name = f"nature-{ident}-{width}.webp"
    (dest / name).write_bytes(content)
    key = "NATURE_" + ident.upper() + "_" + label.upper()
    manifest[key] = {
        "path": "nature/" + name,
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    record[label] = key
    record[label + "Dimensions"] = list(derivative.size)
    record[label + "Bytes"] = len(content)
    record[label + "Quality"] = quality
    avif_content, avif_quality = _encode_avif(derivative, label)
    _reject_metadata(avif_content)
    avif_name = f"nature-{ident}-{width}.avif"
    (dest / avif_name).write_bytes(avif_content)
    avif_key = key + "_AVIF"
    manifest[avif_key] = {
        "path": "nature/" + avif_name,
        "sha256": hashlib.sha256(avif_content).hexdigest(),
    }
    record[label + "Avif"] = avif_key
    record[label + "AvifBytes"] = len(avif_content)
    record[label + "AvifQuality"] = avif_quality


def build(source: Path, output: Path) -> None:
    """Derive reviewed scene derivatives from the owner's dotfiles images.

    AVIF inherits the ICC profile from image.info by default while
    WebP does not, so all metadata is stripped explicitly and AVIF,
    WebP and preview share the same metadata-free RGB data.
    """
    files = _collect_files(source)
    manifest: dict[str, dict[str, str]] = {
        k: v
        for k, v in json.loads((output / "assets.json").read_text()).items()
        if not k.startswith("NATURE_")
    }
    revision = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
    ).strip()
    photos: list[dict[str, object]] = []
    collection: dict[str, object] = {
        "repository": "https://github.com/alchemmist/dotfiles",
        "revision": revision,
        "sourceDirectory": "wallpapers/nature/images",
        "pillowVersion": pillow_version,
        "libwebpVersion": features.version("webp"),
        "libavifVersion": features.version("avif"),
        "rights": (
            "Owner-requested existing wallpaper collection; upstream photo rights are not "
            "reassigned."
        ),
        "photos": photos,
    }
    dest = output / "nature"
    dest.mkdir(parents=True, exist_ok=True)
    seen = set()
    for path in files:
        raw = path.read_bytes()
        source_hash = hashlib.sha256(raw).hexdigest()
        if source_hash in seen:
            message = "Duplicate source image: review selection weights"
            raise ValueError(message)
        seen.add(source_hash)
        ident = source_hash[:12]
        with Image.open(io.BytesIO(raw)) as opened:
            _ensure_single_frame(opened)
            image = ImageOps.exif_transpose(opened).convert("RGB")
            image.info.clear()
            record: dict[str, object] = {
                "id": ident,
                "source": str(path.relative_to(source)),
                "sourceSha256": source_hash,
                "sourceDimensions": list(image.size),
            }
            for label, width, cap in [
                ("desktop", 1920, 600000),
                ("mobile", 960, 220000),
            ]:
                _add_derivative(
                    SceneContext(record, manifest, dest, image, path, ident),
                    label,
                    width,
                    cap,
                )
            preview = image.copy()
            preview.thumbnail((48, 48), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            preview.save(buf, format="WEBP", quality=25, method=6)
            tiny = base64.b64encode(buf.getvalue()).decode()

            def url(key: str) -> str:
                item = manifest[key]
                return "/-/quiet-mono/v1/" + item["sha256"][:12] + "-" + Path(item["path"]).name

            def layer(label: str, record: dict[str, object] = record, tiny: str = tiny) -> str:
                webp_key = cast("str", record[label])
                avif_key = cast("str", record[label + "Avif"])
                return (
                    "background-image:url('"
                    + url(webp_key)
                    + "'),url('data:image/webp;base64,"
                    + tiny
                    + "')!important;"
                    + "background-image:image-set(url('"
                    + url(avif_key)
                    + "') type('image/avif'),url('"
                    + url(webp_key)
                    + "') type('image/webp')),url('data:image/webp;base64,"
                    + tiny
                    + "')!important;"
                )

            css = (
                "/* Reviewed scene "
                + ident
                + "; same-photo inline preview, no script. */\nbody::before{--qm-scene:"
                + ident
                + ";"
                + layer("desktop")
                + "}\n@media(max-width:700px){body::before{"
                + layer("mobile")
                + "}}\n"
            )
            css_name = "nature-" + ident + ".css"
            (dest / css_name).write_text(css)
            css_key = "NATURE_" + ident.upper() + "_CSS"
            manifest[css_key] = {
                "path": "nature/" + css_name,
                "sha256": hashlib.sha256(css.encode()).hexdigest(),
            }
            record["sceneCss"] = css_key
            record["previewBytes"] = len(buf.getvalue())
            record["sceneCssBytes"] = len(css.encode())
            photos.append(record)
    (output / "assets.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (output / "nature.json").write_text(json.dumps(collection, indent=2) + "\n")
    print(
        json.dumps(
            {
                "photos": len(photos),
                "derivativeBytes": sum(
                    cast("int", p["desktopBytes"])
                    + cast("int", p["mobileBytes"])
                    + cast("int", p["desktopAvifBytes"])
                    + cast("int", p["mobileAvifBytes"])
                    for p in photos
                ),
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "deploy/authentik/quiet-mono",
    )
    args = parser.parse_args()
    build(args.source, args.output)
