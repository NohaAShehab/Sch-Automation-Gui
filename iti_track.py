"""
ITI Management System - Part 1: log in and open a track's schedule.

What it does
  1. Asks for your ITI username and password (the password is not shown or saved).
  2. Opens a visible Chrome window and logs in.
  3. Opens Schedule and lets you pick Program -> Intake -> Branch -> Track.
     The track can be given by name (part of the name is enough).
  4. Prints the track's budget, its course list and the sessions already on
     the calendar, and saves a screenshot plus the page HTML in ./output/.

It only reads. It does not add, move or delete any session.

Setup (once):
    pip install playwright
    python -m playwright install chromium

Run:
    python iti_track.py
    python iti_track.py --program "Professional" --intake 47 --branch "Smart" --track "Open Source"
"""

import argparse
import getpass
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BASE = "https://apps.iti.gov.eg/ManagementSystem"
LOGIN_URL = f"{BASE}/intlogin.aspx"
SCHEDULE_URL = f"{BASE}/Schedule/Default.aspx?grouid=1"

SELECTS = {
    "program": "#ContentPlaceHolder1_ddlProgram",
    "intake": "#ContentPlaceHolder1_ddlIntake",
    "branch": "#ContentPlaceHolder1_ddlSearchBranch",
    "track": "#ContentPlaceHolder1_DDLTrack",
}


def app_dir():
    """Folder that holds the scripts, or the .exe when packaged with PyInstaller."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


OUT = app_dir() / "output"

_logger = print


class LoginError(RuntimeError):
    """Username or password was rejected."""


class TrackError(RuntimeError):
    """A Program / Intake / Branch / Track choice could not be made."""


def set_logger(fn=None):
    """Send progress messages to `fn(text)`. Pass None to restore print()."""
    global _logger
    _logger = fn or print


def log(msg=""):
    _logger(str(msg))


# ---------------------------------------------------------------- helpers
def settle(page, ms=1500):
    """Wait for postbacks / AJAX after a change."""
    try:
        page.wait_for_load_state("load", timeout=30000)
        page.wait_for_function(
            "() => !(window.Sys && Sys.WebForms && Sys.WebForms.PageRequestManager"
            " && Sys.WebForms.PageRequestManager.getInstance().get_isInAsyncPostBack())",
            timeout=30000,
        )
    except PWTimeout:
        pass
    page.wait_for_timeout(ms)


def options(page, key):
    """Return [(value, text)] of a dropdown, skipping the empty placeholder."""
    return page.eval_on_selector(
        SELECTS[key],
        "s => [...s.options].filter(o => o.value && o.value !== '0' && o.value !== '-1')"
        ".map(o => [o.value, o.text.trim()])",
    )


def wait_for_options(page, key, timeout_ms=15000):
    waited = 0
    while waited < timeout_ms:
        opts = options(page, key)
        if opts:
            return opts
        page.wait_for_timeout(500)
        waited += 500
    return []


def choose(page, key, value):
    """Set a (Chosen-styled) dropdown and fire its change handler, like a user would."""
    page.eval_on_selector(
        SELECTS[key],
        """(s, v) => {
            s.value = v;
            if (window.jQuery) {
                const $s = window.jQuery(s);
                $s.trigger('change');                 // also runs ASP.NET onchange / __doPostBack
                $s.trigger('chosen:updated').trigger('liszt:updated');
            } else {
                s.dispatchEvent(new Event('change', { bubbles: true }));
            }
        }""",
        value,
    )
    settle(page)


def pick(opts, label, wanted=None, interactive=True):
    """Pick an option by (partial) name, or ask the user with a numbered menu."""
    if not opts:
        raise TrackError(f"No {label} options were found. Check the choices above it.")
    if wanted:
        w = wanted.lower().strip()
        exact = [o for o in opts if o[1].lower() == w]
        part = [o for o in opts if w in o[1].lower()]
        hits = exact or part
        if len(hits) == 1:
            log(f"{label}: {hits[0][1]}")
            return hits[0]
        if len(hits) > 1:
            if not interactive:
                names = "; ".join(o[1] for o in hits)
                raise TrackError(f"More than one {label} matches '{wanted}': {names}")
            log(f"More than one {label} matches '{wanted}':")
            opts = hits
        else:
            if not interactive:
                names = "; ".join(o[1] for o in opts[:20])
                raise TrackError(f"No {label} matches '{wanted}'. Options: {names}")
            log(f"No {label} matches '{wanted}'. Choose from the list:")
    if len(opts) == 1:
        log(f"{label}: {opts[0][1]}")
        return opts[0]
    if not interactive:
        names = "; ".join(o[1] for o in opts[:20])
        raise TrackError(f"{label} is missing or not unique. Options: {names}")
    log(f"\n{label}:")
    for i, (_, text) in enumerate(opts, 1):
        log(f"  {i:>2}. {text}")
    while True:
        ans = input(f"Choose {label} (number or name): ").strip()
        if ans.isdigit() and 1 <= int(ans) <= len(opts):
            return opts[int(ans) - 1]
        hits = [o for o in opts if ans.lower() in o[1].lower()] if ans else []
        if len(hits) == 1:
            return hits[0]
        log("  Not clear, try again.")


# ---------------------------------------------------------------- steps
def login(page, username, password):
    page.goto(LOGIN_URL)
    page.get_by_placeholder("Your username").fill(username)
    page.get_by_placeholder("Password").fill(password)
    page.get_by_role("button", name="Login").click()
    settle(page)
    if "intlogin" in page.url.lower():
        raise LoginError("Login failed: still on the login page. Check the username and password.")
    log("Logged in.")


def open_track(page, args, interactive=True):
    page.goto(SCHEDULE_URL)
    settle(page)

    prog = pick(options(page, "program"), "Program", args.program, interactive=interactive)
    choose(page, "program", prog[0])

    intake = pick(wait_for_options(page, "intake"), "Intake", args.intake, interactive=interactive)
    choose(page, "intake", intake[0])

    branch = pick(wait_for_options(page, "branch"), "Branch", args.branch, interactive=interactive)
    choose(page, "branch", branch[0])

    track_name = args.track
    if not track_name and interactive:
        track_name = input("\nTrack name (or part of it, Enter for list): ").strip()
    track = pick(wait_for_options(page, "track"), "Track", track_name or None, interactive=interactive)
    choose(page, "track", track[0])
    settle(page, 2500)
    return {"program": prog[1], "intake": intake[1], "branch": branch[1], "track": track[1]}


def read_track(page):
    """Collect budget numbers, course list and the calendar's sessions."""
    return page.evaluate(
        r"""() => {
        const txt = e => (e ? e.innerText.replace(/\s+/g, ' ').trim() : '');
        // Budget lines in the Course panel
        const budget = {};
        document.querySelectorAll('body *').forEach(e => {
            if (e.children.length) return;
            const m = txt(e).match(/^(Total|Current|Remaining) Track Budget\s*:?\s*$/i);
            if (m && e.nextElementSibling) budget[m[1]] = txt(e.nextElementSibling);
        });
        // Course list: draggable items in the left panel
        const courses = [...document.querySelectorAll(
            '.external-event, .fc-event-draggable, [class*="drag"], .ui-draggable')]
            .filter(e => !e.closest('.fc'))
            .map(e => ({ text: txt(e), cls: e.className, data: { ...e.dataset } }));
        // Sessions on the FullCalendar
        let events = [];
        const cal = document.querySelector('.fc');
        if (cal && window.jQuery) {
            try {
                events = window.jQuery(cal).fullCalendar('clientEvents').map(ev => ({
                    title: ev.title,
                    start: ev.start ? new Date(ev.start).toString() : null,
                    end: ev.end ? new Date(ev.end).toString() : null,
                    className: [].concat(ev.className || []).join(' '),
                    id: ev.id,
                }));
            } catch (e) { events = [{ error: String(e) }]; }
        }
        return { budget, courses, events };
    }"""
    )


def main():
    ap = argparse.ArgumentParser(description="Log in to ITI Management System and open a track schedule.")
    ap.add_argument("--program")
    ap.add_argument("--intake")
    ap.add_argument("--branch")
    ap.add_argument("--track")
    ap.add_argument("--username")
    ap.add_argument("--keep-open", action="store_true", help="leave the browser open at the end")
    args = ap.parse_args()

    username = args.username or input("ITI username: ").strip()
    password = getpass.getpass("ITI password (hidden): ")

    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=100)
        page = browser.new_context(viewport={"width": 1500, "height": 900}).new_page()
        try:
            login(page, username, password)
            chosen = open_track(page, args)
            info = read_track(page)
            info["selection"] = chosen

            log("\n=== Track ===")
            for k, v in chosen.items():
                log(f"  {k:8}: {v}")
            if info["budget"]:
                log("  budget  : " + ", ".join(f"{k} {v}" for k, v in info["budget"].items()))
            log(f"\nCourses found: {len(info['courses'])}")
            for c in info["courses"]:
                log("  - " + c["text"])
            log(f"\nSessions on calendar: {len(info['events'])}")
            for e in info["events"][:50]:
                log(f"  - {e.get('start')} | {e.get('title')} | {e.get('className')}")

            (OUT / "track_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
            page.screenshot(path=str(OUT / "track_page.png"), full_page=True)
            (OUT / "track_page.html").write_text(page.content(), encoding="utf-8")
            log(f"\nSaved {OUT/'track_info.json'}, {OUT/'track_page.png'} and {OUT/'track_page.html'}")

            if args.keep_open:
                input("\nBrowser left open. Press Enter to close it...")
        except (LoginError, TrackError) as e:
            sys.exit(str(e))
        finally:
            browser.close()


if __name__ == "__main__":
    main()
