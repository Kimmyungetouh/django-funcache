import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from funcache.utils import invalidate_model

logger = logging.getLogger(__name__)


@receiver([post_save, post_delete])
def invalidate_on_write(sender, using=None, **kwargs):
    """Invalidate the written model and its parents once the write is committed."""
    # Django only signals the class that was used, but writing a proxy or a
    # multi-table child changes the rows of its parents too.
    names = tuple(
        model.__name__
        for model in sender.__mro__
        if hasattr(model, "_meta") and not model._meta.abstract
    )

    # Shared by the writes of a transaction: saving 5000 rows must not write
    # 5000 tokens. Each write keeps its own hook, because Django drops the hooks
    # of a savepoint that is rolled back.
    connection = transaction.get_connection(using)
    done = connection.__dict__.setdefault("_funcache_done", set())

    # Not a partial: Django 5.1 reads __qualname__ to log a failure.
    def invalidate():
        connection._funcache_done = set()  # the next writes are not covered
        if names not in done:
            done.add(names)
            invalidate_model(names)

    try:
        # robust: the row is already saved, a cache outage is only logged.
        transaction.on_commit(invalidate, using=using, robust=True)
    except transaction.TransactionManagementError:
        # Autocommit is off: Django cannot tell when the commit happens.
        # Not invalidate(): it would cancel the hooks that wait for that commit.
        try:
            invalidate_model(names)
        except Exception:
            logger.exception("Could not invalidate the cache of %s", names)
