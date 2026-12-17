import math
import unittest

from desk.metrics import summarize_retries, summarize_spans


class SummarizeSpansTests(unittest.TestCase):
    def test_union_overlap_adjacency_and_peak(self):
        rows = [
            {"ended_at": "2024-01-01T00:00:10Z", "wall_seconds": 10},
            {"ended_at": "2024-01-01T00:00:15Z", "wall_seconds": 10},
            # This span is adjacent to the second span and must not add busy time.
            {"ended_at": "2024-01-01T00:00:20Z", "wall_seconds": 5},
        ]
        self.assertEqual(
            summarize_spans(rows),
            {"busy_seconds": 20.0, "work_seconds": 25.0, "peak": 2, "ignored": 0},
        )

    def test_timezone_offsets_and_microsecond_precision(self):
        rows = [
            {"ended_at": "2024-01-01T00:00:10Z", "wall_seconds": 1.2345},
            # Same end instant, expressed with a +01:00 offset.
            {"ended_at": "2024-01-01T01:00:10+01:00", "wall_seconds": 0.0005},
        ]
        self.assertEqual(
            summarize_spans(rows),
            {"busy_seconds": 1.235, "work_seconds": 1.235, "peak": 2, "ignored": 0},
        )

    def test_invalid_rows_are_counted_and_inputs_are_unchanged(self):
        rows = [
            {"ended_at": "2024-01-01T00:00:01Z", "wall_seconds": 1},
            {"ended_at": "2024-01-01T00:00:01", "wall_seconds": 1},
            {"ended_at": "", "wall_seconds": 1},
            {"ended_at": "not a date", "wall_seconds": 1},
            {"ended_at": "2024-01-01T00:00:01Z", "wall_seconds": 0},
            {"ended_at": "2024-01-01T00:00:01Z", "wall_seconds": True},
            {"ended_at": "2024-01-01T00:00:01Z", "wall_seconds": math.inf},
            {"ended_at": "2024-01-01T00:00:01Z"},
            {"wall_seconds": 1},
        ]
        snapshot = [row.copy() for row in rows]
        self.assertEqual(
            summarize_spans(rows),
            {"busy_seconds": 1.0, "work_seconds": 1.0, "peak": 1, "ignored": 8},
        )
        self.assertEqual(rows, snapshot)

    def test_empty_input(self):
        self.assertEqual(
            summarize_spans([]),
            {"busy_seconds": 0.0, "work_seconds": 0.0, "peak": 0, "ignored": 0},
        )


class SummarizeRetriesTests(unittest.TestCase):
    def test_groups_by_ticket_and_sorts_attempts_by_id(self):
        rows = [
            {"id": 3, "ticket_id": "T-1", "name": "build", "status": "fail", "ended_at": "t3"},
            {"id": 2, "ticket_id": "T-1", "name": "build", "status": "pass", "ended_at": "t2"},
            {"id": 1, "ticket_id": "T-1", "name": "build", "status": "fail", "ended_at": "t1"},
            {"id": 4, "ticket_id": "T-2", "name": "build", "status": "fail", "ended_at": "t4"},
            {"id": 5, "ticket_id": "T-2", "name": "build", "status": "pass", "ended_at": "t5"},
        ]

        self.assertEqual(
            summarize_retries(rows),
            [
                {
                    "name": "build",
                    "groups": 2,
                    "attempts": 5,
                    "first_pass": 0,
                    "recovered": 1,
                    "regressed": 1,
                    "unresolved": 1,
                }
            ],
        )

    def test_aggregates_names_in_ascending_order_and_counts_attempts(self):
        rows = [
            {"id": 10, "ticket_id": "X", "name": "zeta", "status": "interrupted", "ended_at": "done"},
            {"id": 11, "ticket_id": "X", "name": "zeta", "status": "error", "ended_at": "done"},
            {"id": 12, "ticket_id": "A", "name": "alpha", "status": "pass", "ended_at": "done"},
            {"id": 13, "ticket_id": "B", "name": "alpha", "status": "partial", "ended_at": "done"},
        ]

        self.assertEqual(
            summarize_retries(rows),
            [
                {
                    "name": "alpha",
                    "groups": 2,
                    "attempts": 2,
                    "first_pass": 1,
                    "recovered": 0,
                    "regressed": 0,
                    "unresolved": 1,
                },
                {
                    "name": "zeta",
                    "groups": 1,
                    "attempts": 2,
                    "first_pass": 0,
                    "recovered": 0,
                    "regressed": 0,
                    "unresolved": 1,
                },
            ],
        )

    def test_ignores_incomplete_and_unrecognized_rows(self):
        rows = [
            {"id": 1, "ticket_id": "T", "name": "check", "status": "pass", "ended_at": None},
            {"id": 2, "ticket_id": "T", "name": "check", "status": "queued", "ended_at": "done"},
            {"id": 3, "ticket_id": "", "name": "check", "status": "fail", "ended_at": "done"},
            {"id": 4, "ticket_id": "T", "name": "check", "status": "fail", "ended_at": "done"},
        ]

        self.assertEqual(
            summarize_retries(rows),
            [
                {
                    "name": "check",
                    "groups": 1,
                    "attempts": 1,
                    "first_pass": 0,
                    "recovered": 0,
                    "regressed": 0,
                    "unresolved": 1,
                }
            ],
        )

    def test_empty_or_only_ignored_rows_return_empty_list(self):
        self.assertEqual(summarize_retries([]), [])
        self.assertEqual(
            summarize_retries(
                [{"id": 1, "ticket_id": "T", "name": "check", "status": "pending", "ended_at": "done"}]
            ),
            [],
        )
