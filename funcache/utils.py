# For Python 2/3 compatibility
from __future__ import absolute_import, division, print_function, unicode_literals

try:
    # Python 3
    from typing import Any, Callable, Union, List
except ImportError:
    # Python 2 - define dummy types
    Any = Callable = Union = List = None

import warnings
from functools import wraps
from uuid import uuid4

from django.conf import settings
from django.core.cache import cache

from funcache.keys import Unidentifiable, encode_call, make_key

MISSING = object()


def get_cache_timer():
    """Get cache timeout from settings or the default."""
    return getattr(settings, "CACHE_TIMER", 1800)


def invalidate_model(name):
    """
    Forget every cached result that depends on a model, right now.

    Call it after bulk_create() or QuerySet.update(), which send no signal.
    `name` takes the same values as the `key_prefix` of func_cache.
    """
    tokens = {key: _new_token() for key in _token_keys(name)}
    # Some backends report a failed write instead of raising.
    if cache.set_many(tokens, timeout=None):
        raise RuntimeError(f"The cache refused to invalidate {name!r}")


def func_cache(key_prefix):
    """
    Cache the results of a function, for each set of arguments.

    `key_prefix` is the name, or a list of names, of the models whose writes
    invalidate the results: "my_model" and "MyModel" are the same name.
    """
    token_keys = _token_keys(key_prefix)

    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            try:
                call = encode_call(args, kwargs)
            except Unidentifiable as error:
                call = None
                warnings.warn(
                    f"{func.__qualname__}() was not cached: funcache cannot "
                    f"identify an argument of type {error.kind.__qualname__}",
                    RuntimeWarning,
                    stacklevel=2,
                )
            if call is None:
                return func(*args, **kwargs)

            # Read the tokens before calling func: if a model is written
            # meanwhile, the stale result is stored under a key nobody reads.
            tokens = _read_tokens(token_keys)
            cache_key = make_key(func.__module__, func.__qualname__, call, *tokens)
            result = cache.get(cache_key, MISSING)
            if result is MISSING:
                result = func(*args, **kwargs)
                cache.set(cache_key, result, get_cache_timer())
            return result
        return wrapper
    return decorator


def _token_keys(names):
    """Return the cache key of the version token of each named model."""
    names = [names] if isinstance(names, str) else names or []
    normalized = {name.replace("_", "").lower() for name in names if name}
    return [make_key("model", name) for name in sorted(normalized)]


def _new_token():
    # Not a counter: once evicted, it would restart and revive old results.
    return uuid4().hex


def _read_tokens(keys):
    """Return the current token of each key, creating the missing ones."""
    found = cache.get_many(keys) if keys else {}
    return [
        found.get(key) or cache.get_or_set(key, _new_token, timeout=None)
        for key in keys
    ]
