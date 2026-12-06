# Reviewed typed surface of PIL.ImageDraw for the vision check.
#
# Only the drawing calls scripts/check-llm-vision.py makes are declared: the
# Draw() factory, a clipping rectangle and one anchored text write.

from collections.abc import Sequence


class ImageDraw:
    """Pillow's drawing context bound to one image."""

    def rectangle(
        self,
        xy: Sequence[float],
        fill: object = ...,
        outline: object = ...,
        width: int = ...,
    ) -> None:
        """Draw a rectangle over the bound image."""
        ...

    def text(
        self,
        xy: Sequence[float],
        text: str,
        fill: object = ...,
        font: object = ...,
        anchor: str | None = ...,
    ) -> None:
        """Write one anchored text run onto the bound image."""
        ...


def Draw(im: object, mode: str | None = ...) -> ImageDraw:
    """Bind Pillow's drawing context to one image with an optional mode."""
    ...
