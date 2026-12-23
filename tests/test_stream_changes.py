import unittest

from scripts.stream_changes import changes, compare


def frame(t, value, window="拉伸", unit="mm", app="nx"):
    fields = {} if value is None else {"终止距离": {"value": value, "unit": unit}}
    return {"t": t, "id": f"F{t}", "title": window, "fields": fields, "app": app}


class StreamChangesTest(unittest.TestCase):
    def test_intermediate_and_emission_time(self):
        rows = [frame(t, v) for t, v in [(155, 25), (157.6, 25), (160, 3), (160.4, 30), (162, 30)]]
        fast = list(changes(rows, 1))
        self.assertEqual(
            [(c["before"], c["after"], c["available_at"]) for c in fast], [(25, 3, 160), (3, 30, 160.4)]
        )
        self.assertEqual(list(changes(rows[:-1])), [])
        (result,) = changes(rows)
        self.assertEqual((result["before"], result["after"]), (25, 30))
        self.assertEqual((result["first_seen"], result["available_at"]), (160.4, 162))
        self.assertEqual(result["commit"], "unknown")

    def test_no_lookahead(self):
        def source():
            for t, v in enumerate([1, 1, 2, 2]):
                yield frame(t, v)
            raise AssertionError("Read beyond the decision frame")

        self.assertEqual(next(changes(source()))["available_at"], 3)
        self.assertEqual(next(changes(source(), 1))["available_at"], 2)

    def test_context_breaks_and_initialization(self):
        for n in (1, 2):
            self.assertEqual(list(changes([frame(0, 1), frame(1, 2), frame(2, 2)], n)), [])
            for gap in (
                frame(2, 1, unit=None),
                frame(2, 1, window="编辑"),
                frame(2, 1, app="other"),
                frame(2, None),
            ):
                t = 7 if not gap["fields"] else 3
                rows = [frame(0, 1), frame(1, 1), gap, frame(t, 2), frame(t + 1, 2)]
                self.assertEqual(list(changes(rows, n)), [])

    def test_missing_value_and_duplicate_timestamp(self):
        rows = [frame(0, 1), frame(1, 1), frame(2, 2), frame(3, None)]
        self.assertEqual(list(changes(rows)), [])
        self.assertEqual(next(changes(rows + [frame(4, 2)]))["available_at"], 4)
        with self.assertRaises(ValueError):
            list(changes(rows + [frame(3, 2)]))

    def test_reference_matching_uses_first_seen_and_both_values(self):
        rows = [frame(t, v) for t, v in enumerate([1, 1, 2, 2, 3, 3])]
        ref = {
            "window": "拉伸",
            "title": "终止距离",
            "t": 2,
            "id": "A",
            "before": {"value": 1, "unit": "mm"},
            "after": {"value": 2, "unit": "mm"},
        }
        report = compare(changes(rows), [ref, dict(ref, id="B", t=4, after={"value": 4, "unit": "mm"})])
        self.assertEqual(report["matched"], 1)
        self.assertEqual(report["unmatched"], 1)
        self.assertEqual(report["missing_offline_ids"], ["B"])
        self.assertIsNone(report["candidates"][1]["offline_id"])
