"""Invalidation of cached results by model writes."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.core.cache.backends.locmem import LocMemCache
from django.db import transaction
from django.test import TestCase, TransactionTestCase, override_settings

import funcache
from funcache import func_cache
from tests.models import ChildModel, MyModel, MyModelProxy, RelatedModel
from tests.utils import counted, saved

ROOT = Path(__file__).resolve().parent.parent
FILE_CACHE = "django.core.cache.backends.filebased.FileBasedCache"


@func_cache(None)
def producer_pid(*args):
    """Module level, so that two processes share its identity."""
    return os.getpid()


def shared_arguments():
    return ({"alpha", "beta", "gamma"}, {"k": (1, "é")}, saved(MyModel, pk=1, name=str(os.getpid())))


class BrokenWritesCache(LocMemCache):
    """A cache that can be read but not written."""

    def _fail(self, *args, **kwargs):
        raise ConnectionError("cache is down")

    add = set = set_many = touch = incr = delete = delete_many = _fail


class RefusedWritesCache(LocMemCache):
    """A cache that reports failed writes instead of raising, like Memcached."""

    def set_many(self, data, *args, **kwargs):
        return list(data)


class CountingCache(LocMemCache):
    """A cache that counts its writes."""

    writes = 0

    def set(self, *args, **kwargs):
        CountingCache.writes += 1
        return super().set(*args, **kwargs)


BROKEN_CACHES = {"default": {"BACKEND": f"{__name__}.BrokenWritesCache"}}
REFUSING_CACHES = {"default": {"BACKEND": f"{__name__}.RefusedWritesCache"}}
COUNTING_CACHES = {"default": {"BACKEND": f"{__name__}.CountingCache"}}


class Rollback(Exception):
    pass


class InvalidationTestCase(TransactionTestCase):
    def setUp(self):
        cache.clear()

    def cached(self, key_prefix="my_model", **kwargs):
        """A function already in the cache, and the list of its real calls."""
        compute, calls = counted(key_prefix, **kwargs)
        compute()
        compute()
        self.assertEqual(len(calls), 1)
        return compute, calls

    def assert_recomputed(self, compute):
        self.assertEqual((compute(), compute()), (2, 2))

    def assert_still_cached(self, compute):
        self.assertEqual(compute(), 1)


class SignalTests(InvalidationTestCase):
    def test_creating_a_row_invalidates(self):
        compute, _ = self.cached("MyModel")
        MyModel.objects.create(name="a")
        self.assert_recomputed(compute)

    def test_updating_a_row_with_save_invalidates(self):
        row = MyModel.objects.create(name="a")
        compute, _ = self.cached()
        row.name = "b"
        row.save()
        self.assert_recomputed(compute)

    def test_instance_delete_invalidates(self):
        row = MyModel.objects.create()
        compute, _ = self.cached()
        row.delete()
        self.assert_recomputed(compute)

    def test_queryset_delete_invalidates(self):
        MyModel.objects.create()
        compute, _ = self.cached()
        MyModel.objects.all().delete()
        self.assert_recomputed(compute)

    def test_cascade_delete_invalidates_the_child_model(self):
        parent = MyModel.objects.create()
        RelatedModel.objects.create(parent=parent)
        compute, _ = self.cached("related_model")
        parent.delete()
        self.assert_recomputed(compute)

    def test_writing_a_subclass_invalidates_the_parent_model(self):
        for model in (MyModelProxy, ChildModel):
            with self.subTest(model=model.__name__, write="save"):
                cache.clear()
                compute, _ = self.cached()
                row = model.objects.create()
                self.assert_recomputed(compute)
            with self.subTest(model=model.__name__, write="delete"):
                cache.clear()
                compute, _ = self.cached()
                row.delete()
                self.assert_recomputed(compute)


class KeyPrefixTests(InvalidationTestCase):
    def test_every_spelling_of_the_model_name_matches(self):
        for spelling in ("my_model", "MyModel", "mymodel", "MY_MODEL"):
            with self.subTest(spelling):
                cache.clear()
                compute, _ = self.cached(spelling)
                MyModel.objects.create()
                self.assert_recomputed(compute)

    def test_any_model_of_a_collection_invalidates(self):
        parent = MyModel.objects.create()
        writes = {
            "MyModel": lambda: MyModel.objects.create(),
            "RelatedModel": lambda: RelatedModel.objects.create(parent=parent),
        }
        names = ["my_model", "related_model"]
        for collection in (names, tuple(names), set(names)):
            for model, write in writes.items():
                with self.subTest(type=type(collection).__name__, written=model):
                    cache.clear()
                    compute, _ = self.cached(collection)
                    write()
                    self.assert_recomputed(compute)

    def test_prefixes_that_name_no_written_model_stay_cached(self):
        for key_prefix in (None, "", [], (), set(), "test", "model", "related_model"):
            with self.subTest(key_prefix=key_prefix):
                cache.clear()
                compute, _ = self.cached(key_prefix)
                row = MyModel.objects.create()
                row.delete()
                self.assert_still_cached(compute)


class TransactionTests(InvalidationTestCase):
    databases = frozenset({"default", "other"})

    def test_nothing_is_invalidated_before_the_commit(self):
        compute, _ = self.cached()
        with transaction.atomic():
            MyModel.objects.create()
            self.assert_still_cached(compute)
        self.assert_recomputed(compute)

    def test_commit_of_a_non_default_database_is_awaited(self):
        compute, _ = self.cached()
        with transaction.atomic(using="other"):
            MyModel.objects.using("other").create()
            self.assert_still_cached(compute)
        self.assert_recomputed(compute)

    def test_rollback_does_not_invalidate(self):
        compute, _ = self.cached()
        with self.assertRaises(Rollback), transaction.atomic():
            MyModel.objects.create()
            raise Rollback
        self.assert_still_cached(compute)

    def test_write_during_the_computation_does_not_leave_a_stale_result(self):
        @func_cache("my_model")
        def count_rows():
            count = MyModel.objects.count()
            if not count:
                MyModel.objects.create()  # a concurrent write, after the read
            return count

        self.assertEqual(count_rows(), 0)
        self.assertEqual(count_rows(), 1)

    def test_save_with_autocommit_off_invalidates_immediately(self):
        compute, _ = self.cached()
        transaction.set_autocommit(False)
        try:
            MyModel.objects.create()
            self.assert_recomputed(compute)
        finally:
            transaction.rollback()
            transaction.set_autocommit(True)


    def test_immediate_invalidation_does_not_cancel_the_one_of_the_commit(self):
        compute, _ = self.cached()
        transaction.set_autocommit(False)
        try:
            with transaction.atomic():
                MyModel.objects.create()  # invalidates at the commit
            MyModel.objects.create()  # invalidates now
            self.assert_recomputed(compute)  # as another process would do
            transaction.commit()
        finally:
            transaction.set_autocommit(True)
        self.assertEqual(compute(), 3)


class BulkWriteTests(InvalidationTestCase):
    """The writes of one transaction invalidate each model once."""

    def assert_writes(self, expected, function):
        with override_settings(CACHES=COUNTING_CACHES):
            CountingCache.writes = 0
            function()
            self.assertEqual(CountingCache.writes, expected)

    def test_saves_in_one_transaction_write_one_token_per_model(self):
        def save_rows():
            with transaction.atomic():
                for _ in range(5):
                    RelatedModel.objects.create(parent=MyModel.objects.create())

        self.assert_writes(2, save_rows)

    def test_queryset_delete_writes_one_token(self):
        MyModel.objects.bulk_create([MyModel() for _ in range(5)])
        self.assert_writes(1, MyModel.objects.all().delete)

    def test_each_transaction_invalidates(self):
        for _ in range(2):
            cache.clear()
            compute, _ = self.cached()
            with transaction.atomic():
                MyModel.objects.create()
            self.assert_recomputed(compute)

    def test_rolled_back_savepoint_does_not_hide_the_other_writes(self):
        def write():
            MyModel.objects.create()

        def write_and_roll_back():
            with self.assertRaises(Rollback), transaction.atomic():
                write()
                raise Rollback

        for steps in ((write, write_and_roll_back), (write_and_roll_back, write)):
            with self.subTest([step.__name__ for step in steps]):
                cache.clear()
                compute, _ = self.cached()
                with transaction.atomic():
                    for step in steps:
                        step()
                self.assert_recomputed(compute)

    def test_transaction_after_a_rollback_invalidates(self):
        compute, _ = self.cached()
        with self.assertRaises(Rollback), transaction.atomic():
            MyModel.objects.create()
            raise Rollback
        with transaction.atomic():
            MyModel.objects.create()
        self.assert_recomputed(compute)


class CaptureOnCommitTests(TestCase):
    """The way the README tells users to test their own code."""

    def test_captured_callbacks_invalidate_after_earlier_writes(self):
        cache.clear()
        MyModel.objects.create()  # its callback never runs
        compute, _ = counted("my_model")
        for expected in (1, 2, 3):
            self.assertEqual((compute(), compute()), (expected, expected))
            with self.captureOnCommitCallbacks(execute=True):
                MyModel.objects.create()


class CacheOutageTests(InvalidationTestCase):
    def test_refused_invalidation_is_reported(self):
        from funcache import invalidate_model

        with override_settings(CACHES=REFUSING_CACHES):
            with self.assertRaises(RuntimeError):
                invalidate_model("my_model")
            with self.assertLogs(level="WARNING"):
                MyModel.objects.create()
        self.assertEqual(MyModel.objects.count(), 1)

    def test_save_survives_a_broken_cache(self):
        with override_settings(CACHES=BROKEN_CACHES), self.assertLogs(level="WARNING"):
            MyModel.objects.create()
        self.assertEqual(MyModel.objects.count(), 1)

    def test_save_with_autocommit_off_survives_a_broken_cache(self):
        with override_settings(CACHES=BROKEN_CACHES):
            transaction.set_autocommit(False)
            try:
                with self.assertLogs(level="WARNING"):
                    MyModel.objects.create()
                transaction.commit()
            finally:
                transaction.set_autocommit(True)
        self.assertEqual(MyModel.objects.count(), 1)


class SettingsTests(InvalidationTestCase):
    def test_nothing_is_written_to_settings(self):
        with override_settings():
            for name in ("CACHE_TIMER", "INVALIDATE_CACHE_REGISTRY"):
                if hasattr(settings, name):
                    delattr(settings, name)
            before = set(dir(settings))
            compute, _ = counted("my_model")
            compute()
            MyModel.objects.create().delete()
            compute()
            self.assertEqual(set(dir(settings)) - before, set())


class CrossProcessTests(InvalidationTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.location = directory.name
        config = {"BACKEND": FILE_CACHE, "LOCATION": self.location}
        override = override_settings(CACHES={"default": config})
        override.enable()
        self.addCleanup(override.disable)

    def run_elsewhere(self, code):
        """Run `code` in another process sharing the cache, not the database."""
        env = os.environ | {
            "DJANGO_SETTINGS_MODULE": "tests.settings",
            "FUNCACHE_TEST_CACHE_BACKEND": FILE_CACHE,
            "FUNCACHE_TEST_CACHE_LOCATION": self.location,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "random",
        }
        process = subprocess.run(
            [sys.executable, "-c", f"import django; django.setup()\n{code}"],
            check=False,
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_save_in_another_process_invalidates(self):
        compute, _ = self.cached()
        self.run_elsewhere(
            "from django.db import connection\n"
            "from tests.models import MyModel\n"
            "with connection.schema_editor() as editor:\n"
            "    editor.create_model(MyModel)\n"
            "MyModel.objects.create(name='elsewhere')\n"
        )
        self.assert_recomputed(compute)

    def test_keys_are_the_same_in_another_process(self):
        self.run_elsewhere(
            "from tests.test_invalidation import producer_pid, shared_arguments\n"
            "producer_pid(*shared_arguments())\n"
        )
        self.assertNotEqual(producer_pid(*shared_arguments()), os.getpid())


class PublicApiTests(InvalidationTestCase):
    def test_invalidate_model_after_bulk_create(self):
        from funcache import invalidate_model

        compute, _ = self.cached()
        MyModel.objects.bulk_create([MyModel(name="a")])
        self.assert_still_cached(compute)
        invalidate_model("my_model")
        self.assert_recomputed(compute)

    def test_invalidate_model_after_queryset_update(self):
        from funcache import invalidate_model

        MyModel.objects.create(name="a")
        compute, _ = self.cached()
        MyModel.objects.update(name="b")
        self.assert_still_cached(compute)
        invalidate_model("MyModel")
        self.assert_recomputed(compute)

    def test_invalidate_model_acts_now_even_inside_a_transaction(self):
        from funcache import invalidate_model

        compute, _ = self.cached()
        with transaction.atomic():
            invalidate_model("mymodel")
            self.assert_recomputed(compute)

    def test_cache_key_register_is_gone(self):
        self.assertFalse(hasattr(funcache, "cache_key_register"))
