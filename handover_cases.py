import json
import unittest

from store import artifact_id
from tests.support import RehearsalTest


class TestHandover(RehearsalTest):
    def begin(self):
        self.rig.opened()
        return self.rig.ok("console", "/handover/start", session="show", handover="relay")["commands"]

    def send(self, desk, operation):
        target = "B" if desk == "A" else "A"
        return self.rig.ok(desk, "/recheck/send", session="show", operation=operation,
                           target=target, channel=target + "1")

    def mark(self, desk, commands):
        return self.rig.ok(desk, "/handover/mark", command=commands[desk])

    def seal(self, **materials):
        return self.rig.ok("console", "/handover/seal", session="show", handover="relay", **materials)

    def volume(self, sealed):
        response = self.rig.call("console", "/handover/volume", volume_id=sealed["volume_id"])
        self.assertEqual(response.status, 200, response.data)
        return response

    def test_crossing_and_late_delivery(self):
        commands = self.begin()
        self.rig.stop("console")
        y = self.send("B", "Y")
        a = self.mark("A", commands)
        w = self.send("A", "W")
        x = self.send("A", "X")
        done = self.rig.ok("B", "/recheck/perform", session="show", order=x, db=71,
                           command=commands["B"])
        b = self.mark("B", commands)
        self.assertEqual(a["data"]["last_sequence"], 0)
        self.assertEqual(done["data"]["order_id"], artifact_id(x))
        self.assertEqual(done["data"]["path"], ["B1", "A1", "S"])
        self.assertIs(done["data"]["over_limit"], True)
        self.assertIn(b["data"]["last_sequence"], (1, 2))
        includes_x = b["data"]["last_sequence"] == 2
        self.rig.start("console")
        result = self.seal(marks=[b, a], orders=[y, x], performed=[done])
        if includes_x:
            self.assertEqual(result["status"], "pending")
            self.assertEqual(result["missing_sequences"], {"A": [1]})
            result = self.seal(orders=[w])
        self.assertEqual(result["status"], "sealed")
        old_volume = self.volume(result)
        expected_orders = [w, x, y] if includes_x else [y]
        expected_pending = [artifact_id(w), artifact_id(y)] if includes_x else [artifact_id(y)]
        self.assertEqual(old_volume.data["orders"], expected_orders)
        self.assertEqual(old_volume.data["performed"], [done] if includes_x else [])
        self.assertEqual(old_volume.data["pending_rechecks"], expected_pending)
        self.assertEqual(old_volume.data["prefixes"], {"A": 2 if includes_x else 0,
                                                      "B": b["data"]["last_sequence"]})

        self.rig.stop("console")
        late = self.rig.ok("A", "/recheck/perform", session="show", order=y, db=70)
        self.assertEqual(late["data"]["order_id"], artifact_id(y))
        ordinary = self.rig.listen("A", "normal-listen", 70)
        finishes = [self.rig.finish(desk)["finish"] for desk in ("A", "B")]
        self.rig.start("console")
        self.assertEqual(self.volume(result).raw, old_volume.raw)
        normal_seal = self.rig.ok("console", "/seal", session="show", finishes=finishes, records=[ordinary])
        self.assertEqual(normal_seal["status"], "sealed")
        print(json.dumps({"case": "crossing", "prefixes": old_volume.data["prefixes"],
                          "orders": [row["data"]["operation"] for row in old_volume.data["orders"]],
                          "late_recheck": late["data"]["order_id"],
                          "pending_rechecks_at_handover": old_volume.data["pending_rechecks"]}))

    def test_performance_first_and_reopen(self):
        commands = self.begin()
        w = self.send("A", "W")
        z = self.send("A", "Z")
        request = dict(session="show", order=z, db=70)
        self.assertEqual(self.rig.call("A", "/recheck/perform", **request).status, 409)
        dropped = self.rig.deliver_then_drop("B", "/recheck/perform", **request)
        self.assertEqual(dropped.status, 200, dropped.data)
        self.rig.restart("B")
        self.assertEqual(self.rig.ok("B", "/recheck/perform", **request), dropped.data)
        self.assertEqual(self.rig.call("B", "/recheck/perform", **{**request, "db": 71}).status, 409)
        a = self.mark("A", commands)
        b = self.mark("B", commands)
        self.assertEqual(self.seal(performed=[dropped.data])["status"], "pending")
        missing = self.seal(marks=[b, a])
        self.assertEqual(missing["status"], "pending")
        self.assertIn(artifact_id(z), missing["missing_orders"])
        gap = self.seal(orders=[z])
        self.assertEqual(gap["status"], "pending")
        self.assertEqual(gap["missing_sequences"], {"A": [1]})
        sealed = self.seal(orders=[w])
        self.assertEqual(sealed["status"], "sealed")
        original = self.volume(sealed).data
        self.assertEqual(original["orders"], [w, z])
        self.assertEqual(original["performed"], [dropped.data])
        self.assertEqual(original["pending_rechecks"], [artifact_id(w)])
        print(json.dumps({"case": "out_of_order", "missing_orders": missing["missing_orders"],
                          "missing_sequences_after_Z": gap["missing_sequences"],
                          "prefixes": original["prefixes"], "status": sealed["status"]}))


if __name__ == "__main__":
    unittest.main()
