# Changelog

## 0.2.0 - 2026-12-22

Version 0.1.0 makes `save()` raise a `NameError` on any model a cached function depends on. Upgrade.

### Fixed

- Saving a model no longer raises, even when the cache is down.
- Deleting a row invalidates the results that depend on its model.
- `key_prefix='my_model'`, the form shown in the README, now matches `MyModel`.
- Different calls no longer share a result: `f(1)` and `f('1')`, functions of the same name in two modules, model instances with the same `__str__`.
- Invalidation works across processes that share a cache.
- `None` results are cached.

### Added

- `invalidate_model()`, for the writes that send no signal, such as `bulk_create()` and `QuerySet.update()`.

### Changed

- A function called with an argument that cannot be identified (request, queryset, arbitrary object) runs without cache and emits a `RuntimeWarning`.
- `build` and `twine` are no longer installed with the package.

### Removed

- `cache_key_register()` and `settings.INVALIDATE_CACHE_REGISTRY`.
