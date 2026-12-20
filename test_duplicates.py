"""Offline checks for duplicate decisions. No browser or ITI credentials required."""

import datetime as dt
import unittest
from unittest.mock import Mock, patch

import iti_schedule as schedule


class DuplicateTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(line=2, date=dt.date(2026, 12, 20), slot=1, type="lecture",
                        course="AI/ML1/100 Machine Learning", instructors=["New instructor"],
                        online=True, room="", where=("Professional", "47", "Mansoura", "AI"))
        self.event = dict(id=123, SessionDate="2026-12-20", timeID=1, TypeName="Lecture",
                          title="Machine Learning", TrackManualID=9, InstructorName="Old instructor",
                          Room="A", isOnline=False)

    def test_file_decisions_chain_and_preserve_source(self):
        second = dict(self.row, line=3, course=" machine   LEARNING ", room="B")
        third = dict(self.row, line=4, room="C")
        choose = Mock(side_effect=[True, False])
        source = [self.row, second, third]
        self.assertEqual(schedule.resolve_file_rows(source, choose), [second])
        choose.assert_called_with(second, third)
        self.assertEqual(self.row["room"], "")
        with self.assertRaises(schedule.Cancelled):
            schedule.resolve_file_rows(source, lambda *_: None)

    def test_overlap_is_not_a_duplicate(self):
        lab = dict(self.row, type="lab", line=3)
        other = dict(self.row, where=("Professional", "47", "Mansoura", "Web"), line=4)
        later = dict(self.row, slot=2, line=5)
        rows = [self.row, lab, other, later]
        self.assertEqual(schedule.resolve_file_rows(rows, self.fail), rows)
        self.assertEqual(list(schedule.overlapping_rows(rows)), [(self.row, lab)])

    def plan(self, events):
        with patch.object(schedule, "feed_all", return_value=events), \
             patch.object(schedule, "course_list", return_value=[["9", "Machine Learning"]]), \
             patch.object(schedule, "set_type"):
            schedule.plan_track(None, [self.row])

    def test_keep_and_cancel(self):
        self.plan([self.event])
        self.assertEqual(schedule.select_work([self.row], {}, None, None, None), [])
        later = dict(self.row, existing=None, skip="", slot=2)
        self.assertEqual(schedule.select_work([self.row, later], {}, 1, lambda *_: False, None), [later])
        with self.assertRaises(schedule.Cancelled):
            schedule.select_work([self.row], {}, None, lambda *_: None, None)

    def test_soft_skills_label_is_kept_as_existing(self):
        labeled = dict(self.event, TypeName="Soft Skills", title="AI Machine Learning")
        self.plan([labeled])
        self.assertEqual(self.row["skip"], "SKIP (exists)")
        self.assertEqual(self.row["existing"]["id"], 123)

    def test_matching_empty_type_is_moved_before_a_soft_skills_placeholder(self):
        placeholder = dict(self.event, id=11, timeID=None, TypeName="Soft Skills", InstructorName="",
                           SessionDate="2026-12-19")
        lab = dict(self.event, id=22, timeID="", TypeName="Lab", InstructorName="",
                   SessionDate="2026-12-19")
        row = dict(self.row, type="lab")
        with patch.object(schedule, "feed_all", return_value=[placeholder, lab]), \
             patch.object(schedule, "course_list", return_value=[["9", "Machine Learning"]]), \
             patch.object(schedule, "set_type"):
            schedule.plan_track(None, [row])
        self.assertEqual(row["fill_id"], 22)
        self.assertEqual(row["move_from"], "2026-12-19")

    def test_ambiguous_match_cannot_be_replaced(self):
        self.plan([self.event, dict(self.event, id=456)])
        self.assertEqual(schedule.select_work([self.row], {}, None, self.fail, None), [])

    def test_replace_updates_original_id_and_rechecks_for_changes(self):
        self.plan([self.event])
        work = schedule.select_work([self.row], {}, 1, lambda *_: True, None)
        self.assertEqual(schedule.action(work[0]), "REPLACE")
        with patch.object(schedule, "feed", return_value=[self.event]) as feed, \
             patch.object(schedule, "drop_course") as create, \
             patch.object(schedule, "open_session") as edit, \
             patch.object(schedule, "ensure_session_form"), \
             patch.object(schedule, "fill_and_save") as save, \
             patch.object(schedule, "dump"):
            schedule.enter_row(None, self.row, None, {})
            edit.assert_called_once_with(None, 123, self.row["date"])
            feed.return_value = [dict(self.event, Room="changed")]
            with self.assertRaises(schedule.ScheduleError):
                schedule.enter_row(None, self.row, None, {})
            save.assert_called_once()
            create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
