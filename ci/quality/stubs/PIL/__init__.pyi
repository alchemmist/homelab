# Typed stub of the `PIL` package namespace for the quality gate.
#
# The authwall gallery imports Pillow, which services/authwall/Dockerfile pins at
# `pillow==13.0.0`. The gate's own venv never installs it, so strict mypy reports
# `import-not-found` and every function in responsive.py and optimize.py then
# degrades into an unannotated-def / no-any-unimported cascade.
#
# Pillow does advertise itself as typed (it ships `py.typed`), but its actual
# annotations live inline in `Image.py`; only the eight `_imaging*` C-extension
# modules carry `.pyi` files. Pointing `mypy_path` at a real Pillow install was
# tried and is wrong here: it drops the vendor's own `Explicit "Any" is not
# allowed` findings into the owned tree, which is suppression by another route.
#
# So this mirrors only the surface the repo calls, spelled exactly as Pillow 13.0.0
# spells it (verified against the installed source), in the same reviewed shape as
# the boto3/botocore stubs next door. A future call that drifts off that surface
# becomes a type error rather than quietly typing as Any.
#
# The `as` re-exports are load-bearing: the gate runs with `--no-implicit-reexport`
# and callers write `from PIL import Image`, which must resolve to the *module*
# `PIL.Image`, not to the `Image` class that module defines.

from PIL import Image as Image
from PIL import ImageDraw as ImageDraw
from PIL import ImageFilter as ImageFilter
from PIL import ImageFont as ImageFont
from PIL import ImageOps as ImageOps

__version__: str
