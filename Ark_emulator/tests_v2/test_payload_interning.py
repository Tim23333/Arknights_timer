"""Exact payload sharing, independent of the simulation execution model."""
import random
import struct

import pytest

from ark_sim.contracts.models import freeze, thaw
from ark_sim.kernel.events import EventLog
from ark_sim.kernel.interning import PayloadInterner, exact_equal


VALUES = (None, False, True, 0, 1, -1, 1.0, 0.0, -0.0, "", "1", "中文\ud800")


@pytest.mark.parametrize("value", VALUES)
def test_nested_payload_retains_exact_types_bits_and_order(value):
    pool = PayloadInterner()
    payload = freeze({"second": [value, {"again": value}], "first": value})
    actual = pool.intern(payload)
    assert exact_equal(actual, payload)
    assert list(actual) == ["second", "first"]
    assert pool.intern(freeze(thaw(payload))) is actual


def test_equal_standalone_strings_still_share_storage():
    first = "".join(["a long ", "standalone value"])
    second = "".join(["a long ", "standalone value"])
    assert first == second and first is not second
    pool = PayloadInterner()
    assert pool.intern(first) is pool.intern(second)


def test_equal_scalar_objects_do_not_force_parent_reconstruction():
    pool = PayloadInterner()
    first = "".join(["a long ", "nested value"])
    second = "".join(["a long ", "nested value"])
    assert first == second and first is not second
    pool.intern(first)
    candidate = freeze({"nested": [second]})
    assert pool.intern(candidate) is candidate


def test_forced_collisions_preserve_types_order_and_floating_bits(monkeypatch):
    pool = PayloadInterner()
    monkeypatch.setattr(pool, "_fingerprint", lambda *args: b"collision")
    for value in VALUES:
        for payload in ({"a": value, "b": [value]}, {"b": [value], "a": value}):
            expected = freeze(payload)
            assert exact_equal(pool.intern(expected), expected)
    assert struct.pack(">d", pool.intern(-0.0)) != struct.pack(">d", pool.intern(0.0))


@pytest.mark.parametrize("bounds", [dict(max_entries=0), dict(max_entries=1),
                                   dict(max_entries=3), dict(max_weight=1),
                                   dict(max_weight=4096)])
def test_disabled_small_and_evicted_caches_retain_complete_values(bounds):
    pool = PayloadInterner(**bounds)
    for index in range(30):
        expected = freeze({"index": index, "nested": [True, 1, -0.0, {"v": index}]})
        assert exact_equal(pool.intern(expected), expected)
        statistics = pool.statistics()
        assert statistics["entries"] <= pool.max_entries
        assert statistics["weighted_deep_byte_upper_estimate"] <= pool.max_weight
    pool.clear()
    assert pool.statistics()["entries"] == 0 and pool.weight == 0


def test_shared_dag_remains_shared_and_detached_from_mutable_input():
    child = {"values": [1, True, -0.0]}
    shared = freeze(child)
    pool = PayloadInterner()
    payload = pool.intern(freeze({"left": shared, "right": shared}))
    child["values"].append(9)
    assert payload["left"] is payload["right"]
    assert thaw(payload) == {"left": {"values": [1, True, -0.0]},
                             "right": {"values": [1, True, -0.0]}}


def test_generated_nested_payloads_remain_exact_across_cache_eviction():
    generator = random.Random(723)

    def value(depth):
        if depth == 0 or generator.randrange(3) == 0:
            return generator.choice(VALUES)
        if generator.randrange(2):
            return [value(depth - 1) for _ in range(generator.randrange(4))]
        return {str(key): value(depth - 1) for key in range(generator.randrange(4))}

    pool = PayloadInterner(max_entries=17, max_weight=16384)
    for _ in range(250):
        expected = freeze(value(4))
        assert exact_equal(pool.intern(expected), expected)


def test_event_order_causes_and_input_isolation_are_unchanged():
    log = EventLog()
    payload = {"values": [True, 1, -0.0]}
    first = log.emit("first", payload, 0)
    payload["values"].append(7)
    log.emit("second", payload, 1, cause=first)
    assert [record["id"] for record in log.records] == [1, 2]
    assert log.records[1]["cause"] == first
    assert exact_equal(log.records[0]["payload"], freeze({"values": [True, 1, -0.0]}))
    assert exact_equal(log.records[1]["payload"], freeze(payload))


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_event_payloads_are_still_rejected(number):
    log = EventLog()
    with pytest.raises(ValueError):
        log.emit("invalid", {"value": number}, 0)
    assert not log.records
