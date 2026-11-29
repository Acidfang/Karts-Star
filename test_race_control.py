import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from pixel_timer_frame import race_display_frame, serial_display_text
from race_control import RaceControl


class RaceControlTests(unittest.TestCase):
    def setUp(self):
        self.counter = 1000.0
        self.epoch = datetime(2026, 11, 29, 15)
        clock = patch("race_control.perf_counter", lambda: self.counter)
        wall_time = patch.object(RaceControl, "wall_time", side_effect=self.crossing)
        clock.start()
        wall_time.start()
        self.addCleanup(clock.stop)
        self.addCleanup(wall_time.stop)
        self.race = RaceControl()

    def crossing(self, counter):
        return self.epoch + timedelta(seconds=counter - 1000)

    def hit(self, kart, counter, received=None):
        self.counter = received if received is not None else counter
        return self.race.record_pass(kart, self.crossing(counter), self.counter, f"{kart}:{counter}")

    def load_grand_prix(self):
        self.race.load("Grand Prix", "Grand Prix", 0, 2, set_laps=(2, 3, 4))
        self.race.set_lap_karts(("a", "b"), self.race.phase_key)

    def test_delayed_leader_changes_the_finish_and_next_set_preserves_manual_roster(self):
        self.load_grand_prix()
        self.assertTrue(self.hit("a", 1000))
        self.assertTrue(self.hit("b", 1001))
        self.hit("a", 1025)
        self.hit("b", 1027)
        self.hit("a", 1050, 1054)
        self.assertEqual(self.race.status, "Finished")
        self.assertTrue(self.hit("b", 1049, 1055))
        self.assertFalse(self.hit("a", 1051, 1056))
        self.assertEqual(self.race.set_finished_at, self.crossing(1049))
        result = self.race.completed_timed_reports[0]
        self.assertEqual(result["lap_times"], {"a": (25,), "b": (26, 22)})

        recovered = RaceControl()
        recovered.restore_state(self.race.save_state())
        self.race = recovered
        self.assertFalse(recovered.rearm_lap_set("b", self.crossing(1070), 1074, 45))
        self.assertFalse(recovered.rearm_lap_set("a", self.crossing(1100), 1104, 45))
        self.assertTrue(recovered.rearm_lap_set("a", self.crossing(1145), 1149, 45))
        self.assertFalse(self.hit("outside", 1146, 1150))
        self.assertTrue(self.hit("a", 1145, 1150))
        self.assertEqual(recovered.passes["a"][1], 0)
        self.assertEqual(recovered.completed_set_laps, {"a": 1, "b": 2})
        self.assertEqual(recovered.phase.laps, 3)

    def test_finish_early_saves_actual_laps_and_allows_the_next_set(self):
        self.load_grand_prix()
        self.hit("a", 1000)
        self.hit("a", 1025)
        self.race.snapshot("finish")
        result = self.race.completed_timed_reports[0]
        self.assertEqual(result["lap_set"], 1)
        self.assertEqual(result["lap_times"], {"a": (25,), "b": ()})
        self.assertTrue(result["auto_print"])
        self.assertTrue(self.race.rearm_lap_set("a", self.crossing(1070), 1074, 45))
        self.assertEqual(self.race.phase.laps, 3)

    def test_timed_deadline_uses_crossing_time_when_a_hit_is_delayed(self):
        self.race.load("Timed", "Standard", 1)
        self.race.set_race_karts(("a",), self.race.phase_key)
        self.hit("a", 1000)
        self.hit("a", 1027)
        self.counter = 1062
        self.assertEqual(self.race.snapshot()["status"], "Finished")
        self.assertTrue(self.hit("a", 1059, 1063))
        self.assertFalse(self.hit("a", 1061, 1064))
        self.assertEqual(self.race.completed_timed_reports[0]["lap_times"], {"a": (27, 32)})

    def test_board_uses_only_the_leaders_lap_count(self):
        state = {"status": "Running", "phase": "Final", "start_seconds": None, "lap_target": 15,
                 "laps": 7, "set_laps_max": 7, "set_laps_completed": 4}
        self.assertEqual(serial_display_text(state), "LP:07")
        self.assertEqual(race_display_frame(state)[4:8], bytes((17, 18, 0, 7)))
        self.assertEqual(race_display_frame({**state, "blank": True})[4:8], bytes((20,) * 4))
        self.assertEqual(race_display_frame({**state, "set_laps_max": 105})[4:8], bytes((17, 1, 0, 5)))
