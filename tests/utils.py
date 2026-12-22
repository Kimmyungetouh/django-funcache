"""Helpers shared by the funcache tests."""
from funcache import func_cache


def saved(model, **fields):
    """Return an instance that looks loaded from the database."""
    instance = model(**fields)
    instance._state.adding = False
    return instance


def counted(key_prefix=None, *, name="compute", module=__name__):
    """Return a cached function and the list of its real calls.

    The function returns the number of the call that produced the value. Two
    functions of one test must differ by `name` or `module`.
    """
    calls = []

    def compute(*args, **kwargs):
        calls.append((args, kwargs))
        return len(calls)

    compute.__module__ = module
    compute.__name__ = name
    compute.__qualname__ = name
    return func_cache(key_prefix)(compute), calls
