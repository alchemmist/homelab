import os
from typing import TextIO

DURATION: float

def smooth(value: float) -> float: ...
def portrait_frame(
    sample: dict[str, object], colors: list[list[list[int]]], seconds: float
) -> list[str]: ...
def play(
    initial: str,
    final: str,
    sample: dict[str, object],
    colors: list[list[list[int]]],
    geometry: os.terminal_size,
    output: TextIO,
) -> bool: ...
