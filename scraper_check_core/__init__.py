"""An "Are you human?" page for the visitors who look like scrapers, and only for them."""
from .core import WHY, ScraperCheck
from .request import Answer, Request
from .settings import SettingsError, from_file
from .store import MemoryStore, RedisStore
from .updating import Refused

__version__ = "0.1.0"
__all__ = ["WHY", "Answer", "MemoryStore", "RedisStore", "Refused", "Request", "ScraperCheck", "SettingsError", "from_file"]
