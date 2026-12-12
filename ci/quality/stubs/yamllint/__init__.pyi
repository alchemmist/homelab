"""Typed surface of yamllint the quality gate consumes.

The file-based loader in check_yaml reaches the linter through
import_module with local Protocol casts; this package only supplies the
parser submodule used for trailing-comment detection.
"""

from yamllint import parser as parser
