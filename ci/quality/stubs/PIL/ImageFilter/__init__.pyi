# Reviewed typed surface of the pinned Pillow ImageFilter module.
#
# See the sibling PIL/__init__.pyi for why a stub is needed at all. Declares the one
# filter the gallery applies, spelled as the pinned pillow spells it.

from PIL.Image import Image

class Filter:
    # Pillow's abstract base for anything Image.filter() accepts.

    def filter(self, image: Image) -> Image:
        # Apply this filter to image and return the result.
        ...

class MultibandFilter(Filter):
    # Pillow's marker base for filters that visit every band of an image.
    ...

class GaussianBlur(MultibandFilter):
    # Box-filter approximation of a Gaussian kernel, applied to a thumbnail so a
    # small preview keeps no sharp detail of the original.

    def __init__(self, radius: float | tuple[float, float]) -> None:
        # Record the kernel standard deviation, per axis or shared.
        ...
