"""Controlled scheduler proofs; no inference providers or external services."""

import threading
import time
import unittest

from orchestration_interface.capacity import ModelSlots


def wait_for(predicate, seconds=2):
    deadline = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Controlled scheduler did not reach the expected state")
        time.sleep(.003)


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.releases = []
        self.threads = []
        self.errors = []

    def tearDown(self):
        for release in self.releases:
            release.set()
        for thread in self.threads:
            thread.join(4)
        self.assertFalse([thread for thread in self.threads if thread.is_alive()])
        self.assertEqual(self.errors, [])

    def launch(self, pools, name, order, priority="normal"):
        release = threading.Event()
        self.releases.append(release)
        def work():
            try:
                with ModelSlots.admit_many(pools, time.monotonic() + 4, threading.Event(),
                                           priority=priority, request={"task_id": name}):
                    order.append(name)
                    release.wait(3)
            except Exception as exc:
                self.errors.append(exc)
        thread = threading.Thread(target=work, daemon=True)
        self.threads.append(thread)
        thread.start()
        return release

    def test_priority_and_fifo_do_not_reserve_any_capacity_while_waiting(self):
        global_pool, route = ModelSlots(1), ModelSlots(1)
        order = []
        with global_pool.admit(time.monotonic() + 4, threading.Event()):
            background = self.launch([route, global_pool], "background", order, "background")
            wait_for(lambda: route.snapshot()["queued"] == 1)
            normal = self.launch([route, global_pool], "normal", order)
            wait_for(lambda: route.snapshot()["queued"] == 2)
            high1 = self.launch([route, global_pool], "high1", order, "high")
            wait_for(lambda: route.snapshot()["queued"] == 3)
            high2 = self.launch([route, global_pool], "high2", order, "high")
            wait_for(lambda: route.snapshot()["queued"] == 4)
            self.assertEqual(route.snapshot()["active"], 0)
            self.assertTrue(all(row["status"] == "waiting_global" for row in route.snapshot()["queue"]))
        for index, (name, release) in enumerate([( "high1", high1), ("high2", high2),
                                                ("normal", normal), ("background", background)]):
            wait_for(lambda: len(order) == index + 1)
            self.assertEqual(order[-1], name)
            release.set()
        wait_for(lambda: global_pool.active == route.active == 0)
        self.assertEqual(global_pool.peak, 1)
        self.assertGreater(route.snapshot()["wait_p95_seconds"], 0)

    def test_aging_promotes_older_background_ahead_of_new_high_requests(self):
        pool = ModelSlots(1, aging_seconds=.02)
        order = []
        with pool.admit(time.monotonic() + 4, threading.Event()):
            background = self.launch([pool], "older-background", order, "background")
            wait_for(lambda: pool.snapshot()["queued"] == 1)
            time.sleep(.05)
            high = self.launch([pool], "new-high", order, "high")
            wait_for(lambda: pool.snapshot()["queued"] == 2)
            self.assertEqual(pool.snapshot()["queue"][0]["effective_priority"], "high")
        wait_for(lambda: len(order) == 1)
        self.assertEqual(order, ["older-background"])
        background.set()
        wait_for(lambda: len(order) == 2)
        high.set()

    def test_blocked_high_resource_does_not_block_a_healthy_route(self):
        global_pool, blocked, healthy = ModelSlots(1), ModelSlots(1), ModelSlots(1)
        order = []
        with blocked.admit(time.monotonic() + 4, threading.Event()):
            blocked_release = self.launch([blocked, global_pool], "blocked-high", order, "high")
            wait_for(lambda: global_pool.snapshot()["queued"] == 1)
            healthy_release = self.launch([healthy, global_pool], "healthy", order)
            wait_for(lambda: order == ["healthy"])
            self.assertEqual(blocked.active, 1)
            self.assertEqual(global_pool.active, 1)
            healthy_release.set()
            wait_for(lambda: global_pool.active == 0)
        wait_for(lambda: len(order) == 2)
        blocked_release.set()

    def test_cancel_and_deadline_leave_no_admission_or_provider_attempt(self):
        pool = ModelSlots(1)
        with pool.admit(time.monotonic() + 3, lambda: False):
            stop = threading.Event()
            timer = threading.Timer(.03, stop.set)
            timer.start()
            with self.assertRaises(RuntimeError):
                with pool.admit(time.monotonic() + 2, stop):
                    self.fail("Cancelled request obtained a slot")
            timer.join()
            started = time.monotonic()
            with self.assertRaises(RuntimeError):
                with pool.admit(started + .04, threading.Event()):
                    self.fail("Expired request obtained a slot")
            self.assertLess(time.monotonic() - started, .25)
            self.assertEqual(pool.snapshot()["admitted_total"], 1)
        self.assertEqual(pool.snapshot()["cancelled_before_admission"], 2)
        self.assertEqual(pool.snapshot()["queued"], 0)

    def test_held_execution_retains_every_pool_until_explicit_release(self):
        route, workspace, installation = ModelSlots(1), ModelSlots(2), ModelSlots(3)
        with ModelSlots.admit_many([route, workspace, installation], time.monotonic() + 2,
                                  threading.Event()) as group:
            self.assertEqual(route.snapshot()["provider_inflight"], 0)
            group.mark_submitted("receipt-owned")
            self.assertEqual(route.snapshot()["provider_inflight"], 1)
            group.hold("Observer lost terminal confirmation")
        for pool in [route, workspace, installation]:
            self.assertEqual(pool.active, 1)
            self.assertEqual(pool.snapshot()["quarantined"], 1)
        time.sleep(.01)
        group.release({"kind": "http_response", "response_received": True})
        group.release({"kind": "duplicate-observation"})
        self.assertTrue(all(pool.active == 0 for pool in group.pools))
        self.assertGreater(route.snapshot()["quarantine_hold_p50_seconds"], .005)
        self.assertGreater(route.snapshot()["provider_request_p50_seconds"], .005)
        self.assertGreaterEqual(route.snapshot()["occupancy_p50_seconds"], route.snapshot()["provider_request_p50_seconds"])

    def test_recovery_attaches_new_pool_without_double_counting_global_hold(self):
        route, global_pool = ModelSlots(1), ModelSlots(2)
        first = ModelSlots.recover_hold([route, global_pool], "uncertain-1", {"role_id": "builder"})
        fresh_route = ModelSlots(1)
        second = ModelSlots.recover_hold([fresh_route, global_pool], "uncertain-1")
        self.assertIs(first, second)
        self.assertEqual(global_pool.active, 1)
        self.assertEqual(fresh_route.active, 1)
        second.release()

    def test_adaptation_stays_below_approved_caps_and_explains_observed_changes(self):
        pool = ModelSlots(4)
        pool.feedback("rate_limited")
        self.assertEqual(pool.snapshot()["effective_limit"], 2)
        self.assertEqual(pool.snapshot()["scaling"]["reason"], "rate_limited")
        self.assertGreater(pool.snapshot()["cooldown_remaining_seconds"], 0)
        pool.feedback("rate_limited")
        self.assertEqual(pool.target, 1)
        for _ in range(50):
            pool.feedback("completed")
            self.assertLessEqual(pool.target, pool.limit)
        self.assertEqual(pool.target, 4)
        pool.configure(2, adaptive=False)
        pool.feedback("rate_limited")
        self.assertEqual(pool.target, 2)
        self.assertEqual(pool.snapshot()["rate_limited"], 3)

    def test_snapshot_filters_task_data_and_keeps_legacy_two_arg_admission(self):
        pool = ModelSlots(1)
        with pool.admit(time.monotonic() + 1, threading.Event(), request={
                "task_id": "safe-id", "prompt": "private-prompt", "endpoint": "private-host", "key": "secret"}):
            view = pool.snapshot()
            self.assertEqual(view["admissions"][0]["request"], {"task_id": "safe-id"})
            self.assertEqual(view["active"], 1)
        self.assertEqual(pool.snapshot()["active"], 0)
        self.assertIsNotNone(pool.snapshot()["duration_p50_seconds"])

    def test_nonfinite_deadlines_and_invalid_cancellation_never_enter_the_queue(self):
        pool = ModelSlots(1)
        for deadline in [float("nan"), float("inf"), float("-inf"), True, "later", None]:
            with self.subTest(deadline=deadline), self.assertRaises(ValueError):
                with pool.admit(deadline, threading.Event()):
                    self.fail("Invalid deadline obtained admission")
        def raises():
            raise RuntimeError("Invalid caller callback")
        for cancel in [None, True, object(), lambda: None, lambda: 1, raises]:
            with self.subTest(cancel=cancel), self.assertRaises(ValueError):
                with pool.admit(time.monotonic() + 1, cancel):
                    self.fail("Invalid cancellation callback obtained admission")
        self.assertEqual(pool.snapshot()["queued"], 0)
        self.assertEqual(pool.snapshot()["active"], 0)
        self.assertEqual(pool.snapshot()["admitted_total"], 0)


if __name__ == "__main__":
    unittest.main()
