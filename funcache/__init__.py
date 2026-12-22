"""Function-level caching for Django, invalidated when your models change."""

from funcache.utils import func_cache, invalidate_model

__version__ = "0.2.0"

__all__ = ["func_cache", "invalidate_model"]
