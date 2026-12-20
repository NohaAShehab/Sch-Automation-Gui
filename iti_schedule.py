"""
ITI Management System - Part 2: enter a track's sessions from OpenDocument, Excel or CSV.

File columns (see schedule_template.xlsx):
    program     e.g. Professional Training Program   (part of the name is enough)
    intake      e.g. Intake 47
    branch      e.g. Mansoura
    track       e.g. AI and Machine Learning
    date        2027-01-03  (or an Excel date)
    time        09:00-12:00 | 12:30-15:30 | 16:00-19:00
    course      course name as the system shows it (the code prefix like "AI/ML1/100" is optional)
    type        Lecture | Lab
    instructors one full name for Lecture; separate multiple Lab names with commas or semicolons
    mode        Online | Offline
    room        optional - empty means "any room"

For every row it does what you would do by hand:
    1. drags the course onto the day (creates an empty, red session),
       - if an empty (red, no instructor) session of that course/type is already on that day, it uses it;
       - if one sits on another day, it moves it to this day first (like dragging it), then uses it;
    2. opens that session, picks time, Online, instructor(s) and room,
    3. clicks Save Changes and checks the result.

Safety:
  * The CLI asks for confirmation only if ASK_BEFORE_WRITING is enabled.
  * Existing sessions are skipped unless explicitly selected for replacement in the GUI.
  * --limit 1 enters only the first row, good for a first test.

Run (no parameters - settings are in the SETTINGS block below; it asks only for username/password):
    python iti_schedule.py

Optional parameters for advanced use:
    (program/intake/branch/track come from the file; --program etc. only fill empty cells)
    python iti_schedule.py schedule.xlsx --limit 1
"""

import argparse
import csv
import datetime as dt
import getpass
import re
import sys
from collections import Counter
from difflib import get_close_matches
from pathlib import Path

from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout, sync_playwright

from iti_files import schedule_records
from iti_track import (  # part 1
    LoginError,
    TrackError,
    app_dir,
    log,
    login,
    open_track,
    set_logger,
    settle,
    OUT,
)

# ============================== SETTINGS ==============================
# Just run:  python iti_schedule.py   - it asks only for username and password.
SCHEDULE_FILE = "schedule.xlsx"     # your file, next to this script (or a full path)
ASK_BEFORE_WRITING = False          # True = show the plan and wait for "yes" before writing
ADD_MISSING_INSTRUCTORS = True      # link an instructor to the course when they are not in the session's list
CHECK_ONLY_FIRST = False            # True = only compare the file with the system, write nothing
# ======================================================================

P = "#ContentPlaceHolder1_AddSession21_"
SESSION_OVERLAY = "#ctl00_LinkButton11_ModalPopupExtender_backgroundElement"
SLOTS = {9: 1, 12: 2, 16: 3, 4: 3}          # start hour -> timeID
SLOT_TEXT = {1: "9:00-12:00", 2: "12:30-3:30", 3: "4:00-7:00"}


class ScheduleError(RuntimeError):
    """The schedule or a session cannot be processed."""


class InstructorConflict(ScheduleError):
    """A linked instructor is unavailable, or ITI reported a booking conflict."""


class SessionDisappeared(ScheduleError):
    """The latest calendar pull no longer contains the previously identified session."""


def instructor_conflict(message, instructors=()):
    text = norm(message)
    if not text or re.search(r"\bnot busy\b", text):
        return False
    if text.rstrip(".!") == "busy":
        return True
    person = re.search(r"\b(instructors?|lecturers?|trainers?|teachers?)\b|المحاضر|المدرب", text)
    if not person and not any(norm(name) in text for name in instructors):
        return False
    return bool(re.search(
        r"\b(busy|occupied|unavailable|not available|conflicts?|clash|overlap|double.booked"
        r"|already (?:has|have|booked|assigned to another|scheduled|teaching|reserved))\b"
        r"|مشغول|تعارض|غير متاح", text))


# ---------------------------------------------------------------- file
def norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def strip_code(s):
    """'AI/ML1/100 Machine Learning I' -> 'machine learning i'"""
    return norm(re.sub(r"^\S+/\S+/\S+\s+", "", str(s or "")))


def parse_date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    s = str(v).strip()
    for f in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(s, f).date()
        except ValueError:
            pass
    raise ValueError(f"bad date '{v}' (use YYYY-MM-DD)")


def parse_slot(v):
    m = re.match(r"\s*(\d{1,2})", str(v))
    if not m or int(m.group(1)) not in SLOTS:
        raise ValueError(f"bad time '{v}' (use 09:00-12:00, 12:30-15:30 or 16:00-19:00)")
    return SLOTS[int(m.group(1))]


def read_rows(path):
    rows, errors = [], []
    for n, r in schedule_records(Path(path)):
        if not any(v not in (None, "") for v in r.values()):
            continue
        try:
            typ = norm(r.get("type"))
            if typ not in ("lecture", "lab"):
                raise ValueError(f"bad type '{r.get('type')}' (Lecture or Lab)")
            mode = norm(r.get("mode") or "offline")
            if mode not in ("online", "offline"):
                raise ValueError(f"bad mode '{r.get('mode')}' (Online or Offline)")
            names = str(r.get("instructors") or r.get("instructor") or "")
            inst = [name.strip() for name in re.split(r"[,;]", names) if name.strip()]
            if not inst:
                raise ValueError("Enter the instructor’s full name as it appears in ITI.")
            if typ == "lecture" and len(inst) > 1:
                raise ValueError("a Lecture takes one instructor")
            rows.append({
                "line": n, "date": parse_date(r.get("date")), "slot": parse_slot(r.get("time")),
                "course": str(r.get("course") or "").strip(), "type": typ, "instructors": inst,
                "online": mode == "online", "room": str(r.get("room") or "").strip(),
                "where": tuple(str(r.get(k) or "").strip() for k in ("program", "intake", "branch", "track")),
            })
        except Exception as e:  # noqa: BLE001
            errors.append(f"row {n}: {e}")
    return rows, errors


def slot_key(row):
    return tuple(map(norm, row["where"])), row["date"], row["slot"]


def resolve_file_rows(rows, choose):
    """Keep one row per session. Later choices compare against the previous winner."""
    selected = {}
    for row in rows:
        key = (slot_key(row), strip_code(row["course"]), row["type"])
        if key in selected:
            replace = choose(selected[key], row)
            if replace is None:
                raise Cancelled("Duplicate review cancelled. Reload the file to review it again.")
            if not replace:
                continue
        selected[key] = row
    return list(selected.values())


def overlapping_rows(rows):
    """Distinct sessions can share a slot. Offer both instead of assuming a duplicate."""
    slots = {}
    for row in rows:
        earlier = slots.setdefault(slot_key(row), [])
        for other in earlier:
            yield other, row
        earlier.append(row)


# ---------------------------------------------------------------- page helpers
HOOK = """() => {
    if (!window.__pbHooked && window.Sys && Sys.WebForms) {
        window.__pbDone = 0;
        Sys.WebForms.PageRequestManager.getInstance().add_endRequest(() => { window.__pbDone++; });
        window.__pbHooked = true;
    }
    return window.__pbDone || 0;
}"""


def with_postback(page, action, expect=True, timeout=30000):
    """Run `action` and wait until the site's partial reload it causes has really finished."""
    n = page.evaluate(HOOK)
    action()
    if expect:
        try:
            page.wait_for_function(f"() => (window.__pbDone || 0) > {n}", timeout=timeout)
        except Exception:  # noqa: BLE001
            log("    note: the page did not reload after a change; continuing")
    wait_postback(page, 1000)


def wait_postback(page, extra=800):
    page.wait_for_function(
        "() => !(window.Sys && Sys.WebForms && Sys.WebForms.PageRequestManager"
        " && Sys.WebForms.PageRequestManager.getInstance().get_isInAsyncPostBack())",
        timeout=30000,
    )
    settle(page, extra)


def set_type(page, typ):
    want = "1" if typ == "lecture" else "2"
    cur = page.eval_on_selector_all(
        "input[name='ctl00$ContentPlaceHolder1$RadioButtonListCourslist']",
        "els => (els.find(e => e.checked) || {}).value")
    if cur != want:
        page.click(f"label[for='ContentPlaceHolder1_RadioButtonListCourslist_{int(want) - 1}']")
        wait_postback(page, 2000)


def ensure_schedule_type(page, typ):
    """Select Lecture or Lab when the track radios are on the page."""
    if page is None:
        return
    if page.query_selector("input[name='ctl00$ContentPlaceHolder1$RadioButtonListCourslist']"):
        set_type(page, typ)


def session_form_kind(page):
    """Return 'lab' or 'lecture' from the open Session window, if it is loaded."""
    if page is None:
        return None
    form = page.query_selector("#divSession")
    if not form:
        return None
    if form.query_selector("select[id*='LabTime']"):
        return "lab"
    if form.query_selector("select[id*='LectTime']"):
        return "lecture"
    return None


def course_list(page):
    return page.eval_on_selector_all(
        "#external-events div.external-event", "els => els.map(e => [e.id, e.innerText.trim()])")


def find_course(courses, name):
    n, s = norm(name), strip_code(name)
    hits = [c for c in courses if norm(c[1]) == n or strip_code(c[1]) == s]
    if not hits:
        hits = [c for c in courses if s and s in strip_code(c[1])]
    return hits[0] if len(hits) == 1 else None


def feed(page, day):
    """Sessions of the selected track around a date, straight from the calendar's data feed."""
    return page.evaluate(
        """async (d) => {
            const v = document.getElementById('ContentPlaceHolder1_DDLTrack').value;
            const t = new Date(d[0], d[1] - 1, d[2]);
            const s = Math.floor(t / 1000) - 86400, e = s + 3 * 86400;
            const r = await fetch('JsonResponse1.ashx?PlatformIntake=' + v + '&start=' + s + '&end=' + e);
            return await r.json();
        }""", [day.year, day.month, day.day])


def feed_all(page, days_back=400, days_ahead=400):
    """Every session of the selected track in a wide window."""
    return page.evaluate(
        """async (a) => {
            const v = document.getElementById('ContentPlaceHolder1_DDLTrack').value;
            const now = Math.floor(Date.now() / 1000);
            const r = await fetch('JsonResponse1.ashx?PlatformIntake=' + v + '&start=' + (now - a[0] * 86400) + '&end=' + (now + a[1] * 86400),
                                  {cache: 'no-store'});
            return await r.json();
        }""", [days_back, days_ahead])


def track_sessions(page, rows):
    """Keep the planning window, but never exclude a date requested by the file."""
    today = dt.date.today()
    dates = [row["date"] for row in rows]
    return feed_all(page, max(400, (today - min(dates, default=today)).days + 2),
                    max(400, (max(dates, default=today) - today).days + 2))


def move_session(page, session_id, type_id, day):
    """Exactly what the page does when a session is dragged to another day."""
    res = page.evaluate(
        """(a) => new Promise((ok, bad) => {
            const d = new Date(a.y, a.m - 1, a.d);
            const pad = n => String(n).padStart(2, '0');
            const txt = d.format ? d.format("MM-dd-yyyy hh:mm:ss tt")
                                 : pad(a.m) + '-' + pad(a.d) + '-' + a.y + ' 12:00:00 AM';
            const ddl = document.getElementById('ContentPlaceHolder1_ddlIntake');
            const trk = document.getElementById('ContentPlaceHolder1_DDLTrack');
            PageMethods.UpdateSessionTime({
                id: a.id, SessionDate: txt, TypeID: a.type,
                programintakeid: ddl.options[ddl.selectedIndex].value,
                PlatformIntakeID: trk.options[trk.selectedIndex].value,
            }, r => ok(String(r)), e => bad(e.get_message ? e.get_message() : String(e)));
        })""", {"id": session_id, "type": type_id, "y": day.year, "m": day.month, "d": day.day})
    msgs = {"1": None, "2": "can't change a joint session time", "3": "can't move a lab or Soft Skills session",
            "4": "time slot or instructor is busy", "5": "schedule is closed for this date",
            "6": "schedule is closed, check Track Budget"}
    if res == "4":
        raise InstructorConflict(msgs[res])
    if res != "1":
        raise RuntimeError(f"move refused: {msgs.get(res, res)}")


def same_day(ev, day):
    value = str(ev.get("SessionDate") or "")
    if value.startswith(day.isoformat()):
        return True
    for fmt in ("%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return dt.datetime.strptime(value[:10], fmt).date() == day
        except ValueError:
            pass
    return False


def drop_course(page, course_id, day):
    """Exactly what the page does when a course is dropped on a day."""
    return page.evaluate(
        """(a) => new Promise((ok, bad) => {
            const el = document.getElementById(a.id);
            const obj = jQuery.extend({}, jQuery(el).data('eventObject'));
            obj.SessionDate = new Date(a.y, a.m - 1, a.d);
            const ddl = document.getElementById('ContentPlaceHolder1_ddlIntake');
            obj.programintakeid = ddl.options[ddl.selectedIndex].value;
            PageMethods.addCoursedrop(obj, r => ok(String(r)), e => bad(e.get_message ? e.get_message() : String(e)));
        })""", {"id": course_id, "y": day.year, "m": day.month, "d": day.day})


def open_session(page, session_id, day, *, read_only=False):
    """Open the Session window for one session.

    The site's calendar often does not draw the sessions after the track is chosen by a script,
    so if the session is not on screen we do exactly what clicking it does:
    PageMethods.UpdateSession(<the session>) and then the hidden LinkButton2 postback.
    """
    sel = f"#calendar .fc-event:has(a[onclick*='deleteSessiton({session_id},']) .fc-event-title"
    page.evaluate(
        "(d) => { try { const c = jQuery('#calendar'); c.fullCalendar('gotoDate', d[0], d[1] - 1, d[2]);"
        " c.fullCalendar('refetchEvents'); } catch (e) {} }", [day.year, day.month, day.day])
    try:
        page.wait_for_selector(sel, timeout=2500 if read_only else 5000)
    except BrowserTimeout:
        drawn = False
    else:
        drawn = True
    if read_only:
        page.evaluate(HOOK)
        page.evaluate("""() => {
            window.__sessionRead = {
                time: document.querySelector('#divSession select[id*="Time"]'),
                postbacks: window.__pbDone || 0
            };
        }""")
    if drawn:
        page.click(sel)
    else:
        # calendarscript.js: eventClick selects the existing event on the server
        # before updateSuccess loads LinkButton2. Neither step submits the form.
        # Use ITI's own event, never the proposed file values, for this request.
        res = page.evaluate(
            """async (a) => {
                const v = document.getElementById('ContentPlaceHolder1_DDLTrack').value;
                const ddl = document.getElementById('ContentPlaceHolder1_ddlIntake');
                const t = new Date(a.y, a.m - 1, a.d);
                const s = Math.floor(t / 1000) - 86400, e = s + 3 * 86400;
                const response = await fetch('JsonResponse1.ashx?PlatformIntake=' + v + '&start=' + s + '&end=' + e,
                                             {cache: 'no-store'});
                if (!response.ok) return 'unavailable';
                const list = await response.json();
                const ev = list.find(x => String(x.id) === String(a.id));
                if (!ev) return 'not-found';
                const obj = Object.assign({}, ev);
                obj.start = new Date(parseInt(ev.start, 10) * 1000);
                obj.end = ev.end ? new Date(parseInt(ev.end, 10) * 1000) : obj.start;
                obj.allDay = true;
                obj.SessionDate = obj.start;
                obj.PlatformIntakeID = v;
                obj.programintakeid = ddl.options[ddl.selectedIndex].value;
                document.getElementById('ContentPlaceHolder1_AddSession21_hfSessionID').value = ev.id;
                document.getElementById('ContentPlaceHolder1_AddSession21_hfPlatformIntakeID').value = v;
                return await new Promise(ok => PageMethods.UpdateSession(obj, r => ok(String(r)),
                                                  err => ok('error: ' + (err.get_message ? err.get_message() : err))));
            }""", {"id": session_id, "y": day.year, "m": day.month, "d": day.day})
        if res == "not-found":
            raise SessionDisappeared(f"ITI no longer lists session {session_id} on {day}. Refresh the schedule.")
        if res in ("0", "3", "unavailable") or res.startswith("error"):
            raise ScheduleError({"0": "ITI has closed the schedule for this date.",
                                 "3": "ITI has closed the schedule. Check the track budget."}.get(
                                     res, "ITI could not load the saved event. Please reopen the track."))
        page.evaluate("() => __doPostBack('ctl00$ContentPlaceHolder1$LinkButton2', '')")
    wait_postback(page, 1500)
    if read_only:
        # ASP.NET can either replace the controls or refresh them in place.
        # Setting the hidden ID on its own is not evidence that the details loaded.
        try:
            page.wait_for_function("""id => {
                const time = document.querySelector('#divSession select[id*="Time"]');
                const current = document.querySelector('#divSession input[id$="hfSessionID"]');
                const before = window.__sessionRead;
                return time && current?.value === String(id) &&
                    (!before || time !== before.time || (window.__pbDone || 0) > before.postbacks);
            }""", arg=session_id, timeout=10000)
        except BrowserTimeout as exc:
            raise ScheduleError(f"ITI did not return a fresh details form for session {session_id}.") from exc
        return
    page.wait_for_selector("#divSession select[id*='Time']", state="attached", timeout=20000)
    if not page.is_visible("#divSession"):
        page.evaluate("() => { const d = document.getElementById('divSession'); if (d) d.style.display = 'block'; }")
    title = page.inner_text("#ContentPlaceHolder1_AddSession21_lblDate") if page.query_selector(
        "#ContentPlaceHolder1_AddSession21_lblDate") else ""
    if title and day.strftime("%d/%m/%Y") not in title:
        log(f"    note: the Session window shows '{title}' (expected {day:%d/%m/%Y})")


def ensure_session_form(page, session_id, row, *, read_only=False):
    """Reopen the session if ITI loaded the lecture form for a lab, or the reverse."""
    if page is None:
        return
    kind = session_form_kind(page)
    if kind == row["type"]:
        return
    opened = kind or "unavailable"
    log(f"    note: ITI opened the {opened} form; reopening session {session_id} as {row['type']}")
    close_dialog(page)
    ensure_schedule_type(page, row["type"])
    open_session(page, session_id, row["date"], read_only=read_only)
    kind = session_form_kind(page)
    if kind != row["type"]:
        raise ScheduleError(
            f"ITI opened the {kind or 'unavailable'} session form instead of the {row['type']} form."
        )


class MissingOption(RuntimeError):
    def __init__(self, missing, options, field="option"):
        super().__init__(f"ITI couldn’t find this {field}: {', '.join(missing)}. "
                         "Check the spelling in your schedule.")
        self.missing = missing
        self.options = options
        self.field = field


def similar_instructors(name, options):
    """Rank ITI spellings for review only. Never select an instructor by similarity."""
    def key(text):
        return "".join(text.casefold().split())

    target = key(name)
    names = {}
    counts = Counter(" ".join(option.split()) for option in options)
    for text, count in counts.items():
        if count == 1 and not re.search(r"[,;]", text) and any(c.isalpha() for c in text):
            names.setdefault(key(text), []).append(text)
    matches = get_close_matches(target, names, n=3, cutoff=0.82)
    return [text for match in matches for text in names[match] if norm(text) != norm(name)][:3]


def friendly_error(error):
    if isinstance(error, BrowserTimeout):
        return "ITI took too long to respond. Verify the schedule before trying again."
    if isinstance(error, BrowserError):
        return "The app lost contact with the ITI page. Check your connection and verify before retrying."
    if isinstance(error, PermissionError):
        return "The file is locked or inaccessible. Close it in other apps and check your permissions."
    if isinstance(error, TrackError) and ". Options:" in str(error):
        return str(error).split(". Options:")[0] + ". Check the full name in your schedule against ITI."
    return str(error) or "Something went wrong. Verify your schedule before trying again."


def session_error(error, row, issues):
    prefix = f"Row {row['line']}: "
    if not isinstance(error, MissingOption) or error.field != "instructor":
        return prefix + friendly_error(error)
    messages = []
    for name in error.missing:
        choices = similar_instructors(name, error.options)
        issues.append(dict(line=row["line"], course=row["course"], name=name, choices=choices))
        hint = f"Did you mean “{choices[0]}”?" if choices else "Check the full name in ITI."
        messages.append(f"ITI couldn’t find instructor “{name}”. {hint}")
    return prefix + " ".join(messages)


def select_by_text(page, selector, texts, multiple=False, tries=2):
    """Pick option(s) by visible text and fire the change (postback) like a user; check it stuck."""
    js_pick = """(s, a) => {
            const n = x => x.replace(/\\s+/g, ' ').trim().toLowerCase();
            const missing = [], ambiguous = [];
            const picks = a.texts.map(t => {
                const exact = [...s.options].filter(o => n(o.text) === n(t));
                const hits = exact.length ? exact : [...s.options].filter(o =>
                    n(o.text).includes(n(t)) && (!a.instructor || /\\b(busy|unavailable)\\b/i.test(o.text)));
                if (a.instructor && hits.length > 1) ambiguous.push(t);
                const o = hits[0];
                if (!o) missing.push(t);
                return o;
            }).filter(Boolean);
            if (ambiguous.length) return {ambiguous};
            if (a.instructor) {
                const blocked = picks.find(o => o && (o.disabled || /\\b(busy|unavailable)\\b/i.test(o.text)));
                if (blocked) return {blocked: blocked.text.trim()};
            }
            if (missing.length) return {missing, options: [...s.options].map(o => o.text)};
            const same = a.multiple ? [...s.options].every(o => o.selected === picks.includes(o))
                                    : s.value === picks[0].value;
            if (same) return {same: true};
            if (a.multiple) [...s.options].forEach(o => o.selected = picks.includes(o));
            else s.value = picks[0].value;
            const $s = jQuery(s);
            $s.trigger('change'); $s.trigger('chosen:updated').trigger('liszt:updated');
            return {ok: true, postback: (s.getAttribute('onchange') || '').includes('__doPostBack')};
        }"""
    instructor = selector == IC + "ddlUser" if selector.startswith(IC) else "instructor" in selector.lower()
    options = {"texts": texts, "multiple": multiple, "instructor": instructor}
    for _ in range(tries):
        page.wait_for_selector(selector, state="attached", timeout=20000)
        n = page.evaluate(HOOK)
        res = page.eval_on_selector(selector, js_pick, options)
        if res.get("ambiguous"):
            raise ScheduleError("Several ITI accounts have the name " + ", ".join(res["ambiguous"])
                                + ". Please confirm the correct account directly in ITI.")
        if res.get("blocked"):
            raise InstructorConflict(f"Instructor unavailable: {res['blocked']}")
        if res.get("missing"):
            field = "instructor" if instructor else next(
                (key for key in ("room", "time", "program") if key in selector.lower()), "option")
            raise MissingOption(res["missing"], res["options"], field)
        if res.get("postback"):
            # the change starts a reload of the form: wait until it has completely finished
            try:
                page.wait_for_function(f"() => (window.__pbDone || 0) > {n}", timeout=30000)
            except Exception:  # noqa: BLE001
                log("    note: the page did not reload after a change; continuing")
        wait_postback(page, 1500)
        if instructor:
            check_instructor_messages(page, texts)
        # check the choice is still there after the reload
        again = page.eval_on_selector(selector, js_pick.replace("if (same) return {same: true};",
                                                                "return {same};"),
                                      options)
        if again.get("blocked"):
            raise InstructorConflict(f"Instructor unavailable: {again['blocked']}")
        if again.get("same"):
            return
        log(f"    note: '{texts}' did not stick in {selector}, trying again")
    raise ScheduleError(f"ITI didn’t keep the selection “{', '.join(texts)}”. Check availability and try again.")


def set_checkbox(page, selector, value):
    el = page.query_selector(selector)
    if not el:
        return
    if el.is_disabled():
        if el.is_checked() != value:
            log("    note: the Online box is locked for this session; left as is")
        return
    if el.is_checked() != value:
        with_postback(page, lambda: el.evaluate("e => e.click()"))
        # the Online box reloads the whole form: wait for the time list to be back
        page.wait_for_selector("#divSession select[id*='Time']", state="attached", timeout=30000)


def pick_room(page, selector, room):
    if not page.query_selector(selector) or page.is_disabled(selector):
        return
    if room:
        select_by_text(page, selector, [room])
        return
    has = page.eval_on_selector(selector, "s => !!(s.value && s.value !== '0' && s.value !== '-1')")
    if not has:
        page.eval_on_selector(
            selector,
            """s => { const o = [...s.options].find(o => o.value && o.value !== '0' && o.value !== '-1');
                      if (o) { s.value = o.value; jQuery(s).trigger('change').trigger('chosen:updated').trigger('liszt:updated'); } }""")
        wait_postback(page)


def acknowledge_session_save(page):
    """Dismiss ITI's save receipt before the next row needs the calendar."""
    ok = "#divSession " + P + "btnOk"
    message = ""
    if page.is_visible(ok):
        message = page.inner_text(P + "lblMessage").strip()
        if instructor_conflict(message):
            raise InstructorConflict(message)
        # ITI currently spells "successfully" as "sucessfully".
        if not re.fullmatch(r"session (?:is )?saved suc{1,2}essfully[.!]?", norm(message)):
            raise ScheduleError(message or "Unexpected response while saving the session.")
        page.click(ok)
        wait_postback(page)

    # The backdrop can keep intercepting clicks after the dialog disappears.
    page.wait_for_selector(f"#divSession:visible, {SESSION_OVERLAY}:visible", state="hidden")
    return message


def check_instructor_messages(page, instructors, dialog_conflicts=()):
    if dialog_conflicts:
        raise InstructorConflict(dialog_conflicts[-1])
    messages = page.eval_on_selector_all(
        f"{P}lblMessage:visible, .jGrowl-message:visible",
        "els => els.map(e => e.innerText.trim())")
    for message in messages:
        if instructor_conflict(message, instructors):
            raise InstructorConflict(message)
    return messages


def fill_and_save(page, row, dialog_conflicts=()):
    slot_text = SLOT_TEXT[row["slot"]]
    kind = session_form_kind(page)
    if kind and kind != row["type"]:
        raise ScheduleError(
            f"ITI opened the {kind} session form instead of the {row['type']} form. "
            "Check the session type in ITI and try again."
        )
    if row["type"] == "lecture":
        set_checkbox(page, P + "CheckBoxlectureOnline", row["online"])   # first: it reloads the form
        kind = session_form_kind(page)
        if kind and kind != row["type"]:
            raise ScheduleError(
                f"ITI opened the {kind} session form instead of the {row['type']} form. "
                "Check the session type in ITI and try again."
            )
        select_by_text(page, P + "ddlLectTime", [slot_text])
        select_by_text(page, P + "ddlLecInstructor", row["instructors"])
        check_instructor_messages(page, row["instructors"], dialog_conflicts)
        pick_room(page, P + "ddlLecRoom", row["room"])
        save = P + "btnSaveLec"
    else:
        set_checkbox(page, P + "CheckBoxlapOnline", row["online"])       # first: it reloads the form
        kind = session_form_kind(page)
        if kind and kind != row["type"]:
            raise ScheduleError(
                f"ITI opened the {kind} session form instead of the {row['type']} form. "
                "Check the session type in ITI and try again."
            )
        select_by_text(page, P + "ddlLabTime", [slot_text])
        inst_sel = "#divSession select[id*='Instructor']"
        try:
            page.wait_for_selector(inst_sel, state="attached", timeout=15000)
        except Exception:  # noqa: BLE001
            raise ScheduleError("ITI didn’t show the lab instructor list. Check the lab groups in ITI and try again.")
        ids = page.eval_on_selector_all(inst_sel, "els => els.map(e => e.id)")
        if len(ids) > 1:
            log(f"    note: this lab has {len(ids)} groups; instructors/room are set on group 1 only")
        room_ids = page.eval_on_selector_all("#divSession select[id*='Room']", "els => els.map(e => e.id)")
        if room_ids:
            pick_room(page, "#" + room_ids[0], row["room"])
        multiple = page.eval_on_selector("#" + ids[0], "s => s.multiple")
        if not multiple and len(row["instructors"]) > 1:
            raise ScheduleError("ITI allows one instructor for this lab. Check the group or list one name in the file.")
        select_by_text(page, "#" + ids[0], row["instructors"], multiple=multiple)
        save = P + "btnSaveLab"
    check_instructor_messages(page, row["instructors"], dialog_conflicts)
    page.click(save)
    wait_postback(page, 2500)
    msgs = check_instructor_messages(page, row["instructors"], dialog_conflicts)
    receipt = acknowledge_session_save(page)
    return receipt or (msgs[-1] if msgs else "")


# ---------------------------------------------------------------- main
INSTR_URL = "https://apps.iti.gov.eg/ManagementSystem/Setup/InstructorCourse.aspx"
IC = "#ContentPlaceHolder1_InstructorCourse1_"


def instructor_courses(page, instructor, program):
    page.goto(INSTR_URL)
    settle(page)
    select_by_text(page, IC + "ddlUser", [instructor])
    select_by_text(page, IC + "ddlProgram", [program])
    return page.eval_on_selector_all(IC + "Wizard1_box2View option", "os => os.map(o => [o.value, o.text.trim()])")


def assign_instructor(page, instructor, course, program):
    """Setup > Instructors List: add `course` to `instructor`'s courses, then re-read to confirm."""
    name = strip_code(course)
    if any(strip_code(t) == name for _, t in instructor_courses(page, instructor, program)):
        return "already assigned"
    left = page.eval_on_selector_all(IC + "Wizard1_box1View option", "os => os.map(o => [o.value, o.text.trim()])")
    hits = [o for o in left if strip_code(o[1]) == name]
    if len(hits) != 1:
        raise ScheduleError(f"Couldn’t identify a unique course for “{instructor}”. "
                            f"Check “{course}” in ITI’s Instructors List and link it manually.")
    page.eval_on_selector(IC + "Wizard1_box1View",
                          "(s, v) => [...s.options].forEach(o => o.selected = o.value === v)", hits[0][0])
    page.click(IC + "Wizard1_to2")
    wait_postback(page)
    # the right-hand list is what gets saved: make sure every item in it is selected
    page.eval_on_selector(IC + "Wizard1_box2View", "s => [...s.options].forEach(o => o.selected = true)")
    page.click(IC + "Wizard1_StartNavigationTemplateContainerID_StartNextButton")
    wait_postback(page, 2000)
    fin = page.query_selector("input[type=submit][value*='Finish' i], input[type=submit][value*='Save' i]")
    if fin:
        fin.click()
        wait_postback(page, 2000)
    if not any(strip_code(t) == name for _, t in instructor_courses(page, instructor, program)):
        page.screenshot(path=str(OUT / "assign_failed.png"))
        raise ScheduleError(f"Couldn’t confirm that “{instructor}” was linked to “{course}”. "
                            "Check the course in ITI’s Instructors List before retrying.")
    return "added"


def event_slot(event):
    raw = event.get("timeID")
    if raw not in (None, "", 0, "0"):
        return str(raw)
    hour = re.match(r"\s*(\d{1,2})", str(event.get("SessionTime") or ""))
    if hour and int(hour.group(1)) in SLOTS:
        return str(SLOTS[int(hour.group(1))])
    return ""


def course_matches(event, row):
    course_id = row.get("course_id")
    if course_id and event.get("TrackManualID") not in (None, ""):
        return str(event["TrackManualID"]) == str(course_id)
    wanted = strip_code(row.get("course_name") or row.get("course"))
    title = strip_code(event.get("title"))
    return bool(wanted) and (title == wanted or title.endswith(" " + wanted))


def type_matches(event, row):
    kind = norm(event.get("TypeName"))
    if not kind or kind == row["type"]:
        return True
    # Lecture and Lab stay distinct. Other ITI labels, such as Soft Skills, still belong to the course.
    return kind not in ("lecture", "lab")


def same_course(event, row):
    return type_matches(event, row) and course_matches(event, row)


def matches_slot(event, row):
    return same_day(event, row["date"]) and event_slot(event) == str(row["slot"])


def sessions_in_slot(events, row):
    return [event for event in events if matches_slot(event, row) and same_course(event, row)]


def instructor_busy(events, row, ignore_id=None):
    for event in events:
        if not matches_slot(event, row) or str(event.get("id")) == str(ignore_id or ""):
            continue
        booked = {norm(name) for name in re.split(r"[,;\n|]", event.get("InstructorName") or "")}
        for instructor in row["instructors"]:
            if norm(instructor) in booked:
                course = event.get("title") or "another session"
                return f"{instructor} is already scheduled for {course} at this time."
    return ""


def assert_slot_free(page, row, ignore_id=None):
    """Re-read the day before creating or moving a session."""
    latest = feed(page, row["date"])
    taken = [event for event in sessions_in_slot(latest, row)
             if str(event.get("id")) != str(ignore_id or "")]
    if taken:
        ids = ", ".join(str(event.get("id")) for event in taken if event.get("id"))
        raise ScheduleError(
            f"{row.get('course_name') or row['course']} is already in this time slot"
            + (f" (session {ids})" if ids else "")
            + ". Nothing was added. Verify the existing session instead of submitting again."
        )
    busy = instructor_busy(latest, row, ignore_id)
    if busy:
        raise InstructorConflict(busy)
    return latest


def _read_open_session_form(page, session_id, row):
    data = page.eval_on_selector("#divSession", """(form, prefix) => {
        const field = name => form.querySelector(prefix + name);
        const lab = !!field('ddlLabTime');
        const time = field(lab ? 'ddlLabTime' : 'ddlLectTime');
        const online = field(lab ? 'CheckBoxlapOnline' : 'CheckBoxlectureOnline');
        const selected = selector => {
            const lists = [...form.querySelectorAll(selector)];
            if (!lists.length) return null;
            return lists.flatMap(list => [...list.selectedOptions])
                .filter(o => o.value && o.value !== '0' && o.value !== '-1')
                .map(o => o.text.trim()).filter(Boolean);
        };
        return {
            id: field('hfSessionID')?.value, date: field('lblDate')?.textContent.trim(),
            type: lab ? 'lab' : 'lecture', slot: time?.value, online: online?.checked,
            instructors: selected(lab ? 'select[id*="LabInstructor"]' : prefix + 'ddlLecInstructor'),
            rooms: selected(lab ? 'select[id*="LabRoom"]' : prefix + 'ddlLecRoom')
        };
    }""", P)
    expected = {"id": session_id, "date": row["date"].strftime("%d/%m/%Y"),
                "type": row["type"], "slot": row["slot"]}
    for field, value in expected.items():
        if str(data.get(field)) != str(value):
            raise ScheduleError(f"ITI returned a different {field} for session {session_id}: "
                                f"{data.get(field) or 'blank'} instead of {value}.")
    if (data.get("online") is None or data.get("instructors") is None
            or (row["room"] and data.get("rooms") is None)):
        raise ScheduleError("ITI didn’t show all the requested fields. Check this session in ITI.")
    return data


def read_session_details(page, session_id, row):
    """Read the saved selections, not the calendar's abbreviated InstructorName."""
    stage = "open the session"
    try:
        last_error = None
        for attempt in range(2):
            try:
                if attempt:
                    log(f"   Retrying the saved details for session {session_id}…")
                    close_dialog(page)
                ensure_schedule_type(page, row["type"])
                open_session(page, session_id, row["date"], read_only=True)
                ensure_session_form(page, session_id, row, read_only=True)
                stage = "read the saved fields"
                return _read_open_session_form(page, session_id, row)
            except SessionDisappeared:
                raise
            except (BrowserError, RuntimeError) as exc:
                last_error = exc
                if attempt == 0:
                    continue
                raise
        raise last_error
    except BrowserError as exc:
        log(f"   Session {session_id}: {str(exc).splitlines()[0]}")
        raise ScheduleError(f"Couldn’t {stage} for session {session_id}. See Activity for details.") from exc
    finally:
        try:
            close_dialog(page)
        except BrowserError as exc:
            log(f"   Couldn’t close the session window: {str(exc).splitlines()[0]}")


def _selection_text(instructors, rooms, online):
    names = "; ".join(dict.fromkeys(instructors)) or "No instructor"
    room = ", ".join(dict.fromkeys(rooms or [])) or "No room"
    mode = "Mode not shown" if online is None else ("Online" if online else "Offline")
    return f"{names} | {room} | {mode}"


def _compare_session(row, details):
    expected = {norm(name): name for name in row["instructors"]}
    actual = {norm(name): name for name in details["instructors"]}
    diffs = []
    for name, display in expected.items():
        if name not in actual:
            diffs.append(f"Missing instructor: {display}")
    for name, display in actual.items():
        if name not in expected:
            diffs.append(f"Unexpected instructor: {display}")
    if details["online"] != row["online"]:
        diffs.append("Mode should be " + ("online" if row["online"] else "offline"))
    if row["room"] and {norm(room) for room in details["rooms"]} != {norm(row["room"])}:
        diffs.append(f"Expected room: {row['room']}")
    actual_text = _selection_text(details["instructors"], details["rooms"], details["online"])
    return ("DIFFERENT" if diffs else "MATCH"), actual_text, "; ".join(diffs)


def _verify_row(page, row, sessions):
    matches = [e for e in sessions if matches_slot(e, row) and same_course(e, row)]
    if not matches and row.get("saved_id"):
        matches = [e for e in sessions if str(e.get("id")) == str(row["saved_id"])]
        if matches:
            log(f"   Submitted session {row['saved_id']} was found by ID after the calendar filters missed it.")
    if not matches:
        if row.get("saved_id"):
            return "CHECK", "Calendar not confirmed", (
                f"Session {row['saved_id']} was submitted, but ITI did not show it in this slot. "
                "Check the session in ITI before submitting again."
            ), str(row["saved_id"])
        return "MISSING", "No session", f"No {row['type']} for this course at the scheduled date and time.", ""
    # ITI can repeat a session in the calendar. Never combine distinct sessions.
    ids = {str(e.get("id")) for e in matches}
    session_id = matches[0].get("id")
    if len(ids) != 1 or not session_id:
        return "CHECK", "Not confirmed", "ITI did not identify a unique session. Review the calendar.", ""
    if row.get("saved_id") and str(row["saved_id"]) != str(session_id):
        return "CHECK", "Not confirmed", "The session ID in ITI differs from the one just saved.", ""
    presence = "In ITI" if row.get("saved_id") else "Already in ITI"
    log(f"   {presence} · Session {session_id}. Comparing saved details…")
    try:
        details = read_session_details(page, session_id, row)
    except SessionDisappeared as exc:
        return "CHECK", "Calendar changed", str(exc), ""
    except (BrowserError, RuntimeError) as exc:
        # A calendar tooltip can abbreviate a lab's instructor list. Show the
        # available evidence without claiming it proves a match or a difference.
        names = list(dict.fromkeys(e["InstructorName"] for e in matches if e.get("InstructorName")))
        rooms = list(dict.fromkeys(e["Room"] for e in matches if e.get("Room")))
        summary = _selection_text(names or ["Instructor not shown"], rooms or ["Room not shown"],
                                  matches[0].get("isOnline"))
        reason = str(exc) if isinstance(exc, ScheduleError) else friendly_error(exc)
        return "EXISTS", f"Calendar only: {summary}", f"Details not verified. {reason}", session_id
    return (*_compare_session(row, details), session_id)


def verify(page, rows, should_stop=None):
    """Identify sessions in the calendar, then compare their saved form selections."""
    sessions = track_sessions(page, rows)
    out = []
    for r in rows:
        if should_stop and should_stop():
            break  # Return completed comparisons before the runner handles the stop.
        log(f"Verifying row {r['line']}: {r['course']} ({r['type']})…")
        ensure_schedule_type(page, r["type"])
        result, actual, differences, session_id = _verify_row(page, r, sessions)
        if session_id:
            presence = "In ITI" if r.get("saved_id") else "Already in ITI"
        else:
            presence = "Not in ITI" if result == "MISSING" else "Check calendar"
        expected = _selection_text(r["instructors"], [r["room"] or "Any room"], r["online"])
        out.append([r["line"], result, r["date"], SLOT_TEXT[r["slot"]], r["course"],
                    actual, differences, expected, r["type"].title(), presence, session_id])
        log(f"   {result}" + (f": {differences}" if differences else ""))
    return out


def ask_missing(where, args):
    """File values win; command-line values fill gaps; open_track asks for anything still empty."""
    keys = ("program", "intake", "branch", "track")
    return argparse.Namespace(**{**vars(args), **{k: (w or getattr(args, k)) for k, w in zip(keys, where)}})


def plan_track(page, rows):
    """Decide what to do for each row of one track. Nothing is written here."""
    sessions = track_sessions(page, rows)
    used = set()
    lists = {}
    for typ in ("lecture", "lab"):
        todo = [r for r in rows if r["type"] == typ]
        if not todo:
            continue
        set_type(page, typ)
        lists[typ] = courses = course_list(page)
        for r in todo:
            c = find_course(courses, r["course"])
            r["course_id"], r["course_name"] = c if c else (None, r["course"])
            r["fill_id"], r["move_from"], r["skip"] = None, None, ""
            mine = [e for e in sessions if same_course(e, r)]
            existing = [e for e in mine if matches_slot(e, r)]
            r["existing"] = None
            empty = [e for e in mine if not e.get("timeID") and e["id"] not in used]
            empty_today = [e for e in empty if same_day(e, r["date"])]
            if existing:
                r["skip"] = "SKIP (exists)"
                if len(existing) == 1 and existing[0].get("id"):
                    r["existing"] = existing[0]
                else:
                    log(f"Row {r['line']}: no unique ITI session ID. Keeping existing sessions.")
            elif empty_today:
                empty_today.sort(key=lambda e: (0 if norm(e.get("TypeName")) == typ else 1,
                                                e.get("SessionNo") or 0))
                r["fill_id"] = empty_today[0]["id"]
            elif empty:  # an unassigned session sits on another day -> move it here
                empty.sort(key=lambda e: (0 if norm(e.get("TypeName")) == typ else 1,
                                          e.get("SessionNo") or 0))
                r["fill_id"] = empty[0]["id"]
                r["move_from"] = str(empty[0].get("SessionDate", ""))[:10]
            elif not c:
                r["skip"] = "NOT IN LIST"
            if r["fill_id"]:
                used.add(r["fill_id"])
            r["type_id"] = 1 if typ == "lecture" else 2
    return lists


def select_work(rows, chosen, limit, existing_fn, should_stop):
    """Resolve ITI conflicts before confirmation; kept sessions don't consume the limit."""
    work = []
    for row in rows:
        _check_stop(should_stop)
        if limit is not None and len(work) >= limit:
            break
        existing = row.get("existing")
        if existing and existing_fn:
            replace = existing_fn(chosen, row, existing)
            if replace is None:
                raise Cancelled("Duplicate review cancelled.")
            if replace:
                row["skip"] = ""
                row["fill_id"] = existing["id"]
        if not row["skip"]:
            work.append(row)
    return work


def action(r):
    if r["skip"]:
        return r["skip"]
    if r.get("existing"):
        return "REPLACE"
    if r["move_from"]:
        return f"MOVE {r['move_from']}+FILL"
    return "FILL EMPTY" if r["fill_id"] else "ADD"


def close_dialog(page):
    if page.is_visible("#divSession"):
        page.click("#ContentPlaceHolder1_close")
        page.wait_for_timeout(800)


def dump(page, r, tag="failed"):
    try:
        page.screenshot(path=str(OUT / f"{tag}_line{r['line']}.png"))
        html = page.eval_on_selector("#divSession", "e => e.outerHTML") if page.query_selector("#divSession") else page.content()
        (OUT / f"{tag}_line{r['line']}.html").write_text(html, encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def wrong_session_form(error):
    return isinstance(error, ScheduleError) and "session form instead of" in str(error)


def create_session(page, r):
    """Drop the course on the target day and return the new empty session ID."""
    latest = assert_slot_free(page, r)
    ensure_schedule_type(page, r["type"])
    before = {e["id"] for e in latest}
    res = drop_course(page, r["course_id"], r["date"])
    if res in ("0", "2"):
        raise RuntimeError({"0": "maximum sessions reached for this course",
                            "2": "schedule is closed for this date"}[res])
    after = [e for e in feed(page, r["date"]) if e["id"] not in before
             and same_day(e, r["date"]) and str(e.get("TrackManualID")) == str(r["course_id"])]
    if not after:
        raise RuntimeError("the new session did not appear on the calendar")
    sid = after[0]["id"]
    r["fill_id"] = sid          # if anything fails now, the empty session stays for the next run
    r["move_from"] = None
    return sid


def prepare_session(page, sid, r):
    ensure_schedule_type(page, r["type"])
    open_session(page, sid, r["date"])
    ensure_session_form(page, sid, r)


def fill_prepared_session(page, sid, r, dialog_conflicts=()):
    try:
        return fill_and_save(page, r, dialog_conflicts)
    except BrowserTimeout:
        log("    note: ITI timed out while filling the session; reopening it once")
        close_dialog(page)
        prepare_session(page, sid, r)
        return fill_and_save(page, r, dialog_conflicts)


def enter_row(page, r, args, chosen, interactive=True):
    moved = False
    dialog_conflicts = getattr(args, "dialog_conflicts", ())
    replacing = bool(r.get("existing"))
    latest = feed(page, r["date"]) if replacing else assert_slot_free(page, r, r.get("fill_id"))
    try:
        current = sessions_in_slot(latest, r)
        if current and not replacing:
            raise ScheduleError("A matching ITI session appeared after planning. Verify again.")
        if r["fill_id"]:
            sid = r["fill_id"]
            if replacing:
                fields = ("id", "TrackManualID", "title", "InstructorName", "Room", "isOnline")
                if len(current) != 1 or any(current[0].get(k) != r["existing"].get(k) for k in fields):
                    raise ScheduleError("The ITI session changed during review. Verify it again before replacing.")
            if r["move_from"]:
                latest = assert_slot_free(page, r, sid)
                ensure_schedule_type(page, r["type"])
                move_session(page, sid, r["type_id"], r["date"])
                moved = True
        else:
            sid = create_session(page, r)
        try:
            prepare_session(page, sid, r)
            msg = fill_prepared_session(page, sid, r, dialog_conflicts)
        except ScheduleError as form_error:
            if replacing or not r.get("course_id") or not wrong_session_form(form_error):
                raise
            log(f"    note: session {sid} opened the wrong form; creating a new {r['type']} session")
            close_dialog(page)
            if moved:
                move_session(page, sid, r["type_id"], dt.date.fromisoformat(r["move_from"]))
                log(f"   (moved the unused session back to {r['move_from']})")
                moved = False
            sid = create_session(page, r)
            prepare_session(page, sid, r)
            msg = fill_prepared_session(page, sid, r, dialog_conflicts)
        except MissingOption as e:
            missing = [m for m in e.missing if m in r["instructors"] and e.field in ("option", "instructor")]
            if not missing or not args.add_instructors:
                raise
            check_instructor_messages(page, r["instructors"], dialog_conflicts)
            dump(page, r, "before_assign")
            close_dialog(page)
            try:
                for name in missing:
                    log(f"    Checking the course link for {name} in Setup > Instructors List...")
                    log("       " + assign_instructor(page, name, r["course_name"], chosen["program"]))
            except MissingOption as lookup:
                if lookup.field != "instructor":
                    raise
                # The directory covers all instructors. Report every typo in this lab in one review.
                directory = {norm(option) for option in lookup.options}
                unknown = [name for name in missing if norm(name) not in directory]
                raise MissingOption(unknown, lookup.options, "instructor") from lookup
            open_track(page, argparse.Namespace(**{**vars(args), **chosen}), interactive=interactive)
            ensure_schedule_type(page, r["type"])
            open_session(page, sid, r["date"])
            ensure_session_form(page, sid, r)
            try:
                msg = fill_and_save(page, r, dialog_conflicts)
            except MissingOption as retry:
                unavailable = [name for name in retry.missing if name in missing]
                if not unavailable:
                    raise
                raise InstructorConflict(
                    f"Linked to the course but still unavailable for this session: {', '.join(unavailable)}."
                ) from retry
        # The receipt confirms submission, not which instructors ITI persisted.
        return msg, sid
    except Cancelled:
        raise
    except Exception:
        dump(page, r)
        if moved:
            try:
                close_dialog(page)
                move_session(page, r["fill_id"], r["type_id"], dt.date.fromisoformat(r["move_from"]))
                log(f"   (moved the session back to {r['move_from']})")
            except Exception as e2:  # noqa: BLE001
                log(f"   WARNING: could not move it back to {r['move_from']}: {e2}")
        raise


class Cancelled(RuntimeError):
    """The user asked to stop the run."""


def default_schedule_file():
    f = Path(SCHEDULE_FILE)
    return f if f.is_absolute() else app_dir() / f


def preview_rows(rows):
    """Flat dicts for a GUI table."""
    out = []
    for r in rows:
        out.append({
            "line": r["line"],
            "program": r["where"][0],
            "intake": r["where"][1],
            "branch": r["where"][2],
            "track": r["where"][3],
            "date": r["date"].isoformat(),
            "time": SLOT_TEXT[r["slot"]],
            "course": r["course"],
            "type": r["type"].title(),
            "instructors": "; ".join(r["instructors"]),
            "mode": "Online" if r["online"] else "Offline",
            "room": r["room"],
        })
    return out


def _check_stop(should_stop):
    if should_stop and should_stop():
        raise Cancelled("Stopped by user.")


def _open_chosen(page, args, chosen, interactive):
    open_track(page, argparse.Namespace(**{**vars(args), **chosen}), interactive=interactive)


def interactive_setup(args):
    """Fully automatic: settings come from the SETTINGS block at the top of this file."""
    if not args.file:
        f = default_schedule_file()
        if not f.exists():
            raise ScheduleError(
                f"Schedule file not found: {f}\nPut your file there or change SCHEDULE_FILE at the top of the script."
            )
        args.file = str(f)
    if not args.verify_only and not CHECK_ONLY_FIRST:
        args.yes = args.yes or not ASK_BEFORE_WRITING
    args.verify_only = args.verify_only or CHECK_ONLY_FIRST
    if args.add_instructors is None:
        args.add_instructors = ADD_MISSING_INSTRUCTORS


def run_schedule(
    file,
    username,
    password,
    *,
    limit=None,
    verify_only=False,
    add_instructors=True,
    ask_before_write=False,
    program=None,
    intake=None,
    branch=None,
    track=None,
    log_fn=None,
    confirm_fn=None,
    plan_fn=None,
    prepared_rows=None,
    existing_fn=None,
    busy_fn=None,
    should_stop=None,
    interactive=False,
    headless=False,
):
    """Enter (or verify) schedule rows. Safe to call from a GUI thread worker.

    confirm_fn(message) -> bool is used when ask_before_write is True.
    plan_fn(track_name, plan_rows) receives the planned actions for each track.
    prepared_rows is the validated, duplicate-reviewed snapshot from the GUI.
    existing_fn(track, row, session) returns True to update, False to keep, None to stop.
    busy_fn(track, row, reason) returns True to skip this row and continue, otherwise stop.
    should_stop() -> bool is checked between rows.
    """
    set_logger(log_fn)
    path = Path(file)
    if not path.is_absolute():
        path = app_dir() / path
    if not path.exists():
        raise ScheduleError(f"Schedule file not found: {path}")

    if prepared_rows is None:
        rows, errors = read_rows(path)
        if errors:
            raise ScheduleError("Fix these rows in the file first:\n" + "\n".join("  " + e for e in errors))
        if not rows:
            raise ScheduleError("No sessions found in the selected schedule.")
    else:
        # Planning mutates the dictionaries; never change the GUI's copy or reread discarded rows.
        rows = [dict(r) for r in prepared_rows]
    groups = {}
    for r in rows:
        groups.setdefault(r["where"], []).append(r)
    log(f"{len(rows)} rows read from {path}, {len(groups)} track(s)")

    args = argparse.Namespace(
        file=str(path),
        program=program,
        intake=intake,
        branch=branch,
        track=track,
        username=username,
        limit=limit,
        yes=not ask_before_write,
        add_instructors=add_instructors,
        verify_only=verify_only,
        dialog_conflicts=[],
    )

    OUT.mkdir(exist_ok=True)
    entry_log, report, plans, name_issues = [], [], [], []
    left = limit
    cancelled = False

    def confirm(message):
        if confirm_fn:
            return bool(confirm_fn(message))
        if interactive:
            return input(message).strip().lower() == "yes"
        return True

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless, slow_mo=80)
        page = browser.new_context(viewport={"width": 1500, "height": 900}).new_page()

        active_instructors = ()
        verifying = False

        def verify_track(track, track_rows, pending):
            nonlocal verifying
            verifying = True
            try:
                results = verify(page, track_rows, should_stop)
                for item in results:
                    report.append([track, *item])
                    entry = pending.get(item[0])
                    if entry:
                        if item[1] == "MATCH":
                            entry[0], entry[3] = "OK", "Saved and verified."
                        else:
                            entry[3] = f"Submitted, but not verified. {item[6]}"
                _check_stop(should_stop)
            finally:
                verifying = False

        def on_dialog(d):
            log(f"    page message: {d.message}")
            # Never accept a browser prompt that could override a scheduling conflict.
            if verifying or verify_only:
                d.dismiss()
            elif instructor_conflict(d.message, active_instructors):
                args.dialog_conflicts.append(d.message)
                d.dismiss()
            elif "delete" in d.message.lower():
                d.dismiss()
            else:
                d.accept()
        page.on("dialog", on_dialog)
        try:
            _check_stop(should_stop)
            login(page, username, password)
            for where, grows in groups.items():
                _check_stop(should_stop)
                targs = ask_missing(where, args)
                chosen = open_track(page, targs, interactive=interactive)
                log("\n=== Track: " + " / ".join(chosen.values()))
                lists = plan_track(page, grows)
                if verify_only:
                    verify_track(chosen["track"], grows, {})
                    plans.append({"track": chosen["track"], "rows": [
                        {"action": "VERIFY", "date": str(r["date"]), "time": SLOT_TEXT[r["slot"]],
                         "type": r["type"], "mode": "online" if r["online"] else "offline",
                         "course": r.get("course_name") or r["course"],
                         "instructors": ", ".join(r["instructors"]), "line": r["line"]}
                        for r in grows
                    ]})
                    if plan_fn:
                        plan_fn(chosen["track"], plans[-1]["rows"])
                    continue
                grows.sort(key=lambda r: (r["date"], r["slot"]))
                work = select_work(grows, chosen, left, existing_fn, should_stop)
                _check_stop(should_stop)

                plan_rows = []
                log("Plan:")
                for r in grows:
                    tag = action(r) if (r["skip"] or r in work) else "later"
                    plan_rows.append({
                        "action": tag, "date": str(r["date"]), "time": SLOT_TEXT[r["slot"]],
                        "type": r["type"], "mode": "online" if r["online"] else "offline",
                        "course": r["course_name"], "instructors": ", ".join(r["instructors"]),
                        "line": r["line"],
                    })
                    log(f"  {tag:22} {r['date']} {SLOT_TEXT[r['slot']]:10} {r['type']:7} "
                        f"{'online ' if r['online'] else 'offline'} {r['course_name']} | {', '.join(r['instructors'])}")
                plans.append({"track": chosen["track"], "rows": plan_rows})
                if plan_fn:
                    plan_fn(chosen["track"], plan_rows)
                missing = [r for r in grows if r["skip"] == "NOT IN LIST"]
                if missing:
                    log("NOT IN LIST: the course has no free session of that type and no empty one to move.")
                    for typ in {r["type"] for r in missing}:
                        log(f"  {typ} list now: " + "; ".join(x[1] for x in lists.get(typ, [])))
                if not work:
                    log("No writes for this track. Checking the preview against ITI.")
                elif ask_before_write and not confirm(f"Do these {len(work)} session(s) now?"):
                    log("Skipped this track, nothing written.")
                    work = []

                pending = {}
                for r in work:
                    _check_stop(should_stop)
                    label = f"{chosen['track']} | {r['date']} {SLOT_TEXT[r['slot']]} {r['course_name']} ({r['type']})"
                    act = action(r)
                    log(f"\n-> {act}: {label}")
                    active_instructors = r["instructors"]
                    args.dialog_conflicts.clear()
                    try:
                        _, sid = enter_row(page, r, args, chosen, interactive=interactive)
                        if args.dialog_conflicts:
                            raise InstructorConflict(args.dialog_conflicts[-1])
                        log(f"   Submitted row {r['line']}. Waiting for verification.")
                        r["saved_id"] = sid
                        entry = ["CHECK", act, label, "Submitted. Verification pending.", sid]
                        pending[r["line"]] = entry
                        entry_log.append(entry)
                    except Cancelled:
                        raise
                    except Exception as e:  # noqa: BLE001
                        reason = args.dialog_conflicts[-1] if args.dialog_conflicts else str(e)
                        busy = (isinstance(e, InstructorConflict) or bool(args.dialog_conflicts)
                                or (not isinstance(e, MissingOption) and instructor_conflict(reason, active_instructors)))
                        if not busy:
                            reason = session_error(e, r, name_issues)
                        status = "BUSY" if busy else "FAILED"
                        log(f"   {status}: {reason}")
                        entry_log.append([status, act, label, reason, r.get("fill_id") or ""])
                        if busy:
                            _check_stop(should_stop)
                            if busy_fn:
                                proceed = busy_fn(chosen, r, reason)
                            else:
                                proceed = interactive and input("Skip this session and continue? Type yes: ").strip().lower() == "yes"
                            if not proceed:
                                raise Cancelled("Instructor conflict.") from e
                            log("   Skipped the conflicting session.")
                        _open_chosen(page, args, chosen, interactive)
                    finally:
                        active_instructors = ()
                if left is not None:
                    left -= len(work)
                verify_track(chosen["track"], grows, pending)
        except Cancelled:
            cancelled = True
            log("Stopped.")
        finally:
            if report:
                with open(OUT / "verify_report.csv", "w", newline="", encoding="utf-8-sig") as f:
                    csv.writer(f).writerows([["track", "row", "result", "date", "time", "course", "actual (ITI)",
                                              "differences", "expected (file)", "type", "session status",
                                              "session_id"], *report])
                counts = {}
                for x in report:
                    counts[x[2]] = counts.get(x[2], 0) + 1
                log(f"\nVerification: {counts}  -> {OUT/'verify_report.csv'}")
            if entry_log:
                with open(OUT / "entry_log.csv", "w", newline="", encoding="utf-8-sig") as f:
                    csv.writer(f).writerows([["status", "action", "session", "message", "session_id"], *entry_log])
                log(f"\nLog saved to {OUT/'entry_log.csv'}")
            browser.close()
            set_logger(None)

    return {
        "file": str(path),
        "rows": len(rows),
        "tracks": len(groups),
        "log": entry_log,
        "report": report,
        "plans": plans,
        "name_issues": name_issues,
        "cancelled": cancelled,
        "verify_only": verify_only,
        "output": str(OUT),
    }


def main():
    ap = argparse.ArgumentParser(description="Enter ITI schedule sessions from a file.")
    ap.add_argument("file", nargs="?")
    ap.add_argument("--program"), ap.add_argument("--intake"), ap.add_argument("--branch"), ap.add_argument("--track")
    ap.add_argument("--username")
    ap.add_argument("--limit", type=int, help="enter only the first N rows that need work")
    ap.add_argument("--yes", action="store_true", help="do not ask before writing")
    ap.add_argument("--no-add-instructors", dest="add_instructors", action="store_false", default=None,
                    help="do not link missing instructors to courses")
    ap.add_argument("--verify-only", action="store_true", help="only compare the file with the system; write nothing")
    args = ap.parse_args()
    try:
        interactive_setup(args)
        username = args.username or input("ITI username: ").strip()
        password = getpass.getpass("ITI password (hidden): ")
        run_schedule(
            args.file,
            username,
            password,
            limit=args.limit,
            verify_only=args.verify_only,
            add_instructors=args.add_instructors,
            ask_before_write=not args.yes,
            program=args.program,
            intake=args.intake,
            branch=args.branch,
            track=args.track,
            confirm_fn=lambda msg: input(f"\n{msg} Type yes: ").strip().lower() == "yes",
            interactive=True,
        )
    except (ScheduleError, LoginError, TrackError, ValueError) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
