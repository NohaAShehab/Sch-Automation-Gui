"""Instructor linking and conflict handling without connecting to ITI."""

import datetime as dt
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import Mock, patch

import iti_schedule as schedule


class InstructorTests(unittest.TestCase):
    def setUp(self):
        self.track = dict(program="Program", intake="47", branch="Branch", track="Track")
        self.row = dict(line=2, type="lab", course="Data", course_name="AI/D/100 Data",
                        instructors=["A", "B"], where=tuple(self.track.values()), room="",
                        online=False, date=dt.date(2026, 12, 20), slot=1, fill_id=42, move_from=None)

    def test_links_only_missing_instructor_then_retries_same_session(self):
        page = Mock()
        page.eval_on_selector_all.return_value = []
        with patch.object(schedule, "feed", return_value=[]), \
             patch.object(schedule, "fill_and_save", side_effect=[schedule.MissingOption(["B"], []), "saved"]), \
             patch.object(schedule, "assign_instructor", return_value="added") as link, \
             patch.object(schedule, "open_track"), patch.object(schedule, "open_session") as opened, \
             patch.object(schedule, "ensure_schedule_type"), patch.object(schedule, "ensure_session_form"), \
             patch.object(schedule, "close_dialog"), patch.object(schedule, "dump"):
            result = schedule.enter_row(page, self.row, Namespace(add_instructors=True), self.track)
        link.assert_called_once_with(page, "B", "AI/D/100 Data", "Program")
        self.assertEqual([call.args[1] for call in opened.call_args_list], [42, 42])
        self.assertEqual(result, ("saved", 42))

    def test_booking_detected_before_creating_session(self):
        event = dict(id=99, InstructorName="B; C", timeID=1, SessionDate="2026-12-20", title="Other")
        with patch.object(schedule, "feed", return_value=[event]), patch.object(schedule, "drop_course") as add:
            with self.assertRaisesRegex(schedule.InstructorConflict, "B is already scheduled"):
                schedule.enter_row(None, dict(self.row, fill_id=None), None, self.track)
            add.assert_not_called()

    def test_existing_slot_blocks_a_new_pull(self):
        english = dict(self.row, course="English", course_name="English", course_id="77",
                       instructors=["Rawda"], fill_id=None, type="lab", date=dt.date(2026, 12, 21))
        already = dict(id=574636, TrackManualID=77, title="AI and Machine Learning English",
                       TypeName="Soft Skills", timeID=1, SessionDate="21/12/2026",
                       InstructorName="Rawda")
        with patch.object(schedule, "feed", return_value=[already]), patch.object(schedule, "drop_course") as add:
            with self.assertRaisesRegex(schedule.ScheduleError, "already in this time slot"):
                schedule.enter_row(None, english, None, self.track)
            add.assert_not_called()

    def test_session_time_is_used_when_slot_id_is_missing(self):
        event = dict(id=5, title="Data", TypeName="Lab", SessionDate="2026-12-20",
                     SessionTime="9:00-12:00", InstructorName="A")
        self.assertTrue(schedule.matches_slot(event, self.row))
        with patch.object(schedule, "feed", return_value=[event]), patch.object(schedule, "drop_course") as add:
            with self.assertRaisesRegex(schedule.ScheduleError, "already in this time slot"):
                schedule.enter_row(None, dict(self.row, fill_id=None), None, self.track)
            add.assert_not_called()

    def test_messages_distinguish_busy_from_missing_or_room_conflicts(self):
        self.assertTrue(schedule.instructor_conflict("Instructor is busy"))
        self.assertTrue(schedule.instructor_conflict("Jane is not available", ["Jane"]))
        self.assertFalse(schedule.instructor_conflict("Room unavailable"))
        self.assertFalse(schedule.instructor_conflict("Instructor not linked to course"))

    def test_moved_session_with_the_wrong_form_is_replaced_by_a_new_lab(self):
        row = dict(self.row, fill_id=574633, move_from="2026-12-21", course_id="77",
                   date=dt.date(2026, 12, 22), instructors=["Rawda"], type_id=2)
        created = dict(id=574700, TrackManualID=77, SessionDate="2026-12-22", title="English")
        moves = []

        def move(_page, sid, _typ, day):
            moves.append((sid, str(day)))

        feeds = [[], [], [], [created]]
        with patch.object(schedule, "feed", side_effect=feeds), \
             patch.object(schedule, "move_session", side_effect=move), \
             patch.object(schedule, "drop_course", return_value="1") as add, \
             patch.object(schedule, "prepare_session", side_effect=[
                 schedule.ScheduleError("ITI opened the lecture session form instead of the lab form."),
                 None]), \
             patch.object(schedule, "fill_prepared_session", return_value="saved") as fill, \
             patch.object(schedule, "close_dialog"), patch.object(schedule, "dump"), \
             patch.object(schedule, "ensure_schedule_type"):
            result = schedule.enter_row(None, row, None, self.track)
        self.assertEqual(result, ("saved", 574700))
        self.assertEqual(moves, [(574633, "2026-12-22"), (574633, "2026-12-21")])
        add.assert_called_once()
        fill.assert_called_once()
        self.assertEqual(row["fill_id"], 574700)

    def test_replace_does_not_create_another_session_when_the_form_is_wrong(self):
        existing = dict(id=42, TrackManualID=9, title="Data", InstructorName="A", Room="", isOnline=False,
                        timeID=1, SessionDate="2026-12-20", TypeName="Lab")
        row = dict(self.row, existing=existing, fill_id=42, course_id="9")
        with patch.object(schedule, "feed", return_value=[existing]), \
             patch.object(schedule, "prepare_session", side_effect=schedule.ScheduleError(
                 "ITI opened the lecture session form instead of the lab form.")), \
             patch.object(schedule, "drop_course") as add, \
             patch.object(schedule, "close_dialog"), patch.object(schedule, "dump"):
            with self.assertRaisesRegex(schedule.ScheduleError, "lecture session form"):
                schedule.enter_row(None, row, None, self.track)
            add.assert_not_called()

    def test_continue_skips_conflict_and_cancel_stops_before_next_row(self):
        rows = [self.row, dict(self.row, line=3, slot=2)]
        for proceed in (True, False):
            busy = Mock(return_value=proceed)
            with self.subTest(proceed=proceed), tempfile.TemporaryDirectory() as tmp, \
                 patch.object(schedule, "OUT", Path(tmp)), patch.object(schedule, "sync_playwright"), \
                 patch.object(schedule, "login"), patch.object(schedule, "open_track", return_value=self.track), \
                 patch.object(schedule, "feed_all", return_value=[]), patch.object(schedule, "set_type"), \
                 patch.object(schedule, "course_list", return_value=[["1", "Data"]]), \
                 patch.object(schedule, "enter_row", side_effect=[
                     schedule.InstructorConflict("Instructor is busy"), ("saved", 123)]) as enter:
                result = schedule.run_schedule(__file__, "test", "test", prepared_rows=rows,
                                               busy_fn=busy, log_fn=lambda _: None)
                busy.assert_called_once()
                self.assertEqual(result["cancelled"], not proceed)
                self.assertEqual(enter.call_count, 2 if proceed else 1)
                # The empty calendar cannot confirm the second submission.
                self.assertEqual([item[0] for item in result["log"]], ["BUSY", "CHECK"] if proceed else ["BUSY"])
                self.assertIn("BUSY", (Path(tmp) / "entry_log.csv").read_text(encoding="utf-8-sig"))
