"""Read-only verification against simulated ITI calendar records and saved forms."""

import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

import iti_schedule as schedule


TRACK = dict(program="Program", intake="47", branch="Branch", track="Track")
LAB = dict(line=3, where=tuple(TRACK.values()), date=dt.date(2026, 12, 20), slot=2,
           type="lab", course="Data", instructors=["Mariam", "Noha"], online=True, room="")
EVENT = dict(id=42, SessionDate="2026-12-20", timeID=2, TypeName="Lab",
             title="Data", InstructorName="Mariam", isOnline=True, Room="Lab1")


class VerificationTests(unittest.TestCase):
    def test_full_name_sets_and_room_mode(self):
        details = dict(instructors=["NOHA", "Mariam"], rooms=["Lab1"], online=True)
        self.assertEqual(schedule._compare_session(LAB, details)[0], "MATCH")
        for names, reason in [(["Mariam"], "Missing instructor: Noha"),
                              (["Mariam", "Noha", "Ali"], "Unexpected instructor: Ali"),
                              (["Mariam", "Noha Hassan"], "Missing instructor: Noha")]:
            result, _, differences = schedule._compare_session(LAB, dict(details, instructors=names))
            self.assertEqual(result, "DIFFERENT")
            self.assertIn(reason, differences)
        result, _, differences = schedule._compare_session(dict(LAB, online=False, room="Lab2"), details)
        self.assertEqual(result, "DIFFERENT")
        self.assertIn("offline", differences)
        self.assertIn("Lab2", differences)

    def test_wrong_session_and_ambiguous_ids_never_match(self):
        with patch.object(schedule, "read_session_details") as read:
            for fields in (dict(timeID=1), dict(TypeName="Lecture"), dict(SessionDate="2026-12-21"),
                           dict(title="Another course")):
                self.assertEqual(schedule._verify_row(None, LAB, [dict(EVENT, **fields)])[0], "MISSING")
            for records in ([EVENT, dict(EVENT, id=43)], [dict(EVENT, id=None)]):
                self.assertEqual(schedule._verify_row(None, LAB, records)[0], "CHECK")
            self.assertEqual(schedule._verify_row(None, dict(LAB, saved_id=55), [EVENT])[0], "CHECK")
            read.assert_not_called()

    def test_submitted_id_is_not_reported_missing_when_filters_fail(self):
        labeled = dict(EVENT, TypeName="Soft Skills", title="AI and Machine Learning Data")
        with patch.object(schedule, "read_session_details", return_value=dict(
                instructors=["Noha", "Mariam"], rooms=["Lab1"], online=True)):
            result = schedule._verify_row(None, dict(LAB, saved_id=42), [labeled])
        self.assertEqual(result[0], "MATCH")
        missing = schedule._verify_row(None, dict(LAB, saved_id=42), [])
        self.assertEqual(missing[0], "CHECK")
        self.assertIn("42", missing[2])

    def run_track(self, rows, initial, final, details, **kwargs):
        with tempfile.TemporaryDirectory() as tmp, patch.object(schedule, "OUT", Path(tmp)), \
             patch.object(schedule, "sync_playwright"), patch.object(schedule, "login"), \
             patch.object(schedule, "open_track", return_value=TRACK), patch.object(schedule, "set_type"), \
             patch.object(schedule, "course_list", return_value=[["9", "Data"]]), \
             patch.object(schedule, "feed_all", side_effect=[initial, final]), \
             patch.object(schedule, "read_session_details", side_effect=details), \
             patch.object(schedule, "enter_row", return_value=("saved", 42)) as submit:
            result = schedule.run_schedule(__file__, "demo", "demo", prepared_rows=rows,
                                           log_fn=lambda _: None, **kwargs)
            report = (Path(tmp) / "verify_report.csv").read_text(encoding="utf-8-sig")
            self.assertIn("expected (file)", report)
            self.assertIn("actual (ITI)", report)
            self.assertIn("session status,session_id", report)
            return result, submit.call_count

    def test_kept_sessions_verified_even_if_nothing_written(self):
        for verify_only in (True, False):
            details = dict(instructors=["Noha", "Mariam"], rooms=["Lab1"], online=True)
            result, count = self.run_track([LAB], [EVENT], [EVENT], [details], verify_only=verify_only)
            self.assertEqual(count, 0)
            self.assertEqual(result["report"][0][2], "MATCH")
            self.assertEqual(result["report"][0][-2:], ["Already in ITI", 42])
            self.assertIn("Noha", result["report"][0][6])
            self.assertIn("Noha", result["report"][0][8])

    def test_save_requires_confirmed_match_and_kept_row_is_checked(self):
        lecture = dict(LAB, line=2, slot=1, type="lecture", instructors=["Mariam"])
        earlier = dict(EVENT, id=41, timeID=1, TypeName="Lecture")
        first = dict(instructors=["Mariam"], rooms=["Lect1"], online=True)
        for instructors, status in [(["Mariam"], "CHECK"), (["Noha", "Mariam"], "OK")]:
            second = dict(instructors=instructors, rooms=["Lab1"], online=True)
            result, count = self.run_track([lecture, LAB], [earlier], [earlier, EVENT], [first, second])
            self.assertEqual(count, 1)
            self.assertEqual([r[1] for r in result["report"]], [2, 3])
            self.assertEqual(result["log"][0][0], status)

    def test_unavailable_details_are_not_reported_as_missing_instructors(self):
        result, _ = self.run_track([LAB], [], [EVENT], [schedule.ScheduleError("Closed session")])
        self.assertEqual(result["log"][0][0], "CHECK")
        self.assertEqual(result["report"][0][2], "EXISTS")
        self.assertEqual(result["report"][0][-2:], ["In ITI", 42])
        self.assertIn("Calendar only: Mariam", result["report"][0][6])
        self.assertIn("Closed session", result["report"][0][7])
        self.assertNotIn("Missing instructor", result["report"][0][7])

    def test_calendar_confirms_both_sessions_when_details_time_out(self):
        lecture = dict(LAB, line=2, slot=1, type="lecture", instructors=["Mariam"])
        events = [dict(EVENT, id=574611, timeID=1, TypeName="Lecture"), dict(EVENT, id=574612)]
        errors = [schedule.ScheduleError("ITI did not return a fresh details form.") for _ in events]
        result, count = self.run_track([lecture, LAB], events, events, errors, verify_only=True)
        self.assertEqual(count, 0)
        self.assertEqual([row[2] for row in result["report"]], ["EXISTS", "EXISTS"])
        self.assertEqual([row[-2:] for row in result["report"]],
                         [["Already in ITI", 574611], ["Already in ITI", 574612]])

    def test_changed_calendar_is_not_reported_as_confirmed(self):
        result, _ = self.run_track([LAB], [EVENT], [EVENT], [schedule.SessionDisappeared("Removed")],
                                   verify_only=True)
        self.assertEqual(result["report"][0][2], "CHECK")
        self.assertEqual(result["report"][0][-2:], ["Check calendar", ""])


class SessionFormTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        prefix = schedule.P[1:]
        self.page.set_content(f"""
            <div id="calendar"><div class="fc-event">
              <a onclick="deleteSessiton(42,0)"></a>
              <button class="fc-event-title" onclick="divSession.innerHTML=divSession.innerHTML;
                  divSession.hidden=false">Data</button>
            </div></div>
            <div id="divSession" hidden>
              <button id="ContentPlaceHolder1_close" onclick="divSession.hidden=true">Close</button>
              <input id="{prefix}hfSessionID" type="hidden" value="42">
              <span id="{prefix}lblDate">20/12/2026</span>
              <select id="{prefix}ddlLabTime"><option value="2">12:30-3:30</option></select>
              <input id="{prefix}CheckBoxlapOnline" type="checkbox" checked>
              <select id="{prefix}DLLab_ddlLabRoom_0"><option value="80">Lab1</option></select>
              <select id="{prefix}DLLab_lsLabInstructor_0" multiple hidden>
                <option selected>Noha</option><option>Other</option><option selected>Mariam</option>
              </select>
              <button id="{prefix}btnSaveLab" onclick="window.wrote=true">Save</button>
            </div>
        """)

    def test_reads_selected_options_and_closes_without_saving(self):
        with patch.object(schedule, "feed_all", return_value=[EVENT, dict(EVENT, InstructorName="Noha")]), \
             patch.object(schedule, "wait_postback"):
            report = schedule.verify(self.page, [LAB])
        self.assertEqual(report[0][1], "MATCH")
        self.assertIn("Noha; Mariam", report[0][5])
        self.assertFalse(self.page.is_visible("#divSession"))
        self.assertFalse(self.page.evaluate("Boolean(window.wrote)"))

    def test_all_groups_and_stale_form_protection(self):
        self.page.evaluate("""() => {
            const list = document.querySelector('select[multiple]');
            list.options[0].selected = false;
            const group = list.cloneNode(false);
            group.id = group.id.replace('_0','_1');
            group.add(new Option('Noha', '2', true, true));
            list.after(group);
        }""")
        with patch.object(schedule, "open_session"), patch.object(schedule, "close_dialog"):
            self.assertEqual(schedule._verify_row(self.page, LAB, [EVENT])[0], "MATCH")
            with self.assertRaises(schedule.ScheduleError):
                schedule.read_session_details(self.page, 43, LAB)

    def test_undrawn_sessions_require_calendar_selection_then_details_postback(self):
        prefix = schedule.P[1:]
        self.page.set_content(f"""
            <select id="ContentPlaceHolder1_DDLTrack"><option>123</option></select>
            <select id="ContentPlaceHolder1_ddlIntake"><option>47</option></select>
            <div id="divSession" hidden>
              <input id="{prefix}hfSessionID" type="hidden">
              <input id="{prefix}hfPlatformIntakeID" type="hidden">
            </div>
            <script>
              const events = [
                {{id: '41', start: 1797724800, InstructorName: 'Mariam'}},
                {{id: '42', start: 1797724800, InstructorName: 'Mariam'}}
              ];
              window.fetch = async () => ({{ok:true, json:async () => events}});
              window.calls = [];
              let selected;
              window.PageMethods = {{UpdateSession: (event, done) => {{
                if (event.PlatformIntakeID !== '123' || event.programintakeid !== '47' ||
                    event.InstructorName !== 'Mariam') throw Error('Wrong event');
                selected = event.id;
                calls.push('select ' + selected);
                done('1');
              }}}};
              window.__doPostBack = key => {{
                if (!key.endsWith('$LinkButton2') || !selected) throw Error('No selected session');
                calls.push('read ' + selected);
                divSession.innerHTML = `
                  <input id="{prefix}hfSessionID" type="hidden" value="${{selected}}">
                  <input id="{prefix}hfPlatformIntakeID" type="hidden" value="123">
                  <span id="{prefix}lblDate">20/12/2026</span>
                  <button onclick="calls.push('save')">Save</button>` + (selected === '41' ? `
                  <select id="{prefix}ddlLectTime"><option value="1">9:00-12:00</option></select>
                  <input type="checkbox" id="{prefix}CheckBoxlectureOnline">
                  <select id="{prefix}ddlLecInstructor"><option selected>Mariam</option></select>
                  <select id="{prefix}ddlLecRoom"><option selected>Lect1</option></select>` : `
                  <select id="{prefix}ddlLabTime"><option value="2">12:30-3:30</option></select>
                  <input type="checkbox" id="{prefix}CheckBoxlapOnline" checked>
                  <select id="{prefix}DLLab_lsLabInstructor_0" multiple>
                    <option selected>Mariam</option><option selected>Noha</option></select>`);
                selected = null;
              }};
            </script>
        """)
        lecture = dict(LAB, slot=1, type="lecture", instructors=["Mariam"], online=False, room="Lect1")
        with patch.object(schedule, "wait_postback"), \
             patch.object(self.page, "wait_for_selector", side_effect=schedule.BrowserTimeout("not drawn")), \
             patch.object(schedule, "feed_all", return_value=[dict(EVENT, id=41, timeID=1, TypeName="Lecture"), EVENT]):
            report = schedule.verify(self.page, [lecture, LAB])
        self.assertEqual([item[1] for item in report], ["MATCH", "MATCH"])
        self.assertIn("Mariam; Noha", report[1][5])
        self.assertEqual(self.page.evaluate("calls"), ["select 41", "read 41", "select 42", "read 42"])

    def test_details_are_retried_after_a_stale_form(self):
        opens = {"n": 0}
        real_open = schedule.open_session

        def opener(page, session_id, day, read_only=False):
            opens["n"] += 1
            if opens["n"] == 1:
                raise schedule.ScheduleError(
                    f"ITI did not return a fresh details form for session {session_id}.")
            return real_open(page, session_id, day, read_only=read_only)

        with patch.object(schedule, "open_session", side_effect=opener), \
             patch.object(schedule, "wait_postback"):
            status, actual, _, session_id = schedule._verify_row(self.page, LAB, [EVENT])
        self.assertEqual(opens["n"], 2)
        self.assertEqual(status, "MATCH")
        self.assertEqual(session_id, 42)
        self.assertIn("Noha", actual)

    def test_lab_details_reopen_when_iti_shows_the_lecture_form(self):
        prefix = schedule.P[1:]
        self.page.set_content(f"""
            <input name="ctl00$ContentPlaceHolder1$RadioButtonListCourslist"
                   id="ContentPlaceHolder1_RadioButtonListCourslist_0" type="radio" value="1" checked>
            <label for="ContentPlaceHolder1_RadioButtonListCourslist_0">Lecture</label>
            <input name="ctl00$ContentPlaceHolder1$RadioButtonListCourslist"
                   id="ContentPlaceHolder1_RadioButtonListCourslist_1" type="radio" value="2">
            <label for="ContentPlaceHolder1_RadioButtonListCourslist_1"
                   onclick="lecture.checked=false; lab.checked=true">Lab</label>
            <div id="calendar"><div class="fc-event">
              <a onclick="deleteSessiton(42,0)"></a>
              <button class="fc-event-title" onclick="showForm()">Data</button>
            </div></div>
            <div id="divSession">
              <button id="ContentPlaceHolder1_close" onclick="divSession.hidden=true">Close</button>
            </div>
            <script>
              const lecture = document.getElementById('ContentPlaceHolder1_RadioButtonListCourslist_0');
              const lab = document.getElementById('ContentPlaceHolder1_RadioButtonListCourslist_1');
              function showForm() {{
                divSession.hidden = false;
                divSession.innerHTML = lab.checked ? `
                  <button id="ContentPlaceHolder1_close" onclick="divSession.hidden=true">Close</button>
                  <input id="{prefix}hfSessionID" type="hidden" value="42">
                  <span id="{prefix}lblDate">20/12/2026</span>
                  <select id="{prefix}ddlLabTime"><option value="2">12:30-3:30</option></select>
                  <input id="{prefix}CheckBoxlapOnline" type="checkbox" checked>
                  <select id="{prefix}DLLab_ddlLabRoom_0"><option value="80">Lab1</option></select>
                  <select id="{prefix}DLLab_lsLabInstructor_0" multiple>
                    <option selected>Noha</option><option selected>Mariam</option></select>
                ` : `
                  <button id="ContentPlaceHolder1_close" onclick="divSession.hidden=true">Close</button>
                  <input id="{prefix}hfSessionID" type="hidden" value="42">
                  <span id="{prefix}lblDate">20/12/2026</span>
                  <select id="{prefix}ddlLectTime"><option value="2">12:30-3:30</option></select>
                  <input id="{prefix}CheckBoxlectureOnline" type="checkbox" checked>
                  <select id="{prefix}ddlLecInstructor"><option selected>Mariam</option></select>
                `;
              }}
              showForm();
            </script>
        """)
        with patch.object(schedule, "wait_postback"):
            status, actual, _, _ = schedule._verify_row(self.page, LAB, [EVENT])
        self.assertEqual(status, "MATCH")
        self.assertIn("Noha", actual)
        self.assertTrue(self.page.is_checked("#ContentPlaceHolder1_RadioButtonListCourslist_1"))

    def test_postback_can_refresh_the_same_controls_in_place(self):
        self.page.evaluate("""() => {
            document.querySelector('.fc-event-title').onclick = () => {
                window.__pbDone = 1;
                document.querySelector('select[multiple]').options[0].selected = false;
            };
        }""")
        with patch.object(schedule, "wait_postback"):
            status, actual, reason, _ = schedule._verify_row(self.page, LAB, [EVENT])
        self.assertEqual(status, "DIFFERENT")
        self.assertNotIn("Noha", actual)
        self.assertIn("Missing instructor: Noha", reason)
