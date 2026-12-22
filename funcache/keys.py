"""Cache keys that never collide and are the same in every process."""
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from enum import Enum
from hashlib import sha256
from types import FunctionType
from uuid import UUID
from zoneinfo import ZoneInfo

from django.db.models import Model

# Compared with type(value), never isinstance(): a subclass may override
# __repr__ or carry state of its own, so it is not identifiable.
REPR_TYPES = {type(None), bool, float, complex, str, bytes, Decimal, UUID, date, timedelta}


class Unidentifiable(Exception):
    """An argument has no reliable identity. `kind` is its type."""

    def __init__(self, kind):
        super().__init__(kind.__qualname__)
        self.kind = kind


def make_key(*parts):
    """Return a short key, valid for every cache backend, from strings."""
    # surrogatepass: a lone surrogate in a name must not raise.
    digest = sha256(_join("key", *parts).encode("utf-8", "surrogatepass"))
    return f"funcache:{digest.hexdigest()}"


def encode_call(args, kwargs):
    """Encode the arguments of a call, or raise Unidentifiable."""
    return _join(
        "call",
        _join("args", *map(_encode_argument, args)),
        _join("kwargs", *sorted(
            _join("item", _encode_argument(name), _encode_argument(value))
            for name, value in kwargs.items()
        )),
    )


def _join(tag, *parts):
    # The length prefixes keep ("a", "b") and ("ab",) apart.
    return f"{tag}({''.join(f'{len(part)}:{part}' for part in parts)})"


def _encode_argument(value):
    try:
        return _encode(value)
    except Unidentifiable:
        raise
    except Exception as error:
        # A self-containing list (RecursionError), a lazy object that fails...
        # Building a key must not break a call that works without the cache.
        raise Unidentifiable(type(value)) from error


def _encode(value):
    kind = type(value)
    tag = kind.__name__
    if kind in REPR_TYPES:
        return _join(tag, repr(value))
    if kind is int:
        return _join(tag, hex(value))  # repr() refuses integers over 4300 digits
    if kind in (list, tuple):
        return _join(tag, *map(_encode, value))
    if kind in (set, frozenset):
        return _join(tag, *sorted(map(_encode, value)))
    if kind is dict:
        return _join(tag, *sorted(
            _join("item", _encode(key), _encode(item)) for key, item in value.items()
        ))
    if kind in (datetime, time):
        # The repr of a tzinfo may contain an address: encode it apart.
        return _join(tag, repr(value.replace(tzinfo=None)), _encode(value.tzinfo))
    if kind is timezone:
        return _join(tag, _encode(value.utcoffset(None)), _encode(value.tzname(None)))
    if kind is ZoneInfo and value.key is not None:
        return _join(tag, _encode(value.key))
    # isinstance() from here on: it sees through SimpleLazyObject (request.user).
    if isinstance(value, Enum):
        # A flag without any bit set has no name.
        member = value._value_ if value._name_ is None else value._name_
        return _join("enum", _encode_named(value.__class__), _encode(member))
    if isinstance(value, Model):
        return _encode_instance(value)
    if isinstance(value, (type, FunctionType)):
        return _encode_named(value)
    raise Unidentifiable(kind)


def _encode_instance(instance):
    pk = instance.pk
    # An unsaved instance may have a pk (UUID default) that says nothing of its
    # content. A deleted one has none: None, or a tuple of None if composite.
    if instance._state.adding or pk is None or (isinstance(pk, tuple) and None in pk):
        raise Unidentifiable(type(instance))
    return _join(
        "model", _encode(instance._meta.label), _encode(instance._state.db), _encode(pk)
    )


def _encode_named(value):
    """Encode a class or a function by its import path."""
    module, name = value.__module__, value.__qualname__
    if "<" in name:  # <lambda>, <locals>
        raise Unidentifiable(type(value))
    if module in sys.modules:
        # Generated classes and wrapped functions can bear the name of another.
        found = sys.modules[module]
        for part in name.split("."):
            found = getattr(found, part, None)
        if found is not value:
            raise Unidentifiable(type(value))
    return _join("named", _encode(module), _encode(name))
