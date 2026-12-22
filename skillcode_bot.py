# -*- coding: utf-8 -*-
"""Skill Code feedback helper (local browser automation; no private API).

Modes:
1: collect names & student IDs from the class page into roster.csv
2: fill one student without submitting (safe preview)
3: submit feedback for all pending rows in roster.csv after confirmation
4: submit feedback for one selected row after confirmation
5: manually reconcile an UNCERTAIN result after inspecting website

Site-specific DOM assumptions are based on instructor-provided screenshots.
"""
from __future__ import annotations

import csv
import json
import hashlib
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus, urlparse

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("Missing Playwright. Run INSTALL.bat first / شغّل INSTALL.bat أولًا")
    input("Enter...")
    raise

BASE = "https://system.skill-code.com"
HERE = Path(__file__).resolve().parent
CLASS_FILE = HERE / "classes.csv"
ROSTER_FILE = HERE / "roster.csv"
PROGRESS_FILE = HERE / "progress.csv"
PROFILE_DIR = HERE / "browser_profile_DO_NOT_SHARE"
SCREENSHOT_DIR = HERE / "preview_images"
DEBUG_LOG = HERE / "submission_diagnostics.txt"

CLASS_FIELDS = ["class_name", "sample_feedback_url"]
ROSTER_FIELDS = ["class_name", "student_name", "level", "feedback_url", "notes", "ratings"]
PROGRESS_FIELDS = ["feedback_url", "student_name", "status", "timestamp", "details"]

# 1=Poor, 2=Fair, 3=Good, 4=Very Good, 5=Excellent
LEVEL_TO_RATING = {"excellent": 5, "normal": 4, "needs_improvement": 3}

# Gentle, behavior-focused notes. Different students get a stable variation
# of the correct level's template, to avoid identical comments for everyone.
LEVEL_TO_NOTES = {
    "excellent": [
        "The student is performing very well in programming and shows strong engagement with the learning activities. Keep up the excellent work, active participation, and thoughtful problem-solving!",
        "The student is making excellent progress and demonstrates a strong understanding of the concepts covered. Continuing to ask questions, explore new ideas, and support classmates will help build on this great performance.",
        "Excellent progress in programming! The student engages positively with the activities and shows confidence when applying new concepts. I encourage continued curiosity, creativity, and consistent effort.",
        "The student is doing a great job and is progressing confidently through the programming objectives. Staying curious, participating actively, and challenging themselves with new tasks will help them grow even further.",
    ],
    "normal": [
        "The student is making good progress in programming. With a little more focus during explanations, closer attention to the session rules, and active participation, they can achieve even stronger results. Keep up the good effort!",
        "Good progress so far! I encourage the student to pay closer attention while concepts are being explained, follow the session guidelines consistently, and take part in discussions and activities to get the most out of each session.",
        "The student is developing their programming skills well. Staying more focused during the explanation, respecting the session rules, and asking questions when needed will help improve understanding and confidence even further.",
        "The student is doing well and has great potential to progress further. A little extra concentration during teaching time, consistent adherence to session expectations, and more involvement in activities would make a positive difference.",
    ],
    "needs_improvement": [
        "The student has the potential to make steady progress with a few helpful learning habits. Staying seated during explanations, listening carefully, limiting side conversations with friends, and joining in more often will help them benefit fully from each session. I look forward to seeing their progress!",
        "I encourage the student to give the explanation their full attention, remain in their seat when expected, and save conversations with friends for break time. Participating in questions and activities will help them build confidence and make positive progress.",
        "The student can make good improvements by focusing more closely on the teacher's explanation and following the session routines. Staying seated, reducing distractions and side conversations, and taking part in activities will help them learn more effectively. Every small step counts!",
        "There is plenty of room for positive growth. I would love to see the student listen attentively, stay in their seat during learning time, avoid chatting while the lesson is being explained, and participate more actively. These habits will support better understanding and progress.",
    ],
}
LEVEL_ALIASES = {
    "excellent": "excellent", "high": "excellent", "shater": "excellent", "شاطر": "excellent", "ممتاز": "excellent", "5": "excellent",
    "normal": "normal", "noraml": "normal", "average": "normal", "good": "normal", "عادي": "normal", "متوسط": "normal", "4": "normal",
    "needs_improvement": "needs_improvement", "needsimprovement": "needs_improvement", "needs improvement": "needs_improvement", "needs-improvement": "needs_improvement", "weak": "needs_improvement", "low": "needs_improvement", "محتاج تحسين": "needs_improvement", "ضعيف": "needs_improvement", "3": "needs_improvement",
}


def choose_note(level: str, class_name: str, student_name: str) -> str:
    """Deterministic note choice: same student + class -> same text every time."""
    templates = LEVEL_TO_NOTES[level]
    seed = f"{class_name.strip().casefold()}|{student_name.strip().casefold()}".encode("utf-8")
    index = int.from_bytes(hashlib.sha256(seed).digest()[:4], "big") % len(templates)
    return templates[index]



def console_print(*args):
    print(*args, flush=True)


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        raise RuntimeError(f"File not found: {path.name}")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    # UTF-8 BOM makes Arabic names and notes display correctly in Excel.
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def require_skillcode_url(url: str) -> str:
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc.lower() != "system.skill-code.com":
        raise ValueError(f"Only https://system.skill-code.com URLs are allowed: {url}")
    return url


def parse_sample(url: str) -> tuple[str, str, str]:
    url = require_skillcode_url(url)
    match = re.search(r"/classes/(\d+)/reports/(\d+)(?:/|$)", urlparse(url).path)
    if not match:
        raise ValueError("Paste the URL from a student's feedback page (.../classes/ID/reports/ID/student/ID/add).")
    class_id, report_id = match.groups()
    return class_id, report_id, f"{BASE}/classes/{class_id}"


def extract_student_id(url: str) -> str | None:
    match = re.search(r"/students?/(\d+)(?:/|$)", urlparse(url).path, re.I)
    return match.group(1) if match else None


def add_form_url(class_id: str, report_id: str, student_id: str) -> str:
    return f"{BASE}/classes/{class_id}/reports/{report_id}/student/{student_id}/add"


class AutomationCancelled(Exception):
    """A safe, cooperative stop request before a submission."""

def collect_class_students(page, class_name: str, sample_url: str, on_student=None, on_status=None, checkpoint=None) -> list[dict]:
    check = checkpoint or (lambda: None)
    check()
    class_id, report_id, class_url = parse_sample(sample_url)
    console_print(f"\n[DISCOVER] {class_name}: {class_url}")
    page.goto(class_url, wait_until="commit", timeout=30000)
    check()
    view = page.get_by_text("View Student", exact=True)
    try:
        view.first.wait_for(timeout=20000)
    except Exception as exc:
        raise RuntimeError(
            f"Could not find the 'View Student' buttons for {class_name}. "
            "Open the class detail page and confirm the students are visible."
        ) from exc

    # Try scrolling the inner main panel; keep all cards mounted whenever possible.
    previous = 0
    for _ in range(12):
        check()
        count = view.count()
        if count == previous and count > 0:
            break
        previous = count
        page.evaluate("""() => {
            const p = document.querySelector('div.main');
            if (p) p.scrollTop = p.scrollHeight;
            window.scrollTo(0, document.body.scrollHeight);
        }""")
        page.wait_for_timeout(350)
    count = view.count()
    console_print(f"  Found {count} visible student buttons")
    if count == 0:
        raise RuntimeError("No students found on class page.")
    # Check the displayed enrolled-student total, when provided by the dashboard.
    body_text = page.locator("body").inner_text(timeout=10000)
    match_total = re.search(r"\bStudents\s*(\d+)\b", body_text, re.I)
    if match_total and int(match_total.group(1)) != count:
        raise RuntimeError(
            f"Dashboard says {match_total.group(1)} students, but only {count} cards were discovered. "
            "Stopping rather than exporting an incomplete roster."
        )

    if on_status: on_status(f"{class_name}: {count} student cards found")
    # Gather names first, because navigating changes the DOM.
    name_script = """el => {
            let parent = el.parentElement;
            for (let i = 0; i < 8 && parent; i++, parent = parent.parentElement) {
                const txt = (parent.innerText || '').trim();
                const name = txt.replace(/View Student/gi, '').trim();
                if (name && name.length < 125 && !/View Student/i.test(name)) return name;
            }
            return '';
        }"""
    names = []
    for index in range(count):
        check()
        btn = view.nth(index)
        name = btn.evaluate(name_script)
        name = " ".join((name or "").split())
        names.append(name)

    result = []
    failures = []
    for index, name in enumerate(names):
        check()
        if on_status: on_status(f"{class_name}: checking student {index+1}/{count}")
        # Re-open class each time so the DOM and the student button still match.
        page.goto(class_url, wait_until="commit", timeout=30000)
        try:
            check()
            view = page.get_by_text("View Student", exact=True)
            view.nth(count - 1).wait_for(state="visible", timeout=20000)
            if view.count() != count:
                raise RuntimeError(
                    f"Student button count changed from {count} to {view.count()}; "
                    "stopping to prevent a wrong-student mapping."
                )
            target = view.nth(index)
            current_name = " ".join((target.evaluate(name_script) or "").split())
            if current_name != name:
                raise RuntimeError(
                    f"Student ordering changed! Expected '{name}', but saw '{current_name}'. "
                    "Stopping to prevent student mismatches."
                )
            if not name:
                raise RuntimeError(f"Could not read student name for position #{index+1}")

            old_pages = set(page.context.pages)
            old_url = page.url
            # Use the native DOM click. Playwright's standard click can repeatedly
            # time out if cards are moving/animating, even when the button exists.
            # We only click after confirming the target name matches the original card.
            target.evaluate("(button) => button.click()")

            # React router transitions (or popups) can be asynchronous.
            student_page = None
            student_id = None
            end_at = time.monotonic() + 15
            while time.monotonic() < end_at:
                before=time.monotonic();check();end_at+=time.monotonic()-before
                new_pages = [p for p in page.context.pages if p not in old_pages]
                for candidate in [*reversed(new_pages), page]:
                    maybe_id = extract_student_id(candidate.url)
                    if maybe_id and candidate.url != old_url:
                        student_page = candidate
                        student_id = maybe_id
                        break
                if student_id:
                    break
                page.wait_for_timeout(200)
            if not student_id or student_page is None:
                visible_urls = [p.url for p in page.context.pages]
                raise RuntimeError(
                    "Student button was clicked, but no student URL appeared. "
                    f"Current browser URLs: {visible_urls}. "
                    "The website may use a different profile route; send this message for adjustment."
                )

            # Verify destination really shows this name before linking IDs.
            expected = re.sub(r"[^\w]+", "", name.casefold())
            verified = False
            verify_until = time.monotonic() + 8
            while time.monotonic() < verify_until:
                before=time.monotonic();check();verify_until+=time.monotonic()-before
                body = student_page.locator("body").inner_text(timeout=4000)
                displayed = re.sub(r"[^\w]+", "", body.casefold())
                if expected in displayed:
                    verified = True
                    break
                student_page.wait_for_timeout(250)
            if not verified:
                raise RuntimeError(
                    f"Destination name could not be verified for '{name}' "
                    f"at {student_page.url}. No roster entry created."
                )

            check()
            result.append({
                "class_name": class_name, "student_name": name,
                "level": "", "feedback_url": add_form_url(class_id, report_id, student_id),
                "notes": "", "ratings": "",
            })
            if on_student: on_student(result[-1])
            if student_page is not page:
                student_page.close()
            console_print(f"  {index + 1}/{count} - {name} (student ID: {student_id})")
        except AutomationCancelled:
            raise
        except Exception as exc:
            failures.append(f"#{index+1} {name or '[unknown]'}: {exc}")
            console_print(f"  [ERROR] #{index+1}: {exc}")
            # Stop on the first error instead of waiting for 24 more timeouts.
            raise RuntimeError(
                "Could not safely identify this student's ID. "
                "No roster file was written. "
                f"Details: {failures[-1]}"
            ) from exc

    ids = [extract_student_id(r["feedback_url"]) for r in result]
    if len(ids) != len(set(ids)):
        raise RuntimeError(f"Duplicate student IDs in {class_name}! Stopping to avoid wrong evaluations.")
    if failures:
        raise RuntimeError(
            f"Found {len(result)}/{count} student URLs in {class_name}; roster not updated.\n"
            + "\n".join(failures[:8])
        )
    return result


def collect_roster(page):
    classes = read_csv(CLASS_FILE)
    if not classes:
        raise RuntimeError("classes.csv has no classes.")
    all_students = []
    seen_classes = set()
    for entry in classes:
        cls = (entry.get("class_name") or "").strip()
        sample = (entry.get("sample_feedback_url") or "").strip()
        if not cls or not sample:
            raise RuntimeError("Each classes.csv row needs class_name and sample_feedback_url.")
        if cls.casefold() in seen_classes:
            raise RuntimeError(f"Duplicate class_name: {cls}")
        seen_classes.add(cls.casefold())
        all_students.extend(collect_class_students(page, cls, sample))
    if not all_students:
        raise RuntimeError("No students discovered.")
    if ROSTER_FILE.exists():
        backup = HERE / f"roster_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        ROSTER_FILE.replace(backup)
        console_print(f"Old roster backed up: {backup.name}")
    write_csv(ROSTER_FILE, ROSTER_FIELDS, all_students)
    console_print(f"\nSUCCESS: roster.csv created with {len(all_students)} students.")
    console_print("Open roster.csv in Excel. Set EACH student level to excellent / normal / needs_improvement after review.")
    console_print("Save as CSV UTF-8, close Excel, then choose test mode.")


def parse_ratings(raw: str, n: int, default_rating: int) -> list[int]:
    raw = raw.strip()
    if not raw:
        return [default_rating] * n
    vals = raw.split("|")
    if len(vals) != n:
        raise ValueError(f"ratings needs exactly {n} numbers separated with | (got {len(vals)}).")
    try:
        scores = [int(x.strip()) for x in vals]
    except ValueError as exc:
        raise ValueError("ratings must contain integers only (1 through 5).") from exc
    if any(s < 1 or s > 5 for s in scores):
        raise ValueError("ratings must be between 1 and 5.")
    return scores


def load_roster() -> list[dict]:
    rows = read_csv(ROSTER_FILE)
    if not rows:
        raise RuntimeError("roster.csv is empty. Run collection first.")
    urls = set()
    for row in rows:
        name = (row.get("student_name") or "").strip()
        cls = (row.get("class_name") or "").strip()
        link = require_skillcode_url((row.get("feedback_url") or "").strip())
        if not re.search(r"/classes/\d+/reports/\d+/student/\d+/add/?$", urlparse(link).path):
            raise ValueError(f"Invalid feedback_url for {name}: {link}")
        if not name or not cls:
            raise ValueError("student_name and class_name cannot be blank.")
        if link in urls:
            raise ValueError(f"Duplicate feedback URL found for {name}. Stop to check roster.")
        urls.add(link)
        level_text = (row.get("level") or "").strip().casefold()
        if level_text not in LEVEL_ALIASES:
            raise ValueError(f"Unknown level for {name}: {level_text}.")
        row["_level"] = LEVEL_ALIASES[level_text]
        row["_note"] = (row.get("notes") or "").strip() or choose_note(row["_level"], cls, name)
    return rows


def select_rating(card, score: int):
    """Click the real linked MUI <label> so React receives label+radio events.

    DOM `.checked` alone is NOT proof React's onChange handler ran. We use the
    label (as a human would), then check the radio and the visible selection.
    """
    if score not in (1, 2, 3, 4, 5):
        raise ValueError(f"Invalid score {score}")
    root = card.locator('.MuiRating-root').first
    root.wait_for(state='attached', timeout=15000)
    radio = root.locator(f'input[type="radio"][value="{score}"]').first
    if radio.count() != 1:
        raise RuntimeError(f'Cannot find the {score}/5 radio inside the question')
    # React/MUI listens to the real click/change, not an assignment of checked.
    radio.evaluate("""input => {
        if (input.disabled) throw new Error('Rating is disabled');
        const label = input.labels && input.labels[0];
        if (!label) throw new Error('Cannot find rating label');
        label.click();
    }""")
    for _ in range(35):
        if radio.is_checked():
            return
        time.sleep(.1)
    raise RuntimeError(f'Radio score {score}/5 did not remain selected; not saving.')


def compact_name(value: str) -> str:
    """Tolerate differences in case/spacing while comparing an exact full name."""
    return re.sub(r"[^\w]+", "", (value or "").casefold(), flags=re.UNICODE)


def student_card_name(button) -> str:
    # Same card-name strategy as the one that successfully created roster.csv.
    return " ".join((button.evaluate("""el => {
        let parent = el.parentElement;
        for (let i = 0; i < 8 && parent; i++, parent = parent.parentElement) {
            const txt = (parent.innerText || '').trim();
            const name = txt.replace(/View Student/gi, '').trim();
            if (name && name.length < 125 && !/View Student/i.test(name)) return name;
        }
        return '';
    }""") or "").split())


class ClassPageUnavailable(RuntimeError):
    """Temporary missing class/student UI; safe to retry because nothing was submitted."""


def wait_for_class_students(page, class_url: str, student_name: str, attempts: int = 4):
    """Reload an intermittently empty SPA class page, with a bounded backoff.

    Never substitute a different student or infer identity from roster order.
    Return only when View Student buttons AND this exact student's card exist.
    No write occurs in this helper.
    """
    last_error = "Class page had no student cards"
    for attempt in range(1, attempts + 1):
        try:
            page.goto(class_url, wait_until="commit", timeout=30000)
            path = urlparse(page.url).path.lower()
            if any(x in path for x in ("/login", "/signin", "/sign-in", "/auth/login")):
                raise RuntimeError("LOGIN_REQUIRED: the Skill Code session expired. Sign in and rerun the batch.")

            buttons = page.get_by_text("View Student", exact=True)
            buttons.first.wait_for(state="visible", timeout=12000 + attempt * 3500)
            # Wait briefly for the asynchronously hydrated card names.
            for _ in range(12):
                try:
                    matching = [i for i in range(buttons.count())
                                if compact_name(student_card_name(buttons.nth(i))) == compact_name(student_name)]
                except Exception:
                    matching = []
                if len(matching) == 1:
                    return buttons, matching[0]
                if len(matching) > 1:
                    raise RuntimeError("DUPLICATE_STUDENT: multiple cards have this student's full name")
                page.wait_for_timeout(250)
            last_error = f"No matching student card for {student_name} (buttons: {buttons.count()})"
        except Exception as exc:
            if "LOGIN_REQUIRED" in str(exc) or "DUPLICATE_STUDENT" in str(exc):
                raise
            last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
        if attempt < attempts:
            console_print(f"  Class roster temporarily unavailable ({attempt}/{attempts}); reloading safely...")
            page.wait_for_timeout(750 + 500 * attempt)
    raise ClassPageUnavailable(
        f"Could not verify '{student_name}' on the class page after {attempts} loads: {last_error}. "
        "No feedback was submitted for this student."
    )


def verify_identity_from_class(page, row: dict) -> None:
    """Independently recheck name and ID via the same profile link as roster discovery.

    If the feedback page exposes only the generic heading 'Report', this prevents
    silently trusting a name-blind form or disabling the student identity check.
    """
    link = require_skillcode_url(row["feedback_url"])
    m = re.fullmatch(r"/classes/(\d+)/reports/(\d+)/student/(\d+)/add/?", urlparse(link).path)
    if not m:
        raise RuntimeError("Cannot safely identify this feedback URL.")
    class_id, _report_id, expected_id = m.groups()
    name = row["student_name"].strip()
    if not name:
        raise RuntimeError("Student name is blank in roster.csv.")

    class_url = f"{BASE}/classes/{class_id}"
    buttons, matched_index = wait_for_class_students(page, class_url, name)

    before_pages = set(page.context.pages)
    starting_url = page.url
    # Recheck the card immediately before clicking; never trust a stale index.
    if compact_name(student_card_name(buttons.nth(matched_index))) != compact_name(name):
        raise RuntimeError("Student cards reordered; stopped before editing")
    buttons.nth(matched_index).evaluate("button => button.click()")
    candidate_page = None
    found_id = None
    end_at = time.monotonic() + 15
    while time.monotonic() < end_at:
        new_pages = [p for p in page.context.pages if p not in before_pages]
        for possible_page in [*reversed(new_pages), page]:
            current_id = extract_student_id(possible_page.url)
            if current_id and possible_page.url != starting_url:
                candidate_page, found_id = possible_page, current_id
                break
        if found_id:
            break
        page.wait_for_timeout(200)
    if found_id != expected_id or candidate_page is None:
        raise RuntimeError(
            f"Student ID mismatch for '{name}': roster expects {expected_id}, "
            f"but the student's profile opened ID {found_id or '[none]'}. "
            "Stopped without editing or saving."
        )

    verified = False
    limit = time.monotonic() + 8
    while time.monotonic() < limit:
        profile_text = candidate_page.locator("body").inner_text(timeout=4000)
        if compact_name(name) in compact_name(profile_text):
            verified = True
            break
        candidate_page.wait_for_timeout(250)
    if candidate_page is not page:
        candidate_page.close()
    if not verified:
        raise RuntimeError(
            f"Student ID matched, but the profile did not display '{name}'. "
            "Stopped without editing or saving."
        )
    console_print(f"  Verified identity via class card and student profile: {name} (ID {expected_id})")


def fill_feedback(page, row: dict) -> int:
    link = row["feedback_url"].strip()
    name = row["student_name"]
    page.goto(link, wait_until="commit", timeout=30000)
    if page.url.rstrip("/") != link.rstrip("/"):
        raise RuntimeError(
            f"The feedback URL redirected to {page.url}. Stopped before editing or saving."
        )
    cards = page.locator(".attributeCardFeedback")
    try:
        cards.first.wait_for(timeout=20000)
    except Exception as exc:
        raise RuntimeError(f"No rating form for {name} at {link} (already submitted, access issue, or page changed).") from exc
    # On this site's current React UI, .courseHeader may return only 'Report'.
    # Look for the exact student name within the form's header area FIRST. Do
    # not read the global body/nav because it could contain unrelated names.
    if not compact_name(name):
        raise RuntimeError("Student name is blank in roster.csv.")
    wrapper = page.locator(".contentSection.modernFormWrapper").first
    try:
        wrapper.wait_for(state="visible", timeout=10000)
        form_text = wrapper.inner_text(timeout=8000)
    except Exception as exc:
        raise RuntimeError("The student feedback form container is missing.") from exc
    # Isolate text preceding the criteria: names mentioned in the Notes or
    # question labels must never be treated as identity verification.
    header_text = re.split(r"Performance\s+Attributes", form_text, maxsplit=1, flags=re.I)[0][:500]
    if compact_name(name) in compact_name(header_text):
        console_print(f"  Verified name in form header: {name}")
    else:
        console_print("  Form title does not expose the full student name (e.g. 'Report').")
        console_print("  Cross-checking this student's card, profile name and ID before editing...")
        verify_identity_from_class(page, row)
        # The class-page check navigated away from the form; reopen it now.
        page.goto(link, wait_until="commit", timeout=30000)
        cards.first.wait_for(state="visible", timeout=20000)
        # Keep this origin/ID check even if the form uses a generic title.
        if page.url.rstrip("/") != link.rstrip("/"):
            raise RuntimeError(
                f"Feedback page redirected to {page.url}. Stopped without editing."
            )
    n = cards.count()
    if n not in (8, 16, 20):
        raise RuntimeError(f"Unexpected question count ({n}) for {name}. Expected 8, 16 or 20. Review layout before proceeding.")
    default_rating = LEVEL_TO_RATING[row["_level"]]
    scores = parse_ratings(row.get("ratings") or "", n, default_rating)
    for i, score in enumerate(scores):
        select_rating(cards.nth(i), score)
    textarea = page.locator(".notesSection textarea").first
    if textarea.count() != 1:
        raise RuntimeError("Cannot locate required Notes textarea.")
    textarea.fill(row["_note"])
    if textarea.input_value().strip() != row["_note"]:
        raise RuntimeError("Notes weren't written correctly.")
    if page.locator('.attributeCardFeedback input[type="radio"]:checked').count() != n:
        raise RuntimeError("Not all questions have selected ratings.")
    # Verify the exact per-question scores, not only the number of selected inputs.
    for i, score in enumerate(scores):
        selected = cards.nth(i).locator('.MuiRating-root input[type="radio"]:checked')
        if selected.count() != 1 or selected.first.get_attribute("value") != str(score):
            raise RuntimeError(
                f"Question {i + 1}: expected {score}/5 but form contains a different value. "
                "Stopped before submission."
            )
    button = page.locator('.submitContainer button[type="submit"]').first
    if button.count() != 1 or not button.is_enabled():
        raise RuntimeError("Save button not found or disabled.")
    console_print(f"  Filled {name}: {n} questions, score={default_rating}, notes=OK")
    return n


def make_screenshot(page, name: str):
    SCREENSHOT_DIR.mkdir(exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", name)[:50] or "student"
    path = SCREENSHOT_DIR / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{slug}.png"
    page.screenshot(path=str(path), full_page=True, timeout=8000)
    console_print(f"Preview saved locally: {path.name}")


def read_progress() -> dict[str, dict]:
    if not PROGRESS_FILE.exists():
        return {}
    return {row["feedback_url"]: row for row in read_csv(PROGRESS_FILE)}


def append_progress(row: dict, status: str, details: str):
    new = not PROGRESS_FILE.exists()
    with PROGRESS_FILE.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=PROGRESS_FIELDS)
        if new:
            writer.writeheader()
        writer.writerow({
            "feedback_url": row["feedback_url"], "student_name": row["student_name"],
            "status": status, "timestamp": datetime.now().isoformat(timespec="seconds"),
            "details": details,
        })


def _response_info(response):
    """Describe an actual submit-time mutation without exposing user data."""
    try:
        request = response.request
        verb = request.method.upper()
        if verb not in ('POST', 'PUT', 'PATCH'):
            return None
        parsed = urlparse(response.url)
        host = (parsed.hostname or '').lower()
        related = (host == 'system.skill-code.com' or host.endswith('.skill-code.com')
                   or re.search(r'feedback|report|rating|assessment|evaluation', parsed.path, re.I))
        if not related or any(s in host for s in ('cloudflareinsights','google-analytics','sentry.io')):
            return None
        code = response.status
        info = {'method':verb, 'path':parsed.path[:160], 'status':code,
                'confirmed':False, 'rejected':False, 'reason':'No explicit success proof'}
        if not 200 <= code < 300:
            info['rejected']=True
            try:
                obj=response.json()
                if isinstance(obj,dict):
                    reason=obj.get('message') or obj.get('error') or obj.get('detail')
                    if reason is not None:
                        info['reason']=str(reason)[:140]
                else:
                    info['reason']=f'HTTP {code}'
            except Exception:
                info['reason']=f'HTTP {code}'
            return info
        if code in (201,204):
            info['confirmed']=True
            info['reason']=f'HTTP {code} write acknowledged'
            return info
        try:
            obj=response.json()
        except Exception:
            return info
        if isinstance(obj,dict):
            result=obj.get('data')
            if obj.get('success') is False or obj.get('ok') is False or obj.get('status') is False or obj.get('errors') or obj.get('error'):
                info['rejected']=True
                info['reason']=str(obj.get('message') or obj.get('error') or 'Server reported failure')[:140]
                return info
            if (obj.get('success') is True or obj.get('ok') is True or
                str(obj.get('status','')).lower() in ('success','ok','created','saved') or
                (isinstance(result,dict) and any(k in result for k in ('id','feedback_id','report_id','created_at','createdAt'))) or
                (isinstance(obj.get('message'),str) and re.search(r'created|saved|success|تم الحفظ|نجاح',obj['message'],re.I))):
                info['confirmed']=True
                info['reason']='API explicitly acknowledged success'
                return info
        return info
    except Exception:
        return None


def _form_messages(page):
    try:
        return page.evaluate("""() => {
            const selectors = [
                '.notesSection .error', '.MuiFormHelperText-root',
                '.Toastify__toast--error', '[role="alert"]',
                '.errorMessage', '.validation-error'
            ];
            const found=[];
            for(const selector of selectors){
                for(const el of document.querySelectorAll(selector)){
                    const v=(el.innerText||'').trim();
                    if(v && !found.includes(v)) found.push(v.slice(0,180));
                }
            }
            return found.slice(0,8);
        }""")
    except Exception:
        return []


def _diagnostic_line(text):
    DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
    with DEBUG_LOG.open('a',encoding='utf-8') as f:
        f.write(datetime.now().isoformat(timespec='seconds') + ' ' + text + '\n')


def submit_and_verify(page, row: dict) -> tuple[str, str]:
    """Submit once and observe ONLY the matching feedback API mutation.

    BrowserContext-level listeners survive navigations and capture responses
    missed by Page-level listeners. A timed-out request is UNCERTAIN, not failed.
    NEVER submit twice if a relevant write has been observed.
    """
    match = re.fullmatch(
        r"/classes/(\d+)/reports/(\d+)/student/(\d+)/add/?",
        urlparse(row["feedback_url"]).path,
    )
    if not match:
        raise RuntimeError("Cannot identify this student's report API path.")
    class_id, report_id, _student_id = match.groups()
    target_path = f"/dashboard/classes/{class_id}/class-feedbacks/{report_id}/feedbacks"

    matching_requests = set()
    received = []
    failures = []
    finished = set()
    old_url = page.url
    context = page.context

    def is_target(req):
        try:
            return (req.method.upper() in ("POST", "PUT", "PATCH")
                    and urlparse(req.url).path.rstrip("/") == target_path)
        except Exception:
            return False

    def on_request(req):
        if is_target(req):
            matching_requests.add(req)

    def on_response(resp):
        try:
            if is_target(resp.request):
                matching_requests.add(resp.request)
                details = _response_info(resp)
                if details:
                    received.append(details)
        except Exception as exc:
            _diagnostic_line(f"RESPONSE CALLBACK: {type(exc).__name__}: {str(exc)[:120]}")

    def on_finished(req):
        if is_target(req):
            matching_requests.add(req)
            finished.add(req)
            # Recover a response which did not reach the response handler.
            if not any(x.get("path") == target_path for x in received):
                try:
                    response = req.response()
                    if response is not None:
                        details = _response_info(response)
                        if details:
                            received.append(details)
                except Exception:
                    pass

    def on_failed(req):
        if is_target(req):
            matching_requests.add(req)
            failures.append(target_path)

    def poll(seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if received or failures:
                return
            page.wait_for_timeout(250)

    for event, handler in (("request", on_request), ("response", on_response),
                           ("requestfinished", on_finished), ("requestfailed", on_failed)):
        context.on(event, handler)
    try:
        button = page.locator('.submitContainer button[type="submit"]').first
        if button.count() != 1 or not button.is_enabled():
            raise RuntimeError("Submit Report button missing or disabled")
        button.evaluate("b => b.click()")
        poll(7)

        # A valid API request may need time to finish. Never send another
        # write while it is still unconfirmed, even if the form looks blank.
        if matching_requests and not received and not failures:
            console_print("  Submission sent; waiting for the server response...")
            poll(45)

        for item in received:
            if item["rejected"]:
                detail = (f"Server rejected {item['method']} {item['path']} "
                          f"HTTP {item['status']}: {item['reason']}")
                _diagnostic_line(f"{row['student_name']} REJECTED {detail}")
                return "REJECTED", detail
        if failures:
            detail = ("The feedback request failed at network level. "
                      "The server may still have saved the report; verify in View All Feedbacks.")
            _diagnostic_line(f"{row['student_name']} UNCERTAIN {detail}")
            return "UNCERTAIN", detail
        for item in received:
            if item["confirmed"]:
                detail = (f"API acknowledged {item['method']} {item['path']} "
                          f"HTTP {item['status']}: {item['reason']}")
                _diagnostic_line(f"{row['student_name']} SUCCESS_API {detail}")
                return "SUCCESS", detail

        validation = _form_messages(page)
        if received:
            diagnosis = "API returned a response without clear save confirmation: " + ", ".join(
                f"{item['method']} {item['path']} HTTP {item['status']}" for item in received)
            status = "UNCERTAIN"
        elif matching_requests:
            diagnosis = "Write request sent but server response was not captured after waiting."
            status = "UNCERTAIN"
        else:
            diagnosis = "No matching feedback API mutation request was observed."
            status = "REJECTED"
        if validation:
            diagnosis += "; form messages: " + " | ".join(validation)
        if page.url != old_url:
            diagnosis += "; page navigated to " + urlparse(page.url).path
        _diagnostic_line(f"{row['student_name']} {status} {diagnosis}")
        return status, diagnosis
    finally:
        for event, handler in (("request", on_request), ("response", on_response),
                               ("requestfinished", on_finished), ("requestfailed", on_failed)):
            try:
                context.remove_listener(event, handler)
            except Exception:
                pass

def reconcile_uncertain(page):
    """Resolve an uncertain status ONLY after the instructor checks site."""
    rows = load_roster()
    latest = read_progress()
    uncertain = [r for r in rows if latest.get(r['feedback_url'], {}).get('status') == 'UNCERTAIN']
    if not uncertain:
        console_print('No UNCERTAIN reports in progress.csv.')
        return
    console_print('\nReports with a clicked Save but NO verified outcome:')
    for i, r in enumerate(uncertain, 1):
        console_print(f"  {i}. [{r['class_name']}] {r['student_name']}")
    raw = input('Choose number to check (Enter = cancel): ').strip()
    if not raw:
        return
    try:
        row = uncertain[int(raw) - 1]
    except (ValueError, IndexError):
        console_print('Invalid number; no progress changed.')
        return
    # Never open their /add page here, since that is not a reliable report list.
    class_id = re.search(r'/classes/(\d+)/', row['feedback_url']).group(1)
    page.goto(f'{BASE}/classes/{class_id}', wait_until='domcontentloaded', timeout=45000)
    console_print(f"\nCHECK THE SITE MANUALLY for {row['student_name']}")
    console_print('Use the browser to open the existing class report / feedback listing.')
    console_print('Verify the exact student, the expected report period, all applicable ratings (8, 16 or 20) and Notes.')
    console_print('Do NOT click Submit again. This option NEVER sends any feedback.')
    console_print('After checking:')
    console_print('  SAVED = The submitted report IS PRESENT and correct for this student')
    console_print('  NOT SAVED = The report IS DEFINITELY ABSENT (and you checked the right period)')
    console_print('  Anything else = leave UNCERTAIN; no change')
    answer = input('Type SAVED or NOT SAVED after visually checking the website: ').strip().upper()
    if answer == 'SAVED':
        if input('Confirm you saw this exact saved report: type CONFIRM SAVED: ').strip() != 'CONFIRM SAVED':
            console_print('Canceled. No change.')
            return
        append_progress(row, 'SUCCESS_MANUAL', 'Instructor verified saved report on website after previous UNCERTAIN')
        console_print('Recorded SUCCESS_MANUAL. Bulk mode will skip this student.')
    elif answer == 'NOT SAVED':
        if input('Confirm that NO saved report exists: type CONFIRM MISSING: ').strip() != 'CONFIRM MISSING':
            console_print('Canceled. No change.')
            return
        append_progress(row, 'VERIFIED_NOT_SAVED', 'Instructor verified report missing on website; can retry bulk save')
        console_print('Recorded VERIFIED_NOT_SAVED. Bulk mode can retry this student.')
    else:
        console_print('Kept UNCERTAIN. Bulk mode will block until it is reconciled.')

def test_one(page):
    rows = load_roster()
    console_print(f"\nThere are {len(rows)} students. Example students:")
    for i, row in enumerate(rows[:12], 1):
        console_print(f"  {i}. [{row['class_name']}] {row['student_name']} ({row['_level']})")
    choice = input("Student number to preview (Enter = 1): ").strip() or "1"
    i = int(choice) - 1
    if i < 0 or i >= len(rows):
        raise ValueError("Student number out of range.")
    fill_feedback(page, rows[i])
    make_screenshot(page, rows[i]["student_name"])
    console_print("\nPREVIEW ONLY. No Save click was performed. Review the page in the browser.")
    console_print("Please don't save the preview student manually if you intend to use bulk mode later.")
    input("Press Enter when finished checking the browser (it will close): ")


def export_needs_review(rows, progress):
    """Export unresolved reports without ever resubmitting them automatically."""
    latest = read_progress()
    review = []
    for row in rows:
        item = latest.get(row['feedback_url'], {})
        if item.get('status') in ('UNCERTAIN', 'IN_FLIGHT', 'REJECTED', 'FAILED_BEFORE_SUBMIT',
                                  'FAILED_BEFORE_VERIFIED_SAVE'):
            review.append({
                'class_name': row['class_name'],
                'student_name': row['student_name'],
                'status': item.get('status'),
                'details': item.get('details', '')
            })
    path = HERE / 'NEEDS_REVIEW.csv'
    write_csv(path, ['class_name', 'student_name', 'status', 'details'], review)
    return review


def run_all(page):
    """Process every safe-to-submit row in one batch, SKIP errors, never repeat unverified saves.

    Every student gets a fresh page, preventing a navigation timeout from
    corrupting the next student's state. The progress log persists each
    result immediately, even when a single student's operation fails.

    LIMIT: a browser crash, closed browser, machine shutdown or lost session
    cannot be fixed with a SKIP; all other per-student errors are isolated.
    """
    rows = load_roster()
    counts = Counter(r['_level'] for r in rows)
    progress = read_progress()

    protected = ('SUCCESS', 'SUCCESS_MANUAL', 'UNCERTAIN', 'IN_FLIGHT')
    completed_before = [r for r in rows if progress.get(r['feedback_url'], {}).get('status')
                        in ('SUCCESS', 'SUCCESS_MANUAL')]
    unverified_before = [r for r in rows if progress.get(r['feedback_url'], {}).get('status')
                         in ('UNCERTAIN', 'IN_FLIGHT')]
    pending = [r for r in rows if progress.get(r['feedback_url'], {}).get('status') not in protected]
    console_print('\nBATCH SUMMARY')
    console_print(f'Roster: {len(rows)} | previously saved: {len(completed_before)} '
                  f'| uncertain (do not resend): {len(unverified_before)} | pending: {len(pending)}')
    console_print(f"Excellent 5/5: {counts['excellent']}, Normal 4/5: {counts['normal']}, "
                  f"Needs Improvement 3/5: {counts['needs_improvement']}")
    by_class = Counter(r['class_name'] for r in pending)
    console_print('Pending classes: ' + ', '.join(f'{c}: {n}' for c, n in by_class.items()))
    if unverified_before:
        console_print(f'{len(unverified_before)} previous unverified submissions will be SKIPPED safely.')
    if not pending:
        review = export_needs_review(rows, progress)
        console_print(f'Nothing pending. Rows needing review: {len(review)}.')
        return
    console_print('Each student is processed separately. Errors are SKIPPED; the batch continues.')
    console_print('Old confirmed saves and uncertain/in-flight submissions are never resent.')
    if input('Type RUN to process all pending students: ').strip() != 'RUN':
        console_print('Canceled; nothing submitted.')
        return

    completed_now = 0
    uncertain_now = 0
    failed_before_submit = 0
    rejected_now = 0

    for i, row in enumerate(pending, 1):
        name = row['student_name']
        console_print(f"\n[{i}/{len(pending)}] [{row['class_name']}] {name} ({row['_level']})")
        child_page = None
        # False until the submit function has been entered. Once started,
        # unexpected errors are UNCERTAIN, never retried automatically.
        attempted_submit = False
        try:
            # Use a disposable browser tab per student. A stalled page.goto
            # should never leave the next student on the wrong DOM.
            context = page.context
            child_page = context.new_page()
            child_page.set_default_timeout(12000)
            fill_feedback(child_page, row)

            # Crash safety: an interrupted run must not automatically resubmit
            # a possibly committed report on the next run.
            append_progress(row, 'IN_FLIGHT', 'Ready for one-time submit; confirmation pending')
            attempted_submit = True
            status, details = submit_and_verify(child_page, row)
            append_progress(row, status, details)
            console_print(f'{status}: {details}')
            if status == 'SUCCESS':
                completed_now += 1
            elif status == 'UNCERTAIN':
                uncertain_now += 1
                console_print(f'  SKIP: Save outcome unknown for {name}; NEVER resubmit automatically.')
            else:
                rejected_now += 1
                console_print(f'  SKIP: Server rejected feedback for {name}. Continuing with next student.')
                try:
                    make_screenshot(child_page, name)
                except Exception:
                    pass
        except (Exception) as exc:
            # This row is isolated; no stop/return. The status distinguishes
            # safe pre-submit failures from a possible server-side save.
            status = 'UNCERTAIN' if attempted_submit else 'FAILED_BEFORE_SUBMIT'
            detail = f'{type(exc).__name__}: {str(exc)[:400]}'
            try:
                append_progress(row, status, detail)
            except Exception as logging_exc:
                # If the progress log is unwritable, continuing would risk
                # duplicate submissions on the next run. Fail closed.
                raise RuntimeError(f'Cannot safely record progress for {name}: {logging_exc}') from logging_exc
            if attempted_submit:
                uncertain_now += 1
                console_print(f'  SKIP UNCERTAIN [{name}]: {detail}')
                console_print('  Might be saved! Will NOT resubmit automatically.')
            else:
                failed_before_submit += 1
                console_print(f'  SKIP BEFORE SAVE [{name}]: {detail}')
                console_print('  This student may be retried in a future run.')
            try:
                if child_page is not None:
                    make_screenshot(child_page, name)
            except Exception:
                pass
        finally:
            if child_page is not None:
                try:
                    child_page.close(run_before_unload=False)
                except Exception:
                    pass
        # A short pause avoids unnecessarily hammering the server.
        time.sleep(0.35)

    review = export_needs_review(rows, read_progress())
    final_progress = read_progress()
    total_saved = sum(final_progress.get(r['feedback_url'], {}).get('status')
                      in ('SUCCESS', 'SUCCESS_MANUAL') for r in rows)
    console_print('\n' + '=' * 54)
    console_print(f'BATCH FINISHED: processed all {len(pending)} pending rows.')
    console_print(f'New confirmed saves: {completed_now}')
    console_print(f'Skipped before Save: {failed_before_submit}')
    console_print(f'Unknown save outcomes (protected against duplicates): {uncertain_now}')
    console_print(f'Server-rejected submissions: {rejected_now}')
    console_print(f'Total confirmed saves in this roster: {total_saved}/{len(rows)}')
    console_print(f'Needs review / retry: {len(review)}')
    console_print('Check NEEDS_REVIEW.csv for any remaining students.')
    if not review:
        console_print('No unresolved rows in the local progress log. Check website report counts.')
    console_print('=' * 54)

def submit_one(page):
    """Safely save a single explicitly selected student's feedback.

    Keeps roster.csv intact, and records the outcome in progress.csv so
    bulk mode won't try the same student's link again after a successful save.
    """
    rows = load_roster()
    progress = read_progress()
    console_print(f"\nONE-STUDENT SAVE MODE: {len(rows)} students in roster.csv")
    console_print("Pick the student whose actual performance you already reviewed.")
    for i, row in enumerate(rows, 1):
        prior = progress.get(row["feedback_url"], {}).get("status", "")
        suffix = f" [{prior}]" if prior else ""
        console_print(f"  {i}. [{row['class_name']}] {row['student_name']} ({row['_level']}){suffix}")
    raw = input("Student number to SAVE (blank = cancel): ").strip()
    if not raw:
        console_print("Canceled. Nothing saved.")
        return
    try:
        index = int(raw) - 1
    except ValueError as exc:
        raise ValueError("Student number must be an integer.") from exc
    if index < 0 or index >= len(rows):
        raise ValueError("Student number out of range. Nothing saved.")
    row = rows[index]
    prior_status = progress.get(row["feedback_url"], {}).get("status")
    if prior_status in ("SUCCESS", "SUCCESS_MANUAL", "UNCERTAIN"):
        console_print(f"STOP: {row['student_name']} already has a {prior_status} entry in progress.csv.")
        console_print("Check this student's feedback in the site before any retry.")
        return
    default_rating = LEVEL_TO_RATING[row["_level"]]
    console_print("\nREVIEW BEFORE SAVING")
    console_print(f"Student: {row['student_name']}")
    console_print(f"Class: {row['class_name']}")
    console_print(f"Level: {row['_level']} (default rating {default_rating}/5)")
    console_print(f"Feedback URL: {row['feedback_url']}")
    console_print(f"Custom ratings: {row.get('ratings', '').strip() or '(none; same level score for each question)'}")
    console_print(f"Notes: {row['_note']}")
    console_print("This will submit a REAL feedback report on the website for ONE student.")
    if input("To save this student's report, type exactly SAVE ONE: ").strip() != "SAVE ONE":
        console_print("Canceled. Nothing saved.")
        return
    try:
        n = fill_feedback(page, row)
        make_screenshot(page, row["student_name"])
        status, detail = submit_and_verify(page, row)
        append_progress(row, status, detail)
        console_print(f"\n{status}: {detail}")
        console_print(f"Processed: {row['student_name']}, {n} criteria. Check the site's report listing now.")
        if status != "SUCCESS":
            console_print("DO NOT retry yet: the server may already have saved the report.")
    except Exception as exc:
        append_progress(row, "FAILED_BEFORE_VERIFIED_SAVE", str(exc))
        console_print(f"STOPPED: {exc}")
        console_print("Check the site and progress.csv before retrying; save outcome not guaranteed.")


def main():
    console_print("\n=== SKILL CODE - Local Feedback Helper ===")
    console_print("1 - Collect student roster from classes.csv (no feedback saved)")
    console_print("2 - Fill ONE student's feedback for visual review (NO SAVE)")
    console_print("3 - RESUME saving pending students in roster.csv (skips prior successes and uncertain saves)")
    console_print("4 - Save feedback for ONE chosen student (confirmation required)")
    console_print("5 - Reconcile an UNCERTAIN save after checking the website (NO SUBMIT)")
    mode = input("Choose 1 / 2 / 3 / 4 / 5: ").strip()
    if mode not in ("1", "2", "3", "4", "5"):
        console_print("Invalid choice.")
        return
    with sync_playwright() as p:
        context = p.firefox.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR), headless=False,
            viewport={"width": 1440, "height": 900},
            accept_downloads=False,
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto(BASE, wait_until="domcontentloaded", timeout=45000)
            console_print("\nA separate Firefox window is open. Log in to Skill Code there if needed.")
            input("After logging in and seeing your dashboard, return here and press Enter: ")
            if mode == "1":
                collect_roster(page)
            elif mode == "2":
                test_one(page)
            elif mode == "3":
                run_all(page)
            elif mode == "4":
                submit_one(page)
            else:
                reconcile_uncertain(page)
        finally:
            context.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        console_print("\nCanceled by user.")
    except Exception as exc:
        console_print(f"\nERROR: {exc}")
    finally:
        input("\nPress Enter to exit... ")
