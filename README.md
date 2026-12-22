# Django FunCache

Function-level caching for Django, with keys based on the arguments and results invalidated when your models change.

## Features

- Function-level caching with parameter-based cache keys
- Automatic invalidation when a model is saved or deleted, across all your processes

## Installation

```bash
# Using pip
pip install django-funcache
```

```bash
# Using uv
uv add django-funcache
```

Add to your `INSTALLED_APPS`:

```python
INSTALLED_APPS = [
    ...
    'funcache',
    ...
]
```

## Usage

### Function Caching

Pass the model (or models) a function depends on as `key_prefix`. Its cached results are dropped when one of these models is saved or deleted.

```python
from funcache import func_cache

# Depends on one model
@func_cache(key_prefix='my_model')
def expensive_function(param1, param2):
    # Function code here
    return result

# Depends on several models
@func_cache(key_prefix=['my_model1', 'my_model2'])
def other_expensive_function(param1, param2):
    # Function code here
    return result
```

Case and underscores are ignored: `'my_model'` and `'MyModel'` both refer to the `MyModel` class.

### Invalidation

The `funcache` app listens to Django's `post_save` and `post_delete` signals and invalidates when the transaction commits. The state lives in the Django cache, so use a cache shared by all your processes (Redis, Memcached, database...). With `LocMemCache`, each process only sees its own invalidations.

Some writes do not send these signals:

- `bulk_create()`, `bulk_update()` and `QuerySet.update()`;
- many-to-many changes, and `add()`, `remove()` or `clear()` on a reverse foreign key;
- rows changed by the deletion of another one, with `on_delete=SET_NULL` for example.

Invalidate by hand after them, once the transaction is committed:

```python
from django.db import transaction
from funcache import invalidate_model

MyModel.objects.filter(active=False).update(archived=True)
transaction.on_commit(lambda: invalidate_model('my_model'))
```

Good to know:

- Inside a transaction, cached functions can return the previous result until the commit. Avoid calling one after a write in the same transaction: if it was not cached yet, its uncommitted result is stored, and a rollback does not remove it before the timeout.
- If one of your own `transaction.on_commit()` callbacks raises, Django skips the ones registered after it, including the invalidation. Register it with `robust=True`, or after the writes.
- With the `REPEATABLE READ` isolation level, a long transaction can store a result computed from older data. Django's defaults for PostgreSQL and MySQL (`READ COMMITTED`) are not affected.
- With autocommit turned off, invalidation happens at each write, before your commit: call `invalidate_model()` again after it.
- In a Django `TestCase`, use `captureOnCommitCallbacks(execute=True)`.
- Saving a proxy or a multi-table child also invalidates its parent model, but not the other way round: name the parent in `key_prefix`.
- Functions created by a factory (same module, same qualified name) share their cached results. Pass what makes them different as an argument.
- Because the app listens to `post_delete` for all models, `QuerySet.delete()` loads the objects before deleting them instead of using Django's fast delete. Delete very large tables (over 100,000 rows) in batches.

### Arguments

Results are cached per function and per arguments. Supported arguments are basic Python types (not their subclasses), dates, `Decimal`, `UUID`, enums, containers of these, and saved model instances (identified by their primary key). With any other argument, such as a request or a queryset, the function runs without cache and a `RuntimeWarning` is emitted.

## Settings

You can customize the cache timeout:

```python
# In settings.py
CACHE_TIMER = 1800  # 30 MINUTES (default is 1800 seconds/30 minutes)
```

## Compatibility

Requires Python 3.13+ and Django 5.1.8+. Tested with Django 5.1, 5.2, 6.0 and 6.1.

## Development

```bash
python -m django test --settings=tests.settings
```

## License

MIT
