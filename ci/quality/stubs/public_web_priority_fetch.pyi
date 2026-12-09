"""Typed mirror of tools/public_web_dns/fetch.py as the renderer's installed seam.

The public-web-priority playbook installs fetch.py as the libexec module
public_web_priority_fetch.py; the renderer imports it under that installed
name, so this stub carries the reviewed signature of answers().
"""

def answers(local: dict[str, str], owners: dict[str, str]) -> dict[str, str]: ...
