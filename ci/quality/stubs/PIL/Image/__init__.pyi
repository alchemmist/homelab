# Reviewed typed surface of the pinned Pillow image library.
#
# Pillow ships only with the authwall runtime image (services/authwall/Dockerfile
# installs the pinned pillow), so the repository venv never has the library's real
# types for mypy to read. This stub declares only the surface the checked repository
# modules use, follows the reviewed ci/quality/stubs/psycopg precedent, and ships no
# runtime code: Pillow stays a real runtime dependency installed in the image, never
# here.
#
# Pillow does advertise itself as typed (it ships py.typed), but its annotations live
# inline in Image.py; only the eight _imaging* C-extension modules carry .pyi files.
# Pointing mypy_path at a real Pillow install was measured and is wrong here: it drops
# the vendor's own `Explicit "Any" is not allowed` findings into the owned tree.
#
# `Any` appears nowhere. Where Pillow takes or returns arbitrary metadata the caller
# must narrow, the parameter is object; the WebP writer options the gallery passes are
# declared by name instead of Pillow's own `**params: Any`.

from collections.abc import Sequence
from io import IOBase
from os import PathLike
from types import TracebackType
from typing import Self

from PIL import ImageFilter

type StrOrBytesPath = str | bytes | PathLike[str] | PathLike[bytes]

# Pillow's own spelling is `StrOrBytesPath | IO[bytes]`; IOBase is the concrete base of
# every seekable binary stream (BytesIO included) that the gate can index, and every
# gallery call passes a BytesIO.
type Destination = StrOrBytesPath | IOBase

class Resampling(int):
    # Pillow's IntEnum of resize filters, declared as the int it subclasses so a
    # member stays assignable to Pillow's own `resample: int | None` parameter.
    # Members are the six the checked modules can ask for; the pinned library also
    # offers MKS2013/MKS2021, which nothing here uses.

    NEAREST: int
    BOX: int
    BILINEAR: int
    HAMMING: int
    BICUBIC: int
    LANCZOS: int

class Exif:
    # The one Exif reader the gallery uses; Pillow's own mapping values are Any.

    def get(self, key: int | str, default: object = ...) -> object:
        # Read one EXIF tag, or default when the tag is absent.
        ...

class Image:
    # An opened image: the gallery reads its geometry and metadata, derives sized
    # copies, and encodes each one to WebP.

    width: int
    height: int
    size: tuple[int, int]
    mode: str
    format: str | None
    n_frames: int
    info: dict[str | tuple[int, int], object]

    def __enter__(self) -> Self:
        # Enter the with-block the gallery opens every source image in; Pillow returns
        # the same image, so Self is the accurate return.
        ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_traceback: TracebackType | None,
    ) -> None:
        # Close the underlying image file.
        ...

    @classmethod
    def open(
        cls,
        fp: Destination,
        mode: str = ...,
        formats: list[str] | tuple[str, ...] | None = ...,
    ) -> Image:
        # Open and identify an image file. Pillow exposes this as the module-level
        # PIL.Image.open(); it is declared here as a classmethod because this stub makes
        # PIL.Image a package, whose re-export would otherwise shadow the function and
        # leave no spellable type for `Image.Image` to name. The gallery always hands it
        # a BytesIO and always uses it as a context manager.
        ...

    def copy(self) -> Image:
        # Return a modifiable copy, used before in-place thumbnailing.
        ...

    def thumbnail(
        self,
        size: Sequence[float],
        resample: int = ...,
        reducing_gap: float | None = ...,
    ) -> None:
        # Resize this image in place to fit inside size, keeping its aspect ratio.
        ...

    def filter(self, filter: ImageFilter.Filter) -> Image:
        # Apply a filter kernel and return the result.
        ...

    def getbands(self) -> tuple[str, ...]:
        # Name one band per image channel, which is how the gallery spots alpha.
        ...

    def tobytes(self, encoder_name: str = ..., *args: object) -> bytes:
        # Return raw pixel bytes, which the steward encoder pipes to ffmpeg.
        ...

    def getexif(self) -> Exif:
        # Return the EXIF reader for this image.
        ...

    def convert(
        self,
        mode: str | None = ...,
        matrix: object = ...,
        dither: int = ...,
    ) -> Image:
        # Return a copy in the requested colour space.
        ...

    def resize(
        self,
        size: Sequence[float],
        resample: int | None = ...,
        box: tuple[float, float, float, float] | None = ...,
        reducing_gap: float | None = ...,
    ) -> Image:
        # Return a resampled copy at the requested pixel size.
        ...

    def save(
        self,
        fp: Destination,
        format: str | None = ...,
        lossless: bool = ...,
        exact: bool = ...,
        method: int = ...,
        quality: int | None = ...,
        icc_profile: object = ...,
        speed: int = ...,
    ) -> None:
        # Encode the image; only the WebP options the gallery sets are declared. All of
        # them stay positional-or-keyword, because Pillow spells `format` that way and
        # declares the rest through **params, which accepts either spelling. Making any
        # of them keyword-only here would reject responsive.py's own
        # `save(buf, WEBP_FORMAT, lossless=True, ...)`, which is valid Pillow.
        ...

def frombytes(mode: str, size: Sequence[int], data: bytes) -> Image:
    # Pillow's module-level raw-image factory: build an image from a flat byte buffer.
    # Only the shape check-llm-vision's noise-bitmap path uses is declared.
    ...

def new(mode: str, size: Sequence[int], color: object = ...) -> Image:
    # Create a fresh image in the given mode, filled with the given colour. The
    # authwall tests call it with a flat RGB tuple to synthesise PNG uploads; the
    # gallery itself never creates images, so colour stays the untyped parameter.
    ...

def open(
    fp: Destination,
    mode: str = ...,
    formats: list[str] | tuple[str, ...] | None = ...,
) -> Image:
    # Pillow's module-level factory, PIL.Image.open(). Named exactly as Pillow names it
    # even though it shadows the builtin: a stub that renamed it would stop matching the
    # import the gallery writes. Declared alongside the identical Image.open classmethod
    # because callers reach it through the PIL.Image package, whose own attribute table
    # wins over the re-exported Image class.
    ...
