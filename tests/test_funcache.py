"""Tests for the funcache package."""
import time as clock
import warnings
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from enum import Enum
from unittest import mock
from uuid import UUID

from django.conf import settings
from django.core.cache import CacheKeyWarning, cache
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings

from funcache.utils import func_cache
from tests.models import MyModel, MyModelProxy, RelatedModel
from tests.utils import counted, saved


class FuncCacheTestCase(TestCase):
    def test_func_cache_decorator(self):
        """Test that func_cache correctly caches function results."""
        call_count = [0]  # Use a list to allow modification in the inner function
        
        @func_cache(key_prefix="test")
        def test_func(value):
            call_count[0] += 1
            return value * 2
        
        # First call should execute the function
        result1 = test_func(5)
        self.assertEqual(result1, 10)
        self.assertEqual(call_count[0], 1)
        
        # Second call with same args should return cached result
        result2 = test_func(5)
        self.assertEqual(result2, 10)
        self.assertEqual(call_count[0], 1)  # Should still be 1
        
        # Call with different args should execute the function
        result3 = test_func(10)
        self.assertEqual(result3, 20)
        self.assertEqual(call_count[0], 2)


class Color(Enum):
    RED = 1
    GREEN = 2


def first_function():
    pass


def second_function():
    pass


def named_class(module):
    return type("Thing", (), {"__module__": module})


class Opaque:
    """An object funcache has no reliable way to identify."""

    def __init__(self, value):
        self.value = value


class CacheTestCase(SimpleTestCase):
    def setUp(self):
        cache.clear()


class DistinctKeyTests(CacheTestCase):
    def assert_distinct(self, first, second):
        """Each (args, kwargs) call has its own cached entry."""
        cache.clear()
        compute, _ = counted()
        results = [compute(*args, **kwargs) for args, kwargs in (first, second) * 2]
        self.assertEqual(results, [1, 2, 1, 2])

    def test_values_that_look_alike_do_not_collide(self):
        pairs = {
            "int / str": (1, "1"),
            "int / bool": (1, True),
            "int / float": (1, 1.0),
            "str / bool": ("True", True),
            "None / str": (None, "None"),
            "bytes / str": (b"a", "a"),
            "Decimal / int": (Decimal(1), 1),
            "date / str": (date(2020, 1, 2), "2020-01-02"),
            "date / datetime": (date(2020, 1, 2), datetime(2020, 1, 2)),
        }
        for label, (first, second) in pairs.items():
            with self.subTest(label):
                self.assert_distinct(((first,), {}), ((second,), {}))

    def test_separator_in_a_string_does_not_merge_arguments(self):
        self.assert_distinct((("a_b",), {}), (("a", "b"), {}))

    def test_positional_tuple_differs_from_keyword_argument(self):
        self.assert_distinct(((("a", 1),), {}), ((), {"a": 1}))

    def test_nested_containers_with_different_content_do_not_collide(self):
        pairs = {
            "list": ([1, [2, 3]], [1, [2], 3]),
            "tuple": ((1, (2,)), ((1, 2),)),
            "dict": ({"a": {"b": 1}}, {"a": {"b": "1"}}),
            "set": ({1, 2}, {"1", "2"}),
        }
        for label, (first, second) in pairs.items():
            with self.subTest(label):
                self.assert_distinct(((first,), {}), ((second,), {}))

    def test_functions_of_the_same_name_in_two_modules_do_not_collide(self):
        first, first_calls = counted(module="shop.prices")
        second, second_calls = counted(module="blog.prices")
        first(1)
        second(1)
        self.assertEqual((len(first_calls), len(second_calls)), (1, 1))

    def test_methods_of_the_same_name_in_two_classes_do_not_collide(self):
        class Shop:
            @staticmethod
            @func_cache(None)
            def total():
                return "shop"

        class Blog:
            @staticmethod
            @func_cache(None)
            def total():
                return "blog"

        self.assertEqual((Shop.total(), Blog.total()), ("shop", "blog"))

    def test_classes_of_the_same_name_in_two_modules_do_not_collide(self):
        self.assert_distinct(
            ((named_class("shop.things"),), {}), ((named_class("blog.things"),), {})
        )

    def test_different_module_level_functions_do_not_collide(self):
        self.assert_distinct(((first_function,), {}), ((second_function,), {}))

    def test_different_lambdas_never_share_a_result(self):
        @func_cache(None)
        def apply(function):
            return function()

        one, two = (lambda: 1), (lambda: 2)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            self.assertEqual((apply(one), apply(two)), (1, 2))


class SameKeyTests(CacheTestCase):
    def assert_cached(self, first, second):
        compute, calls = counted()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            compute(first)
            compute(second)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            [w for w in caught if not issubclass(w.category, CacheKeyWarning)], []
        )

    def test_supported_values_are_cached(self):
        identifier = "12345678-1234-5678-1234-567812345678"
        factories = {
            "None": lambda: None,
            "bytes": lambda: b"abc",
            "date": lambda: date(2020, 1, 2),
            "datetime": lambda: datetime(2020, 1, 2, 3, 4, tzinfo=UTC),
            "time": lambda: time(3, 4, 5),
            "timedelta": lambda: timedelta(days=1, seconds=2),
            "Decimal": lambda: Decimal("1.50"),
            "UUID": lambda: UUID(identifier),
            "Enum": lambda: Color.RED,
            "class": lambda: Opaque,
            "function": lambda: first_function,
            "nested": lambda: [(1, {"a": {2, 3}})],
        }
        for label, factory in factories.items():
            with self.subTest(label):
                cache.clear()
                self.assert_cached(factory(), factory())

    def test_different_enum_members_do_not_collide(self):
        compute, calls = counted()
        compute(Color.RED)
        compute(Color.GREEN)
        self.assertEqual(len(calls), 2)

    def test_keyword_order_does_not_matter(self):
        compute, calls = counted()
        compute(a=1, b=2)
        compute(b=2, a=1)
        self.assertEqual(len(calls), 1)

    def test_dict_order_does_not_matter(self):
        self.assert_cached({"a": 1, "b": [{"c": 2, "d": 3}]}, {"b": [{"d": 3, "c": 2}], "a": 1})

    def test_set_order_does_not_matter(self):
        # 0 and 8 collide in a small set, so insertion order changes iteration order.
        first, second = set((0, 8)), set((8, 0))  # noqa: C405
        self.assertNotEqual(list(first), list(second))
        self.assert_cached([first], [second])


class TimeZoneTests(CacheTestCase):
    def test_same_wall_clock_in_two_time_zones_does_not_collide(self):
        paris = timezone(timedelta(hours=1))
        compute, calls = counted()
        for tzinfo in (None, UTC, paris):
            compute(datetime(2026, 1, 1, 12, tzinfo=tzinfo))
            compute(time(12, tzinfo=tzinfo))
        self.assertEqual(len(calls), 6)


class ModelArgumentTests(CacheTestCase):
    def assert_calls(self, first, second, expected):
        compute, calls = counted()
        compute(first)
        compute(second)
        self.assertEqual(len(calls), expected)

    def test_two_rows_with_the_same_str_do_not_collide(self):
        self.assert_calls(saved(MyModel, pk=1, name="x"), saved(MyModel, pk=2, name="x"), 2)

    def test_same_pk_in_two_models_does_not_collide(self):
        self.assert_calls(saved(MyModel, pk=1), saved(RelatedModel, pk=1, parent_id=1), 2)

    def test_same_pk_in_two_databases_does_not_collide(self):
        first, second = saved(MyModel, pk=1, name="x"), saved(MyModel, pk=1, name="x")
        first._state.db, second._state.db = "default", "other"
        self.assert_calls(first, second, 2)

    def test_identity_ignores_str(self):
        self.assert_calls(saved(MyModel, pk=1, name="old"), saved(MyModel, pk=1, name="new"), 1)

    def test_proxy_instance_is_distinct_from_its_concrete_model(self):
        """A proxy can override what the function reads."""
        self.assert_calls(saved(MyModel, pk=1), saved(MyModelProxy, pk=1), 2)


class UnidentifiableArgumentTests(TestCase):
    def setUp(self):
        cache.clear()

    def assert_uncached(self, read, argument, change, type_name):
        """`read(argument)` is computed on every call and a warning says why."""
        calls = []

        def inspect_argument(value):
            calls.append(value)
            return read(value)

        cached = func_cache(None)(inspect_argument)
        for expected_calls in (1, 2):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                self.assertEqual(cached(argument), read(argument))
            self.assertEqual(len(calls), expected_calls)
            messages = [
                str(w.message)
                for w in caught
                if issubclass(w.category, RuntimeWarning)
                and not issubclass(w.category, CacheKeyWarning)
            ]
            self.assertTrue(
                any("inspect_argument" in m and type_name in m for m in messages),
                messages,
            )
            change()

    def test_arbitrary_object(self):
        thing = Opaque(1)
        self.assert_uncached(
            lambda o: o.value, thing, lambda: setattr(thing, "value", 2), "Opaque"
        )

    def test_unsaved_model_instance(self):
        row = MyModel(name="a")
        self.assert_uncached(
            lambda r: r.name, row, lambda: setattr(row, "name", "b"), "MyModel"
        )

    def test_unsaved_model_instance_with_a_pk(self):
        """A UUID primary key exists before the row does."""
        row = MyModel(pk=1, name="a")
        self.assert_uncached(
            lambda r: r.name, row, lambda: setattr(row, "name", "b"), "MyModel"
        )

    def test_generated_class_that_bears_the_name_of_another(self):
        generated = type("Opaque", (), {"__module__": __name__, "value": 1})
        self.assert_uncached(
            lambda c: c.value, generated, lambda: setattr(generated, "value", 2), "type"
        )

    def test_request(self):
        request = RequestFactory().get("/")
        self.assert_uncached(
            lambda r: r.META.get("X"),
            request,
            lambda: request.META.update(X="changed"),
            "WSGIRequest",
        )

    def test_queryset(self):
        self.assert_uncached(
            lambda q: q.all().count(),
            MyModel.objects.all(),
            lambda: MyModel.objects.create(),
            "QuerySet",
        )

    def test_unidentifiable_value_inside_a_container(self):
        thing = Opaque(1)
        self.assert_uncached(
            lambda c: c["k"][0].value,
            {"k": [thing]},
            lambda: setattr(thing, "value", 2),
            "Opaque",
        )

    def test_unidentifiable_keyword_argument(self):
        thing = Opaque(1)

        @func_cache(None)
        def read(*, item):
            return item.value

        with self.assertWarnsRegex(RuntimeWarning, "read.*Opaque|Opaque.*read"):
            self.assertEqual(read(item=thing), 1)
        thing.value = 2
        with self.assertWarns(RuntimeWarning):
            self.assertEqual(read(item=thing), 2)

    def test_self_containing_list_does_not_raise(self):
        loop = []
        loop.append(loop)
        compute, calls = counted()
        with self.assertWarns(RuntimeWarning):
            compute(loop)
        self.assertEqual(len(calls), 1)


class KeyValidityTests(CacheTestCase):
    def assert_valid_keys(self, key_prefix, argument):
        compute, calls = counted(key_prefix)
        with warnings.catch_warnings():
            warnings.simplefilter("error", CacheKeyWarning)
            compute(argument)
            compute(argument)
        self.assertEqual(len(calls), 1)

    def test_long_argument_with_spaces_accents_and_control_characters(self):
        self.assert_valid_keys(None, "été à Noël\n\t\x00 " * 100)

    def test_long_and_odd_key_prefix(self):
        self.assert_valid_keys(["my_model", "modèle inconnu " * 40], 1)

    def test_keys_leave_room_for_the_django_key_prefix(self):
        config = {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "prefixed",
            "KEY_PREFIX": "p" * 100,
        }
        with override_settings(CACHES={"default": config}):
            cache.clear()
            self.assert_valid_keys("my_model", "x" * 500)


class ResultAndDecoratorTests(CacheTestCase):
    def test_none_result_is_computed_once(self):
        calls = []

        @func_cache(None)
        def nothing():
            calls.append(1)

        self.assertIsNone(nothing())
        self.assertIsNone(nothing())
        self.assertEqual(len(calls), 1)

    def test_wrapped_function_keeps_its_name_and_docstring(self):
        @func_cache("my_model")
        def documented():
            """Doc."""

        self.assertEqual((documented.__name__, documented.__doc__), ("documented", "Doc."))

    def test_default_timeout_is_1800_seconds(self):
        compute, calls = counted("my_model")
        with override_settings():
            if hasattr(settings, "CACHE_TIMER"):
                del settings.CACHE_TIMER
            start = clock.time()
            with mock.patch("time.time", return_value=start):
                compute()
            with mock.patch("time.time", return_value=start + 1790):
                compute()
            self.assertEqual(len(calls), 1)
            with mock.patch("time.time", return_value=start + 1810):
                compute()
        self.assertEqual(len(calls), 2)

    @override_settings(CACHE_TIMER=5000)
    def test_cache_timer_setting_outlives_the_cache_default_timeout(self):
        # Also covers the model tokens: they must not expire with the cache default.
        compute, calls = counted("my_model")
        start = clock.time()
        with mock.patch("time.time", return_value=start):
            compute()
        with mock.patch("time.time", return_value=start + 4000):
            compute()
        self.assertEqual(len(calls), 1)
