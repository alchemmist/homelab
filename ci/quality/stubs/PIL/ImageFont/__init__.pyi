# Reviewed typed surface of PIL.ImageFont for the vision check.
#
# scripts/check-llm-vision.py only loads Pillow's default bitmap font at a
# requested pixel size and hands the opaque handle to ImageDraw.text.


class ImageFont:
    """Opaque handle to one loaded Pillow font."""


def load_default(size: int | None = ...) -> ImageFont:
    """Load Pillow's built-in bitmap font at the requested pixel size."""
    ...
