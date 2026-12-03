# Reviewed typed surface of the pinned Pillow ImageOps module.
#
# See the sibling PIL/__init__.pyi for why a stub is needed at all. Signatures mirror
# the pillow version the authwall Dockerfile pins, cross-checked against the installed
# source, and declare only the two operations the gallery calls.

from collections.abc import Sequence

from PIL.Image import Image

class Transpose:
    # Pillow's IntEnum of EXIF orientation operations, declared as the int it
    # subclasses so it stays assignable to Pillow's own int parameters.

    FLIP_LEFT_RIGHT: int
    FLIP_TOP_BOTTOM: int
    ROTATE_90: int
    ROTATE_180: int
    ROTATE_270: int
    TRANSPOSE: int
    TRANSVERSE: int

def exif_transpose(image: Image, *, in_place: bool = ...) -> Image:
    # Return the image re-oriented to its EXIF orientation tag. Pillow overloads this
    # on `in_place` to return None when transposing in place; the gallery never does,
    # so only the copying spelling is declared.
    ...

def fit(
    image: Image,
    size: Sequence[float],
    method: int = ...,
    bleed: float = ...,
    centering: tuple[float, float] = ...,
) -> Image:
    # Return the image resized and centre-cropped to exactly fill size.
    ...
