"""Reproduce ITI's blocking save receipt in a local, offline browser page."""

import time
import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright

import iti_schedule as schedule


class SessionSaveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(3000)
        self.page.set_content("""
            <input name="ctl00$ContentPlaceHolder1$RadioButtonListCourslist"
                   id="ContentPlaceHolder1_RadioButtonListCourslist_1" type="radio" value="2">
            <label for="ContentPlaceHolder1_RadioButtonListCourslist_1">Lab</label>
            <div id="ctl00_LinkButton11_ModalPopupExtender_backgroundElement"
                 style="position:fixed;inset:0"></div>
            <div id="divSession" style="position:fixed;top:100px">
                <button id="ContentPlaceHolder1_AddSession21_btnSaveLec"
                        onclick="this.hidden=true; receipt.hidden=false">Save</button>
                <div id="receipt" hidden>
                    <span id="ContentPlaceHolder1_AddSession21_lblMessage">Session is saved sucessfully</span>
                    <button id="ContentPlaceHolder1_AddSession21_btnOk" onclick="
                        document.getElementById('divSession').remove();
                        setTimeout(() => document.getElementById(
                            'ctl00_LinkButton11_ModalPopupExtender_backgroundElement').remove(), 250);
                    ">Ok</button>
                </div>
            </div>
        """)

    @patch.object(schedule, "wait_postback")
    def test_lecture_receipt_clears_before_lab(self, _wait):
        row = dict(type="lecture", slot=1, online=True, instructors=["Teacher"], room="")
        with patch.object(schedule, "set_checkbox"), patch.object(schedule, "select_by_text"):
            message = schedule.fill_and_save(self.page, row)
        self.assertEqual(message, "Session is saved sucessfully")
        self.assertFalse(self.page.is_visible(schedule.SESSION_OVERLAY))
        schedule.set_type(self.page, "lab")
        self.assertTrue(self.page.is_checked("input[value='2']"))

    def test_validation_error_is_not_accepted(self):
        self.page.click(schedule.P + "btnSaveLec")
        self.page.locator(schedule.P + "lblMessage").evaluate("el => el.textContent = 'Room unavailable'")
        with self.assertRaisesRegex(schedule.ScheduleError, "Room unavailable"):
            schedule.acknowledge_session_save(self.page)
        self.assertTrue(self.page.is_visible(schedule.P + "btnOk"))

    def test_disabled_lab_instructor_is_not_treated_as_unlinked(self):
        self.page.set_content('<select id="ddlInstructor_0"><option disabled>Teacher</option></select>')
        with self.assertRaises(schedule.InstructorConflict):
            schedule.select_by_text(self.page, "#ddlInstructor_0", ["Teacher"])

    def test_similar_directory_name_is_suggested_not_selected(self):
        self.page.set_content(f'<select id="{schedule.IC[1:]}ddlUser">'
                              '<option>Other</option><option>Noha Abdel Hady</option></select>')
        with self.assertRaises(schedule.MissingOption) as caught:
            schedule.select_by_text(self.page, schedule.IC + "ddlUser", ["Noha Abdelhady"])
        issues = []
        schedule.session_error(caught.exception, {"line": 3, "course": "Lab"}, issues)
        self.assertEqual(issues[0]["choices"], ["Noha Abdel Hady"])
        self.assertEqual(self.page.input_value(schedule.IC + "ddlUser"), "Other")

    def test_busy_notice_blocks_save(self):
        self.page.evaluate("""() => document.body.insertAdjacentHTML('beforeend',
            '<div class="jGrowl-message">Instructor is busy</div>')""")
        row = dict(type="lecture", slot=1, online=True, instructors=["Teacher"], room="")
        with patch.object(schedule, "set_checkbox"), patch.object(schedule, "select_by_text"):
            with self.assertRaisesRegex(schedule.InstructorConflict, "busy"):
                schedule.fill_and_save(self.page, row)
        self.assertTrue(self.page.is_visible(schedule.P + "btnSaveLec"))

    def test_automatically_closed_dialog(self):
        self.page.set_content("<div>Calendar</div>")
        self.assertEqual(schedule.acknowledge_session_save(self.page), "")

    def test_lab_fill_does_not_wait_on_a_lecture_form(self):
        prefix = schedule.P[1:]
        self.page.set_content(f"""
            <div id="divSession">
              <select id="{prefix}ddlLectTime"><option value="2">12:30-3:30</option></select>
              <input id="{prefix}CheckBoxlectureOnline" type="checkbox">
              <select id="{prefix}ddlLecInstructor"><option>Teacher</option></select>
              <button id="{prefix}btnSaveLab">Save</button>
            </div>
        """)
        row = dict(type="lab", slot=2, online=False, instructors=["Teacher"], room="")
        started = time.monotonic()
        with self.assertRaisesRegex(schedule.ScheduleError, "lecture session form instead of the lab form"):
            schedule.fill_and_save(self.page, row)
        self.assertLess(time.monotonic() - started, 2)

    def test_lab_fill_stops_if_the_online_reload_returns_a_lecture_form(self):
        prefix = schedule.P[1:]
        self.page.set_content(f"""
            <div id="divSession">
              <select id="{prefix}ddlLabTime"><option value="2">12:30-3:30</option></select>
              <input id="{prefix}CheckBoxlapOnline" type="checkbox"
                     onclick="divSession.innerHTML = window.lectureForm">
              <script>
                window.lectureForm = `
                  <select id="{prefix}ddlLectTime"><option value="2">12:30-3:30</option></select>
                  <input id="{prefix}CheckBoxlectureOnline" type="checkbox">`;
              </script>
            </div>
        """)
        row = dict(type="lab", slot=2, online=True, instructors=["Teacher"], room="")
        started = time.monotonic()
        with patch.object(schedule, "wait_postback"), patch.object(schedule, "with_postback", side_effect=lambda page, action, **_: action()):
            with self.assertRaisesRegex(schedule.ScheduleError, "lecture session form instead of the lab form"):
                schedule.fill_and_save(self.page, row)
        self.assertLess(time.monotonic() - started, 2)
