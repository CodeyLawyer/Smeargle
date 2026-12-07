"""Smeargle: read-only MCP server for Swiss IGE decisions and guidelines."""
from importlib.metadata import PackageNotFoundError, version as _version

try:
    __version__ = _version("smeargle")
except PackageNotFoundError:  # source tree without installed metadata
    __version__ = "0+unknown"
