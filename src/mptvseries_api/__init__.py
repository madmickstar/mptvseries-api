"""mptvseries_api — MP-TVSeries metadata proxy: TheTVDB v1 API in, TVDB v4 or TMDb (+ fanart.tv) out.

Public surface is intentionally tiny; everything else lives in submodules.
"""

from __future__ import annotations

__version__ = "0.6.0"

from .app import create_app
from .config import Settings, get_settings

__all__ = ["Settings", "__version__", "create_app", "get_settings"]
