"""Redis primitives: slots, locks, rate limiting, circuit breaker."""
import threading

import pytest

from apps.core.redis import (
    CircuitBreaker,
    ConcurrencySlot,
    DistributedLock,
    acquire_slots,
    rate_limit_check,
)

pytestmark = pytest.mark.django_db


def test_concurrency_slot_enforces_limit():
    slot_a = ConcurrencySlot("unit:test", 2)
    slot_b = ConcurrencySlot("unit:test", 2)
    slot_c = ConcurrencySlot("unit:test", 2)
    assert slot_a.acquire()
    assert slot_b.acquire()
    assert not slot_c.acquire()
    slot_a.release()
    assert slot_c.acquire()
    slot_b.release()
    slot_c.release()
    assert ConcurrencySlot.current("unit:test") == 0


def test_acquire_slots_all_or_nothing():
    blocker = ConcurrencySlot("group:b", 1)
    assert blocker.acquire()
    bundle = [ConcurrencySlot("group:a", 5), ConcurrencySlot("group:b", 1)]
    assert not acquire_slots(bundle)
    # the first slot must have been rolled back
    assert ConcurrencySlot.current("group:a") == 0
    blocker.release()
    assert acquire_slots(bundle)


def test_distributed_lock_mutual_exclusion():
    lock1 = DistributedLock("res:1", ttl=30)
    lock2 = DistributedLock("res:1", ttl=30)
    assert lock1.acquire()
    assert not lock2.acquire()
    lock1.release()
    assert lock2.acquire()
    lock2.release()


def test_distributed_lock_not_released_by_other_owner():
    lock1 = DistributedLock("res:2", ttl=30)
    lock2 = DistributedLock("res:2", ttl=30)
    assert lock1.acquire()
    lock2.acquired = True  # simulate a confused caller
    lock2.release()        # must NOT delete lock1's key (token mismatch)
    lock3 = DistributedLock("res:2", ttl=30)
    assert not lock3.acquire()
    lock1.release()


def test_distributed_lock_under_thread_contention():
    counter = {"value": 0, "concurrent": 0, "max_concurrent": 0}
    guard = threading.Lock()

    def worker():
        lock = DistributedLock("res:threads", ttl=10, blocking_timeout=5)
        with lock as acquired:
            assert acquired
            with guard:
                counter["concurrent"] += 1
                counter["max_concurrent"] = max(counter["max_concurrent"], counter["concurrent"])
            counter["value"] += 1
            with guard:
                counter["concurrent"] -= 1

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert counter["value"] == 8
    assert counter["max_concurrent"] == 1  # never two holders at once


def test_rate_limit_window():
    key = "unit:rl"
    assert rate_limit_check(key, limit=3)
    assert rate_limit_check(key, limit=3)
    assert rate_limit_check(key, limit=3)
    assert not rate_limit_check(key, limit=3)


def test_circuit_breaker_lifecycle(settings):
    breaker = CircuitBreaker("unit:provider", threshold=3, cooldown=1)
    assert breaker.state() == "closed"
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state() == "closed"
    breaker.record_failure()
    assert breaker.state() == "open"
    assert not breaker.allow_request()

    import time

    time.sleep(1.05)
    assert breaker.state() == "half-open"
    assert breaker.allow_request()      # single probe allowed
    assert not breaker.allow_request()  # second probe refused
    breaker.record_success()
    assert breaker.state() == "closed"


def test_circuit_breaker_reopens_on_probe_failure():
    breaker = CircuitBreaker("unit:provider2", threshold=1, cooldown=1)
    breaker.record_failure()
    assert breaker.state() == "open"
    import time

    time.sleep(1.05)
    assert breaker.allow_request()
    breaker.record_failure()
    assert breaker.state() == "open"
