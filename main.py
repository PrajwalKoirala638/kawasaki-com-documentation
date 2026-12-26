#!/usr/bin/env python3
# The docstring below describes how to install and run the script.
"""Kawasaki.com documentation scraper.

    python3 main.py            # manuals and parts, vehicle by vehicle
    python3 main.py manuals
    python3 main.py parts

Files go to PDFs/<category>/<year>/<vehicle>/, progress to kawasaki.db.
Each run continues where the last one stopped; every category and year is listed again on each run,
so new models are found. Vehicles already finished are not opened again.
Page addresses are upgraded to https. Everything is logged to the console only.
A valid PDF is never overwritten; a corrupt one is renamed to *.pdf.bad and fetched again.
"""

from __future__ import annotations  # postpone evaluation of type hints

import asyncio  # run the asynchronous browser code
import base64  # decode files read inside the browser
import errno  # named OS error codes, such as "disk full"
import hashlib  # short fingerprints of web addresses
import io  # treat bytes as a file
import json  # quote strings safely for CSS selectors
import logging  # console logging
import os  # low-level file operations and environment variables
import re  # regular expressions
import shutil  # free disk space check and program lookup
import signal  # clean shutdown when the server stops the script
import socket  # process lock
import sqlite3  # progress database
import subprocess  # start the virtual display
import sys  # command line arguments, stdout and exit codes
import tempfile  # temporary files for atomic writes
import time  # elapsed time and deadlines
from collections import Counter  # tally manual results
from pathlib import Path  # file system paths
from urllib.parse import parse_qs, unquote, urljoin, urlparse  # URL handling

from invisible_playwright._pw.async_api import (
    expect,
)  # assertions for the Firefox driver
from invisible_playwright.async_api import Error as PlaywrightError  # browser error
from invisible_playwright.async_api import InvisiblePlaywright  # anti-detect Firefox
from invisible_playwright.async_api import (
    TimeoutError as PlaywrightTimeout,
)  # browser timeout error
from pypdf import PdfReader, PdfWriter  # count and crop PDF pages
from pypdf.generic import RectangleObject  # PDF page boxes

BASE_DIR = Path(__file__).resolve().parent  # folder containing this script
DATABASE_PATH = BASE_DIR / "kawasaki.db"  # database file
PDF_ROOT = BASE_DIR / "PDFs"  # root folder for downloads
PRINT_FILE = BASE_DIR / ".kawasaki_print.pdf"  # Firefox prints eBooks to this file
_PRINTER = "print.printer_Mozilla_Save_to_PDF."  # preference prefix of the PDF printer
PRINT_PREFS = {  # print without any dialog, and keep everything in tabs of one window
    "pdfjs.disabled": True,  # a direct PDF is downloaded, not opened in the built-in viewer
    "browser.link.open_newwindow": 3,
    "browser.link.open_newwindow.restriction": 0,
    "dom.disable_open_during_load": False,
    "print.always_print_silent": True,
    "print_printer": "Mozilla Save to PDF",
    "print.show_print_progress": False,
    _PRINTER + "print_to_file": True,
    _PRINTER + "print_to_filename": str(PRINT_FILE),
    _PRINTER + "print_bgcolor": True,
    _PRINTER + "print_bgimages": True,
    _PRINTER + "print_shrink_to_fit": True,
    **{
        _PRINTER + f"print_margin_{side}": "0"
        for side in ("top", "bottom", "left", "right")
    },
    **{
        _PRINTER + f"print_{edge}{place}": ""
        for edge in ("header", "footer")
        for place in ("left", "center", "right")
    },
}  # end of print preferences

OWNER_CENTER_URL = "https://www.kawasaki.com/en-us/owner-center"  # starting page
ORIGIN = "https://www.kawasaki.com"  # site origin
MANUALS_TILE = "OWNER'S & SERVICE MANUALS"  # heading of the manuals tile
PARTS_TILE = "PARTS"  # heading of the parts tile

CATEGORY, YEAR, PRODUCT = (
    "#productCategory",
    "#modelYear",
    "#product",
)  # dropdown selectors
PARTS_BUTTONS = (  # candidate SELECT buttons, in order of preference
    "#selectProduct",  # button by id
    "form:has(#product) button[type='submit']",  # submit button in the vehicle form
    "form:has(#product) input[type='submit']",  # submit input in the vehicle form
    "button:has-text('SELECT')",  # any button labelled SELECT
)  # end of parts buttons
MANUAL_BUTTONS = ("#urlLink", *PARTS_BUTTONS)  # manuals try one extra button first
LOAD_MORE = ", ".join(
    f"{tag}:has-text('{text}')"
    for tag in ("button", "a")
    for text in ("Load More", "Show More")
)  # "more" controls

EBOOK_LAST, EBOOK_PAGE, EBOOK_PRINT = (
    "#fliprmax-btn",
    "#flippage-word",
    "#print-btn",
)  # eBook controls
EBOOK_PRINT_MARKER = "html5print.html"  # identifies the eBook print page

NAVIGATION_TIMEOUT = 60_000  # page navigation limit in ms
ACTION_TIMEOUT = 30_000  # element action limit in ms
WAIT_SECONDS = 60  # general wait limit
RENDER_SECONDS = 15 * 60  # an eBook may stall this long before the browser is restarted
VIEWER_SECONDS = 15 * 60  # a flipbook gets this long to show its controls
REFRESH_SECONDS = 60  # reload a flipbook whose toolbar has not shown after this long
ATTEMPTS = 3  # tries per retried operation
TAB_SECONDS = 15  # a healthy tab answers or closes within this time
STEP_SECONDS = 5 * 60  # hard limit for one attempt, so nothing can hang forever
MANUAL_SECONDS = 60 * 60  # hard limit for one manual, which may be a large eBook
MINIMUM_FREE_BYTES = 100 * 1024 * 1024  # required free disk space (100 MiB)

log = logging.getLogger("kawasaki")  # logger for this script


class ScrapeError(RuntimeError):  # general scraping failure
    """Expected page structure or content was not found."""


class StuckError(ScrapeError):  # waiting did not help, but a fresh browser might
    """A viewer or page stopped responding; the retry starts a new browser first."""


class DiskFullError(BaseException):  # not an Exception, so no handler swallows it
    """No space left, so every further download would fail."""


class NoPdfError(ScrapeError):  # failure that is not retried
    """The viewer exposes no PDF, so retrying is pointless."""


# --------------------------------------------------------------------------- #
# Names, URLs and PDF files
# --------------------------------------------------------------------------- #


def make_safe_name(value: str) -> str:  # turn text into a safe file name
    return (
        re.sub(r"[^a-z0-9]+", "_", (value or "").lower()).strip("_") or "unnamed"
    )  # letters and digits


def make_https_url(url: str, base: str = "") -> str:  # make a link absolute and secure
    """Resolve a link, upgrade http to https and refuse every other scheme."""
    url = re.sub(
        r"^http://", "https://", urljoin(base, url), flags=re.IGNORECASE
    )  # resolve and upgrade
    if urlparse(url).scheme != "https":  # any other scheme is unsafe
        raise ScrapeError(f"refusing non-https URL: {url[:100]}")  # stop here
    return url  # safe URL


def relative_database_path(path: Path) -> str:  # path as stored in the database
    return path.relative_to(
        BASE_DIR
    ).as_posix()  # relative, so the data folder can be moved


def vehicle_directory(vehicle) -> Path:  # download folder for one vehicle
    return (
        PDF_ROOT
        / make_safe_name(vehicle["category"])
        / make_safe_name(vehicle["year"])
        / make_safe_name(vehicle["folder"])
    )  # folders


def url_file_name(url: str) -> str:  # file name in an address, if it is a PDF
    name = Path(unquote(urlparse(url).path)).name
    return name if name.lower().endswith(".pdf") else ""


def diagram_filename(
    url: str, fallback: str, suggested: str = ""
) -> str:  # choose a diagram file name
    """The server's name, else the URL's, else the title; a bare number is not a name."""
    for candidate in (suggested, Path(unquote(urlparse(url).path)).name):
        stem = make_safe_name(re.sub(r"\.pdf$", "", candidate, flags=re.IGNORECASE))
        if stem != "unnamed" and not stem.isdigit():
            return f"{stem}.pdf"
    return f"{make_safe_name(fallback)}.pdf"


def is_valid_pdf(path: Path) -> bool:  # quick integrity check
    """PDF signature at the start and end-of-file marker at the end."""
    if not path.is_file() or path.stat().st_size == 0:  # missing or empty
        return False  # not usable
    with path.open("rb") as handle:  # read as binary
        head = handle.read(5)  # signature bytes
        handle.seek(max(0, path.stat().st_size - 2048))  # jump near the end
        return head == b"%PDF-" and b"%%EOF" in handle.read()  # both markers present


def set_aside(path: Path) -> None:  # move a damaged file out of the way
    log.warning(
        "%s is damaged; renaming it to *.bad so it can be downloaded again",
        relative_database_path(path),
    )  # warn
    path.replace(path.with_name(path.name + ".bad"))  # rename to *.bad


def has_usable_pdf(path: Path) -> bool:  # is a usable copy already here
    """True for a usable file. A damaged one is moved aside so it can be downloaded again."""
    if is_valid_pdf(path):  # file is fine
        log.info(
            "Already on disk, so nothing is requested: %s (%s)",
            relative_database_path(path),
            format_file_size(path.stat().st_size),
        )  # explain
        return True  # no download needed
    if path.is_file():  # file exists but is bad
        set_aside(path)  # rename it
    return False  # download needed


def page_count(source) -> int:  # number of pages, 0 if unreadable
    try:  # parsing may fail
        return len(PdfReader(source).pages)  # count pages
    except Exception:  # pypdf raises many types for damaged files
        log.debug("Could not count PDF pages", exc_info=True)  # show why
        return 0  # treat as unreadable


def validate_pdf(
    data: bytes, expected_pages: int = 1
) -> None:  # validate downloaded bytes
    if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:  # markers missing
        raise ScrapeError(f"not a complete PDF ({len(data)} bytes)")  # reject
    pages = page_count(io.BytesIO(data))  # count pages in memory
    if pages < expected_pages:  # too short
        raise ScrapeError(
            f"PDF has {pages} page(s), expected at least {expected_pages}"
        )  # reject


# --------------------------------------------------------------------------- #
# Writing PDF files
# --------------------------------------------------------------------------- #


def write_pdf_file(data: bytes, destination: Path) -> bool:  # write a file safely
    """Atomically create destination; False if it already exists."""
    log.info(
        "Saving a %s file to %s",
        format_file_size(len(data)),
        relative_database_path(destination),
    )  # explain
    destination.parent.mkdir(parents=True, exist_ok=True)  # make folders
    if (
        shutil.disk_usage(destination.parent).free < MINIMUM_FREE_BYTES
    ):  # low disk space
        raise DiskFullError("disk is nearly full")  # stop the run before writing
    descriptor, name = tempfile.mkstemp(
        dir=destination.parent, prefix=".kawasaki_", suffix=".part"
    )  # temporary file
    temporary = Path(name)  # as a Path
    try:  # always clean up
        with os.fdopen(descriptor, "wb") as handle:  # open the temporary file
            handle.write(data)  # write the bytes
            handle.flush()  # flush Python buffers
            os.fsync(handle.fileno())  # force to disk
        temporary.chmod(0o644)  # normal read permissions
        try:  # hard link never overwrites
            os.link(temporary, destination)  # publish under the final name
        except FileExistsError:  # someone got there first
            return False  # nothing written
        except OSError:  # filesystem without hard links
            if destination.exists():  # still do not overwrite
                return False  # nothing written
            temporary.replace(destination)  # rename into place
        return True  # file created
    except OSError as exception:
        if exception.errno == errno.ENOSPC:  # filled up while writing
            raise DiskFullError("disk is full") from exception
        raise
    finally:  # runs on every exit
        temporary.unlink(missing_ok=True)  # remove the temporary name


# --------------------------------------------------------------------------- #
# Database: only what is needed to continue where the last run stopped.
# --------------------------------------------------------------------------- #

MANUAL, DIAGRAM = 1, 2  # kind of file

SCHEMA = (  # tables, created only if missing
    "CREATE TABLE IF NOT EXISTS vehicles (id INTEGER PRIMARY KEY, category TEXT, year TEXT, "
    "folder TEXT, parts_done INTEGER, manual_done INTEGER)",
    "CREATE TABLE IF NOT EXISTS files (vehicle_id INTEGER, kind INTEGER, item TEXT, file TEXT, "
    "PRIMARY KEY (vehicle_id, kind, item)) WITHOUT ROWID",
)


def run_query(database, statement_text: str, *parameters) -> list:  # run SQL
    return database.execute(statement_text, parameters).fetchall()


def is_reusable_url(url: str) -> bool:  # does this address always mean the same file
    lowered = url.lower()
    return "downloaddiagrampdf" not in lowered or bool(
        re.search(r"downloaddiagrampdf/[^/?#]+", lowered)
    )


def vehicle_id_for(database, category: str, year: str, folder: str) -> int:
    rows = run_query(
        database,
        "SELECT id FROM vehicles WHERE category = ? AND year = ? AND folder = ?",
        category,
        year,
        folder,
    )
    if rows:
        return rows[0]["id"]
    return database.execute(
        "INSERT INTO vehicles (category, year, folder) VALUES (?, ?, ?)",
        (category, year, folder),
    ).lastrowid


def set_done(database, vehicle_id: int, column: str, done: bool) -> None:
    run_query(
        database,
        f"UPDATE vehicles SET {column} = ? WHERE id = ?",
        1 if done else None,
        vehicle_id,
    )


def save_file(database, vehicle_id: int, kind: int, item: str, name: str) -> None:
    run_query(
        database,
        "INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)",
        vehicle_id,
        kind,
        item,
        name,
    )


def held_file(database, vehicle, kind: int, item: str) -> Path | None:
    for row in run_query(
        database,
        "SELECT file FROM files WHERE vehicle_id = ? AND kind = ? AND item = ?",
        vehicle["id"],
        kind,
        item,
    ):
        if has_usable_pdf(path := vehicle_directory(vehicle) / row["file"]):
            return path
    return None


def remove_duplicate_urls(items: list, url_of) -> list:  # keep the first of each URL
    seen, unique = set(), []
    for item in items:
        url = url_of(item)
        if is_reusable_url(url):  # a shared token address is not a duplicate
            if url in seen:
                log.info("Skipping a duplicate URL: %s", shorten_url(url))
                continue
            seen.add(url)
        unique.append(item)
    return unique


def open_database(path: Path = DATABASE_PATH):
    log.info("Opening the progress database at %s", path)
    database = sqlite3.connect(path, timeout=30, isolation_level=None)  # autocommit
    database.row_factory = sqlite3.Row
    for statement in SCHEMA:
        database.execute(statement)
    return database


def check_files_on_disk(database) -> None:  # reopen work whose file is gone
    for leftover in PDF_ROOT.rglob(".kawasaki_*.part"):
        leftover.unlink(missing_ok=True)
    for row in run_query(
        database,
        "SELECT f.vehicle_id, f.kind, f.item, f.file, v.category, v.year, v.folder "
        "FROM files f JOIN vehicles v ON v.id = f.vehicle_id",
    ):
        path = vehicle_directory(row) / row["file"]
        if is_valid_pdf(path):
            continue
        if path.is_file():
            set_aside(path)
        run_query(
            database,
            "DELETE FROM files WHERE vehicle_id = ? AND kind = ? AND item = ?",
            row["vehicle_id"],
            row["kind"],
            row["item"],
        )
        column = "manual_done" if row["kind"] == MANUAL else "parts_done"
        set_done(database, row["vehicle_id"], column, False)


# --------------------------------------------------------------------------- #
# Browser
# --------------------------------------------------------------------------- #


def first_error_line(exception) -> str:  # first line of an error message
    return (str(exception).strip().splitlines() or [type(exception).__name__])[0][
        :300
    ]  # never empty


def report_failure(message: str, exception) -> None:  # log a failure without noise
    if isinstance(
        exception, (ScrapeError, PlaywrightError, OSError)
    ):  # expected problems
        log.error(
            "%s. Reason: %s", message, first_error_line(exception)
        )  # short and clear
    else:  # a real bug deserves the full traceback
        log.error(
            "%s. This was unexpected, so the details follow.", message, exc_info=True
        )  # traceback


def shorten_url(url: str) -> str:  # address as shown in the log
    return (
        url[:100] + "..." if url.startswith("data:") else url
    )  # shorten inline data only


def format_file_size(count: int) -> str:  # readable file size
    return f"{count / 1048576:.1f} MB"  # megabytes


def start_display():  # give the visible browser a screen on a server
    """Start Xvfb on Linux without a desktop. Returns (process or None, headless flag)."""
    if (
        not sys.platform.startswith("linux")
        or os.environ.get("DISPLAY")
        or os.environ.get("WAYLAND_DISPLAY")
    ):  # has a screen
        return None, False  # use it
    if not shutil.which("Xvfb"):  # not installed
        log.warning(
            "No screen and Xvfb is not installed, so the browser may not start."
        )  # explain
        return None, True  # headless
    read_end, write_end = os.pipe()  # Xvfb reports its display number here
    process = subprocess.Popen(
        [
            "Xvfb",
            "-displayfd",
            str(write_end),
            "-screen",
            "0",
            "1920x1080x24",
            "-nolisten",
            "tcp",
        ],  # virtual screen
        pass_fds=(write_end,),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,  # quiet
        start_new_session=True,
    )  # Ctrl+C must not kill it before the browser closes
    os.close(write_end)  # only Xvfb writes
    with os.fdopen(read_end) as reader:  # wait until it is ready
        number = reader.readline().strip()  # display number
    if not number:  # it exited
        log.warning("Xvfb could not start, so the browser runs headless.")  # explain
        return None, True  # headless
    os.environ["DISPLAY"] = f":{number}"  # point the browser at it
    log.info("Started a virtual display :%s", number)  # report it
    return process, False  # visible browser on the virtual screen


class Session:  # owns the browser
    """One anti-detect Firefox shared by both workflows."""

    def __init__(self, headless: bool = False):  # set up empty state
        self.headless = headless  # True only when no screen is available
        self.browser = self.context = self.page = None  # not started yet
        self.launcher = None  # owns the Firefox process
        self.pending: set = set()  # site data requests still in flight
        self.gave_up: set = set()  # manuals skipped after the full wait, this run
        self.reload = False  # True after a failed form step
        self.tiles: dict[str, str] = {}  # owner center links, read once

    async def new_context(self, browser):  # configure a browser context
        context = await browser.new_context(accept_downloads=True)  # isolated profile

        async def upgrade_to_https(route):  # intercept http requests
            secure = re.sub(
                r"^http:", "https:", route.request.url, flags=re.IGNORECASE
            )  # https address
            try:  # the tab may have closed
                await route.fulfill(
                    status=307, headers={"Location": secure}
                )  # the browser follows it
            except PlaywrightError as exception:  # could not redirect
                log.warning(
                    "Could not upgrade %s: %s", shorten_url(secure), exception
                )  # explain

        def track_request(request):  # track site data requests
            if request.resource_type in ("xhr", "fetch") and request.url.startswith(
                ORIGIN
            ):  # our site only
                self.pending.add(request)  # mark as running

        await context.route(
            re.compile(r"^http://", re.IGNORECASE), upgrade_to_https
        )  # apply the upgrade
        context.on("request", track_request)  # count requests
        context.on(
            "requestfinished", lambda request: self.pending.discard(request)
        )  # request done
        context.on(
            "requestfailed", lambda request: self.pending.discard(request)
        )  # request gave up
        await context.add_init_script(
            "window.print = () => {};"
        )  # suppress print dialogs
        context.set_default_timeout(ACTION_TIMEOUT)  # action limit
        context.set_default_navigation_timeout(NAVIGATION_TIMEOUT)  # navigation limit
        return context  # ready context

    async def ensure_working_browser(self) -> None:  # ensure a working browser
        """Start the browser, or replace it if it crashed."""
        if self.page is not None:  # a browser was started before
            try:  # test the current page
                await asyncio.wait_for(
                    self.page.evaluate("1"), TAB_SECONDS
                )  # trivial script
                return  # still alive
            except (PlaywrightError, asyncio.TimeoutError) as exception:  # hung tab
                log.warning(
                    "The tab stopped responding (%s)", first_error_line(exception)
                )  # explain
            try:  # a new tab is enough while the browser lives
                await self.fresh_tab()  # replace the tab
                return  # recovered
            except (PlaywrightError, asyncio.TimeoutError) as exception:  # no tab
                log.warning(
                    "No new tab could be opened (%s)", first_error_line(exception)
                )  # explain
        log.info("Starting the anti-detect Firefox")  # explain
        self.pending.clear()  # forget requests of an old browser
        await self.close()  # drop the old browser
        launcher = InvisiblePlaywright(
            headless=self.headless, locale="en-US", extra_prefs=PRINT_PREFS
        )  # new fingerprint
        self.browser = await launcher.__aenter__()  # start
        self.launcher = launcher  # needed to shut it down completely
        self.context = await self.new_context(self.browser)  # keeps the fingerprint
        self.page = await self.context.new_page()  # main tab

    async def open_tab(self):  # a tab, not a window
        """context.new_page() opens a window in Firefox; window.open() adds a tab."""
        for attempt in range(1, ATTEMPTS + 1):  # the tab may be mid-navigation
            try:  # ask the main tab to open it
                async with self.context.expect_page(
                    timeout=TAB_SECONDS * 1000
                ) as pending:  # wait for the new tab
                    await asyncio.wait_for(
                        self.page.evaluate(
                            "window.open('about:blank', '_blank', 'noopener'); 0"
                        ),
                        TAB_SECONDS,
                    )  # open it
                return await pending.value  # the new tab
            except PlaywrightError:  # the page was busy changing
                if attempt == ATTEMPTS:  # no luck
                    raise  # the caller restarts the browser
                await asyncio.sleep(2)  # let it settle

    async def fresh_tab(self) -> None:  # replace the main tab, same browser
        page = await self.open_tab()  # open the new one first
        self.page = page  # use it from now on
        self.pending.clear()  # forget requests of the old tab
        self.reload = True  # the form page must be loaded again
        await close_extra_tabs(self)  # close every other tab

    async def restart(self) -> None:  # recover from a stuck page
        log.warning("Opening a new tab so the next attempt starts fresh.")  # explain
        try:  # keep the same browser
            await self.fresh_tab()  # new tab, old one closed
        except (PlaywrightError, asyncio.TimeoutError) as exception:  # no tab
            log.warning(
                "No new tab could be opened (%s)", first_error_line(exception)
            )  # explain
            self.page = None  # heal() then starts the browser again

    async def close(self) -> None:  # shut the browser down
        if self.launcher:  # only if started
            log.info("Closing the browser")  # announce
            launcher, self.launcher = self.launcher, None  # close only once
            try:  # closing can fail after a crash
                await launcher.__aexit__(None, None, None)  # browser and helpers
            except Exception as exception:  # not fatal
                log.warning(
                    "Error while closing the browser: %s", exception
                )  # report it


async def close_extra_tabs(session: Session) -> None:  # keep only the main tab
    for tab in list(session.context.pages):  # every open tab
        if tab is not session.page:  # no longer needed
            try:  # it may already be closing
                await asyncio.wait_for(tab.close(), TAB_SECONDS)  # close it
            except (PlaywrightError, asyncio.TimeoutError) as exception:  # not fatal
                log.warning("Could not close a tab: %s", exception)  # explain


async def run_with_retries(
    session: Session, what: str, operation, limit: int = STEP_SECONDS
):  # run with retries
    for attempt in range(1, ATTEMPTS + 1):  # numbered attempts
        try:  # one attempt
            await session.ensure_working_browser()  # make sure the browser works
            try:  # a frozen page must not block the run
                return await asyncio.wait_for(
                    operation(), limit
                )  # success ends the loop
            except asyncio.TimeoutError as exception:  # the time limit was hit
                raise StuckError(f"no result within {limit} seconds") from exception
        except (
            PlaywrightError,
            asyncio.TimeoutError,
            OSError,
            RuntimeError,
            ValueError,
        ) as exception:  # expected errors
            if (
                attempt == ATTEMPTS
                or isinstance(exception, NoPdfError)
                or getattr(exception, "errno", None) == errno.ENOSPC
            ):  # give up
                log.info(
                    "Giving up on %s after %d attempt(s); the next run can retry it",
                    what,
                    attempt,
                )  # explain
                raise  # pass the error on
            log.warning(
                "%s failed (attempt %d/%d), trying again: %s",
                what,
                attempt,
                ATTEMPTS,
                first_error_line(exception),
            )  # one line
            if isinstance(
                exception, (StuckError, PlaywrightError, asyncio.TimeoutError)
            ):
                await session.restart()  # start a new browser
            await asyncio.sleep(2**attempt)  # back off: 2s, then 4s


async def wait_for_page_load(page) -> None:  # wait for page load
    try:  # a slow page is tolerated
        await page.wait_for_load_state("load", timeout=10_000)  # up to 10s
    except PlaywrightTimeout:  # still loading
        log.debug("No load event yet on %s", shorten_url(page.url))  # carry on


async def wait_for_quiet_network(
    session: Session, maximum_seconds: float = 10
) -> None:  # wait for quiet network
    deadline, quiet = (
        time.monotonic() + maximum_seconds,
        0,
    )  # time limit and quiet counter
    while quiet < 3 and time.monotonic() < deadline:  # need three quiet checks
        await session.page.wait_for_timeout(200)  # pause 200ms
        quiet = 0 if session.pending else quiet + 1  # reset while busy


async def wait_for_images(
    page, what: str, seconds: int = WAIT_SECONDS, strict: bool = False
) -> None:  # wait for images
    """Wait for the document and all images. strict also requires an image, and only gives up when loading stalls."""
    started = time.monotonic()  # when waiting began
    deadline, stable, best = (
        started + seconds,
        0,
        -1,
    )  # stall limit, stable checks, most images done
    report = started + 10  # next progress message
    log.info("Waiting for the %s to finish loading its images", what)  # explain
    while (
        time.monotonic() < deadline and time.monotonic() < started + 3600
    ):  # stall limit, and one hour overall
        try:  # the page may be navigating
            ready, done, total = await page.evaluate(  # ask the page
                """strict => { const images = Array.from(document.images);  /* every image */
                    const done = images.filter(image => image.complete).length;  /* finished ones */
                    const ready = document.readyState !== 'loading'  /* document parsed */
                        && images.every(image => image.complete || (!strict && image.loading === 'lazy'))  /* images done */
                        && (!strict || images.length > 0);  /* strict needs an image */
                    return [ready, done, images.length]; }""",  # end of script
                strict,  # script argument
            )  # end of evaluate
        except PlaywrightError:  # navigation in progress
            ready, done, total = False, best, 0  # not ready, no news
        if strict and done > best:  # progress was made
            best = done  # remember the new high
            deadline = time.monotonic() + seconds  # progress restarts the stall clock
        if strict and not ready and time.monotonic() >= report:  # long wait
            report = time.monotonic() + 10  # again in 10s
            log.info(
                "Still loading the %s: %d of %d images finished", what, done, total
            )  # progress
        stable = stable + 1 if ready else 0  # count consecutive successes
        if stable >= 3:  # steady enough
            return  # done
        await page.wait_for_timeout(500 if strict else 200)  # pause before retrying
    if strict:  # loading is mandatory
        raise StuckError(
            f"the {what} stalled: {best} of {total} images finished"
        )  # fail
    log.warning(
        "The %s was still not fully loaded; continuing anyway", what
    )  # otherwise just warn


async def navigate(page, url: str) -> None:  # open a URL
    log.info("Visiting this address: %s", shorten_url(url))  # explain
    try:  # first try
        response = await page.goto(
            make_https_url(url), wait_until="domcontentloaded"
        )  # load the page
    except PlaywrightError as exception:  # navigation failed
        if not any(
            code in str(exception) for code in ("ERR_ABORTED", "NS_BINDING_ABORTED")
        ):  # a real failure
            raise  # pass it on
        await page.wait_for_timeout(1000)  # the site's own redirect cut in
        response = await page.goto(
            make_https_url(url), wait_until="domcontentloaded"
        )  # second try
    if response and response.status >= 400:  # HTTP error
        raise ScrapeError(f"HTTP {response.status} for {shorten_url(url)}")  # fail
    await wait_for_page_load(page)  # wait for load
    for selector in (
        "#onetrust-accept-btn-handler",
        "button:has-text('Accept All')",
    ):  # cookie banners
        try:  # the banner is optional
            button = page.locator(selector).first  # first match
            if await button.is_visible():  # banner shown
                await button.click(timeout=3000)  # accept it
                break  # done
        except PlaywrightError:  # banner vanished or blocked
            log.debug("Cookie banner click failed", exc_info=True)  # show why


async def read_dropdown_options(page, selector: str) -> list[dict]:  # read a dropdown
    """Non-placeholder options of a dropdown."""
    reading = page.locator(f"{selector} option").evaluate_all(  # all option elements
        """elements => elements.map(option => ({value: option.value, text: (option.textContent || '').trim(),  /* value and label */
                                 dataset: Object.assign({}, option.dataset)}))  /* data attributes */"""  # end of script
    )  # end of evaluate
    try:  # a frozen page never answers
        found = await asyncio.wait_for(reading, TAB_SECONDS)  # wait for the answer
    except asyncio.TimeoutError as exception:  # frozen
        raise StuckError(f"the page froze while reading {selector}") from exception
    return [
        option for option in found if option["value"].strip()
    ]  # drop empty placeholders


async def select_and_load(
    page, selector: str, value: str, dependent: str
) -> list[dict]:  # choose and wait
    """Choose a value and wait until the dependent dropdown is refilled."""
    log.info("Choosing %s in the %s drop-down", value, selector.lstrip("#"))  # explain
    if value not in {
        option["value"] for option in await read_dropdown_options(page, selector)
    }:  # value unavailable
        raise ScrapeError(f"option {value!r} not present in {selector}")  # fail
    await page.locator(f"{dependent} option").evaluate_all(  # empty the old list
        "elements => elements.filter(option => option.value.trim()).forEach(option => option.remove())"  # keep the placeholder
    )  # end of evaluate
    answered = asyncio.Event()  # set when the site replies

    def on_response(response):  # watch for the reply
        if response.url.startswith(ORIGIN) and response.request.resource_type in (
            "xhr",
            "fetch",
        ):  # site data
            answered.set()  # reply arrived

    page.on("response", on_response)  # start watching
    try:  # always stop watching
        await page.locator(selector).select_option(value)  # make the choice
        started, last, current = time.monotonic(), None, []  # timing and snapshots
        while (elapsed := time.monotonic() - started) < 30:  # up to 30s
            current = await read_dropdown_options(page, dependent)  # contents now
            if current and current == last:  # refilled and unchanged
                break  # ready
            if (
                not current and answered.is_set() and elapsed >= 5
            ):  # answered with nothing
                break  # give up
            last = current  # remember this snapshot
            await page.wait_for_timeout(200)  # pause
    finally:  # cleanup
        page.remove_listener("response", on_response)  # stop watching
    if not current:  # the site never filled the list
        raise StuckError(
            f"{dependent} stayed empty after choosing {value} in {selector}"
        )
    return current  # new contents


async def open_form(
    session: Session, form_url: str, category: str, year: str = ""
) -> list[dict]:  # fill the form
    """Load a selection form and return the years, or the vehicles when a year is given."""
    session.pending.clear()  # requests cut off by a navigation never finish
    here = session.page.url.split("#")[0].rstrip("/")  # current address
    if session.reload or here != form_url.rstrip("/"):  # not on a healthy form
        await navigate(session.page, form_url)  # open the form
    session.reload = True  # stays set if a step below fails
    current = await session.page.locator(CATEGORY).input_value()  # chosen category
    result = await read_dropdown_options(session.page, YEAR)  # years already listed
    if current != category or not result:  # category must change
        result = await select_and_load(
            session.page, CATEGORY, category, YEAR
        )  # pick the category
    if year and result:  # vehicles wanted
        result = await select_and_load(
            session.page, YEAR, year, PRODUCT
        )  # pick the year
    if not result:  # nothing listed
        raise ScrapeError(f"no {'vehicles' if year else 'model years'} listed")  # fail
    session.reload = False  # the form is fine
    return result  # years or vehicles


async def submit_vehicle(
    session: Session, form_url: str, vehicle, buttons
) -> str:  # submit the form
    """Pick the vehicle, click SELECT and return the resulting URL."""
    page, value = session.page, vehicle["option"]  # tab and option value
    await open_form(
        session, form_url, vehicle["category_value"], vehicle["year"]
    )  # category and year
    await page.locator(PRODUCT).select_option(value)  # pick the vehicle
    if await page.locator(PRODUCT).input_value() != value:  # selection did not stick
        raise ScrapeError("vehicle dropdown did not keep the selection")  # fail
    for selector in buttons:  # try each candidate
        button = page.locator(f"{selector} >> visible=true").first  # visible match
        if await button.count():  # found one
            break  # stop looking
    else:  # no candidate matched
        raise ScrapeError("SELECT button not found")  # fail
    try:  # the button may stay disabled
        await expect(button).to_be_enabled()  # wait until clickable
    except AssertionError as exception:  # report it as a scraping problem
        raise ScrapeError("the SELECT button stayed disabled") from exception  # fail
    try:  # some clicks do not navigate
        async with page.expect_navigation(
            wait_until="domcontentloaded"
        ):  # watch for navigation
            await button.click()  # click
    except PlaywrightTimeout:  # no navigation happened
        log.debug("No full navigation after SELECT")  # report it
    await wait_for_page_load(page)  # wait for load
    await wait_for_quiet_network(session)  # wait for data
    await close_extra_tabs(session)  # SELECT may open a popup
    return page.url  # resulting URL


async def open_section(session: Session, title: str) -> str:  # find a section URL
    """Follow the Owner Center tile with this heading."""
    if title not in session.tiles:  # not read yet

        async def find_tiles() -> None:  # one lookup attempt
            await navigate(session.page, OWNER_CENTER_URL)  # open the owner center once
            tiles = await session.page.locator("a:has(h2)").evaluate_all(  # all tiles
                "elements => elements.map(anchor => [anchor.querySelector('h2').textContent, anchor.getAttribute('href')])"  # heading and link
            )  # end of evaluate
            for heading, href in tiles:  # remember every tile
                if href:  # has a link
                    name = " ".join(
                        heading.replace("\u2019", "'").split()
                    ).upper()  # normalise the heading
                    session.tiles[name] = make_https_url(
                        href, session.page.url
                    )  # store its address
            if title not in session.tiles:  # still missing
                raise ScrapeError(f"tile {title!r} not found")  # fail

        await run_with_retries(session, f"open {title}", find_tiles)  # with retries
    return session.tiles[title]  # section URL


def section_pattern(section: str) -> re.Pattern:  # pattern for vehicle pages
    path = urlparse(section).path.rstrip("/")  # section path
    return re.compile(
        re.escape(path) + r"/(?P<year>[^/?#]+)/(?P<code>[^/?#]+)", re.IGNORECASE
    )  # path/year/code


async def list_categories(session: Session, title: str) -> list[dict]:
    """The vehicle categories offered by one section's form."""
    form_url = await open_section(session, title)

    async def read():
        await navigate(session.page, form_url)
        found = await read_dropdown_options(session.page, CATEGORY)
        if not found:
            raise ScrapeError("no vehicle categories found")
        return found

    return await run_with_retries(session, f"categories of {title}", read)


async def list_years(session: Session, title: str, category: dict) -> list[str]:
    form_url = await open_section(session, title)
    years = await run_with_retries(
        session,
        f"{title} years of {category['text']}",
        lambda: open_form(session, form_url, category["value"]),
    )
    return [option["value"] for option in years]


async def list_vehicles(
    session: Session, database, title: str, category: dict, year: str
) -> list[dict]:
    """Every vehicle one section lists for a category and year."""
    form_url = await open_section(session, title)
    value, name = category["value"], category["text"]
    await asyncio.sleep(2)  # do not hammer the site
    found = await run_with_retries(
        session,
        f"{title} vehicles of {name} {year}",
        lambda: open_form(session, form_url, value, year),
    )
    queue = []
    used = set()  # folder names taken in this year
    for option in sorted(found, key=lambda option: option["value"]):  # stable order
        code = next(
            (
                str(data_value).strip()
                for data_key, data_value in option["dataset"].items()
                if data_value
                and (
                    "modelcode" in data_key.lower()
                    or data_key.lower() in ("code", "model")
                )
            ),
            option["value"].strip(),
        )  # model code
        folder = make_safe_name(option["text"])  # folder from the label
        if folder in used:  # name taken
            folder = make_safe_name(f"{folder}_{code}")  # add the code to separate them
        used.add(folder)  # reserve it
        vehicle_id = vehicle_id_for(
            database, make_safe_name(name), year, folder
        )  # find or add it
        queue.append(
            {
                "id": vehicle_id,
                "category": make_safe_name(name),
                "category_value": value,
                "year": year,
                "folder": folder,  # facts
                "name": option["text"],
                "option": option["value"],  # kept in memory, not in the database
                "code": code,
            }
        )  # site code
    position = {option["value"]: index for index, option in enumerate(found)}
    queue.sort(key=lambda vehicle: position[vehicle["option"]])  # dropdown order
    log.info("%s lists %d vehicle(s) for %s %s", title, len(queue), name, year)
    return queue


# --------------------------------------------------------------------------- #
# Parts
# --------------------------------------------------------------------------- #


async def open_parts_page(
    session: Session, database, vehicle
) -> str:  # reach a vehicle's parts page
    section = await open_section(session, PARTS_TILE)  # parts section
    pattern = section_pattern(section)  # expected URL shape
    try:  # the direct address avoids reloading the form
        await navigate(
            session.page, f"{section.rstrip('/')}/{vehicle['year']}/{vehicle['code']}"
        )  # build it
        url = session.page.url  # where we landed
    except ScrapeError as exception:  # no such page
        log.info(
            "The direct address did not work (%s); using the form", exception
        )  # explain
        url = ""  # force the fallback
    if not pattern.search(urlparse(url).path):  # direct address did not work
        url = await submit_vehicle(
            session, section, vehicle, PARTS_BUTTONS
        )  # use the form
    match = pattern.search(urlparse(url).path)  # extract year and code
    if not match or match["year"] != vehicle["year"]:  # wrong page
        raise ScrapeError(
            f"could not reach the parts page, got {shorten_url(url)}"
        )  # fail
    vehicle["code"] = match["code"]  # the site's model code
    return url  # parts page URL


async def load_all_forms(session: Session) -> None:  # reveal every diagram
    page, previous, stable = session.page, -1, 0  # tab, last count, stability
    for _ in range(40):  # bounded number of rounds
        try:  # the button is optional
            button = page.locator(LOAD_MORE).first  # "more" control
            if await button.is_visible():  # more to show
                await button.click(timeout=5000)  # load more
        except PlaywrightError:  # click failed
            log.debug("Load More click failed", exc_info=True)  # show why
        await page.evaluate(
            "window.scrollTo(0, document.body.scrollHeight)"
        )  # trigger lazy loading
        await wait_for_quiet_network(session)  # wait for data
        count = await page.locator("form").count()  # forms so far
        stable = stable + 1 if count == previous else 0  # unchanged rounds
        previous = count  # remember
        if stable >= 2:  # no more arriving
            break  # done


DIAGRAM_SCRIPT = r"""forms => forms.map(form => {  /* inspect each form */
    const clean = text => (text || '').replace(/\s+/g, ' ').trim()  /* tidy whitespace */
        .replace(/^download\s+/i, '').replace(/\s+pdf$/i, '');  /* strip filler words */
    const action = form.getAttribute('action');  /* submit target */
    const button = form.querySelector('button[type=submit], input[type=submit], button:not([type])');  /* submit button */
    const isDiagram = action && (action.toLowerCase().includes('downloaddiagrampdf')  /* known address */
        || (form.dataset.downloadTokenUrl && form.method === 'post' && button));  /* or token form */
    if (!isDiagram) return null;  /* ignore other forms */
    let title = '';  /* heading text */
    for (let node = form.parentElement, depth = 0; node && depth < 5; node = node.parentElement, depth++) {  /* climb up */
        if (node.querySelectorAll('form').length > 1) break;  /* stop at shared containers */
        const found = Array.from(node.querySelectorAll(  /* search for a title */
            'h1,h2,h3,h4,h5,h6,figcaption,legend,[class*=title i],[class*=name i],[class*=heading i]'))  /* title-like */
            .find(element => !form.contains(element) && element.textContent.trim());  /* outside the form, not empty */
        if (found) { title = found.textContent; break; }  /* take the first */
    }  /* end of climb */
    const attribute = Array.from(form.attributes)  /* form attributes */
        .find(item => /title|name|label/i.test(item.name) && item.value);  /* name-like one */
    const name = [button && button.getAttribute('aria-label'), title, form.textContent,  /* candidates */
                  button && (button.textContent || button.value),  /* button text */
                  button && button.title, attribute && attribute.value]  /* last resorts */
        .map(clean).find(Boolean) || '';  /* first non-empty */
    return {action, name};  /* result for this form */
})"""  # end of script


async def find_diagrams(session: Session) -> list[dict]:  # list a page's diagrams
    page = session.page  # current tab
    await page.wait_for_selector(
        "form", state="attached", timeout=15_000
    )  # wait for forms
    await load_all_forms(session)  # reveal all of them
    if await page.locator(
        "a[rel=next], [class*=pagination i] a"
    ).count():  # more pages exist
        log.warning(
            "Pagination detected on %s; only the loaded page is scanned",
            shorten_url(page.url),
        )  # warn
    diagrams = {}  # keyed by identifier
    for item in await page.locator("form").evaluate_all(
        DIAGRAM_SCRIPT
    ):  # run the script
        if not item:  # not a diagram form
            continue  # skip
        url = make_https_url(item["action"], page.url)  # absolute target
        parts = [
            part for part in urlparse(url).path.split("/") if part
        ]  # path segments
        lowered = [part.lower() for part in parts]  # for matching
        position = (
            lowered.index("downloaddiagrampdf") + 1
            if "downloaddiagrampdf" in lowered
            else len(parts)
        )  # id slot
        numbers = [part for part in parts if part.isdigit()]  # numeric segments
        identifier = (
            parts[position] if position < len(parts) else (numbers or parts or [""])[-1]
        )  # pick the id
        if identifier:  # usable
            diagrams.setdefault(
                identifier,
                {
                    "identifier": identifier,
                    "action": item["action"],
                    "url": url,  # key and targets
                    "name": item["name"] or f"diagram_{identifier}",
                },
            )  # display name
    if not diagrams:  # nothing found
        raise ScrapeError("no diagram download forms found")  # fail
    log.info("This vehicle has %d parts diagram(s)", len(diagrams))  # explain
    return remove_duplicate_urls(list(diagrams.values()), lambda entry: entry["url"])


async def fetch_diagram(
    session: Session, page_url: str, diagram_info: dict
) -> tuple[str, str, bytes]:  # download one diagram
    """Submit the site's own form so its token logic runs."""
    log.info(
        "Downloading parts diagram %s (%s) from %s",
        diagram_info["identifier"],
        diagram_info["name"],
        diagram_info["url"],
    )  # explain
    page = session.page
    selector = f"form[action={json.dumps(diagram_info['action'])}]"
    if (
        urlparse(page.url).path != urlparse(page_url).path
        or not await page.locator(selector).count()
    ):
        await navigate(page, page_url)
        await load_all_forms(session)
    form = page.locator(selector).first
    async with page.expect_download(timeout=NAVIGATION_TIMEOUT) as pending:
        try:
            await form.locator(
                "button[type=submit], input[type=submit], button:not([type])"
            ).first.click(timeout=5000)
        except PlaywrightError:
            await form.evaluate("form => form.requestSubmit()")
    download = await pending.value
    if failure := await download.failure():
        raise ScrapeError(f"browser download failed: {failure}")
    data = Path(await download.path()).read_bytes()
    validate_pdf(data)
    await close_extra_tabs(session)
    return download.url, download.suggested_filename, data


async def process_diagram(
    session: Session, database, vehicle, page_url: str, diagram_info: dict
) -> bool:  # save one diagram
    item = diagram_info["identifier"]
    try:
        if held_file(database, vehicle, DIAGRAM, item):
            return True  # downloaded on an earlier run
        final_url, suggested, data = await run_with_retries(
            session,
            f"diagram {item}",
            lambda: fetch_diagram(session, page_url, diagram_info),
        )
        path = vehicle_directory(vehicle) / diagram_filename(
            final_url, diagram_info["name"], suggested
        )
        if not has_usable_pdf(path):
            write_pdf_file(data, path)
        elif path.read_bytes() != data:  # same name already in this folder
            log.warning("Diagram %s differs from %s and was NOT saved", item, path.name)
        save_file(database, vehicle["id"], DIAGRAM, item, path.name)
        return True
    except Exception as exception:
        report_failure(f"Diagram {item} could not be downloaded", exception)
        return False


async def process_parts_vehicle(
    session: Session, database, vehicle, failures: list
) -> None:  # all diagrams of a vehicle
    label = f"{vehicle['year']} {vehicle['name']} ({vehicle['code']})"  # readable name
    try:  # report any failure

        async def discover_diagrams():  # one discovery attempt
            page_url = await open_parts_page(
                session, database, vehicle
            )  # open the page
            return page_url, await find_diagrams(session)  # list diagrams

        page_url, diagrams = await run_with_retries(
            session, f"parts page of {label}", discover_diagrams
        )  # with retries
        identifiers = [entry["identifier"] for entry in diagrams]  # current ids
        placeholders = ", ".join("?" * len(identifiers))  # placeholders
        run_query(
            database,
            f"DELETE FROM files WHERE vehicle_id = ? AND kind = ? AND item NOT IN ({placeholders})",
            vehicle["id"],
            DIAGRAM,
            *identifiers,
        )  # prune
        results = [
            await process_diagram(session, database, vehicle, page_url, diagram_info)
            for diagram_info in diagrams
        ]  # download each
        set_done(
            database, vehicle["id"], "parts_done", all(results)
        )  # finished only if all succeeded
        log.info(
            "%s: %d of %d diagram(s) held", label, sum(results), len(diagrams)
        )  # summary
        if not all(results):  # some failed
            failures.append(
                f"{label}: {results.count(False)} diagram(s) failed"
            )  # remember it
    except Exception as exception:  # anything went wrong
        failures.append(f"{label}: {first_error_line(exception)}")  # remember it
        report_failure(
            f"The parts for {label} could not be completed", exception
        )  # report it


# --------------------------------------------------------------------------- #
# Manuals
# --------------------------------------------------------------------------- #

MANUAL_SCRIPT = """headings => {  /* pair headings with links */
    const links = Array.from(document.querySelectorAll('a')).filter(anchor =>  /* all anchors */
        anchor.matches('#manualLink, a[aria-label^="VIEW MANUAL" i]')  /* known markers */
        || anchor.textContent.toUpperCase().includes('VIEW MANUAL'));  /* or link text */
    const result = headings.map(heading => [heading.textContent.trim(), null]);  /* title, no link yet */
    for (const link of links) {  /* each manual link */
        let owner = -1;  /* index of its heading */
        headings.forEach((heading, index) => {  /* check every heading */
            if (heading.compareDocumentPosition(link) & Node.DOCUMENT_POSITION_FOLLOWING) owner = index;  /* last one before it */
        });  /* end of heading loop */
        if (owner >= 0 && !result[owner][1]) result[owner][1] = link.getAttribute('href');  /* keep the first */
    }  /* end of link loop */
    return result;  /* pairs */
}"""  # end of script


async def manual_links(page) -> dict[str, str]:  # read manual links
    """{name: url}. "Owner's Manual, KLE500C/D (2027)" is named owners_manual."""
    try:  # there may be none
        await page.wait_for_selector(
            "h4.headTwo", state="attached", timeout=15_000
        )  # wait for headings
    except PlaywrightTimeout:  # no headings
        log.info("No manual headings on %s", shorten_url(page.url))  # explain
        return {}  # empty result
    manuals: dict[str, str] = {}  # name to URL
    for title, href in await page.locator("h4.headTwo").evaluate_all(
        MANUAL_SCRIPT
    ):  # each heading
        base = make_safe_name(
            title.replace("\u2019", "'").split(",", 1)[0].replace("'", "")
        )  # name before the comma
        if not href:  # no link
            continue  # nothing to download
        url, name, number = (
            make_https_url(href.strip(), page.url),
            base,
            1,
        )  # absolute URL and name
        while manuals.get(name, url) != url:  # same heading, different manual
            number += 1  # next suffix
            name = f"{base}_{number}"  # numbered name
        manuals[name] = url  # store it
        log.info("Found a manual called %s: %s", name, shorten_url(url))  # explain
    return dict(remove_duplicate_urls(list(manuals.items()), lambda entry: entry[1]))


async def find_ebook_frame(page):  # locate the eBook viewer
    for frame in page.frames:  # every frame
        try:  # frames can detach
            if await frame.locator(EBOOK_LAST).count():  # has the viewer button
                return frame  # found
        except PlaywrightError:  # frame unavailable
            log.debug("Could not inspect frame %s", shorten_url(frame.url))  # report it
    return None  # not an eBook


# Retry broken images once. They are harmless only if every page is present
# and none of them comes from the folder that holds the page images.
IMAGE_SCRIPT = """async pages => {  /* check the images */
    const all = Array.from(document.images);  /* every image */
    for (let round = 1; round <= 5; round++) {  /* up to five rounds */
        const broken = all.filter(image => !image.naturalWidth && image.getAttribute('src'));  /* still missing */
        if (!broken.length) break;  /* all loaded */
        await new Promise(resolve => setTimeout(resolve, round * 3000));  /* wait longer each time */
        await Promise.all(broken.map(image => {  /* reload only these */
            const src = image.getAttribute('src');  /* its address */
            image.removeAttribute('src');  /* forget the failed load */
            image.loading = 'eager';  /* load immediately */
            image.src = src;  /* request again */
            return Promise.race([image.decode().catch(() => {}), new Promise(resolve => setTimeout(resolve, 30000))]);  /* limit */
        }));  /* end of round */
    }  /* end of rounds */
    const folder = image => image.src.split('?')[0].replace(/[^/]*$/, '');  /* image folder */
    const large = all.filter(image => image.naturalWidth >= 300);  /* likely book pages */
    const folders = new Set(large.map(folder));  /* page folders */
    const bad = all.filter(image => !image.naturalWidth);  /* still broken */
    const harmless = large.length >= pages  /* all pages present */
        && bad.every(image => !image.getAttribute('src') || !folders.has(folder(image)));  /* none is a page */
    if (harmless) bad.forEach(image => image.style.display = 'none');  /* hide them */
    return {harmless, broken: bad.map(image => image.getAttribute('src') || '(empty src)')};  /* report */
}"""  # end of script


# The page size the eBook asks for, in CSS pixels, or null if it names none.
PAGE_SIZE_SCRIPT = """() => {  /* find the @page size */
    let size = '';  /* last rule wins */
    for (const sheet of document.styleSheets) {  /* every stylesheet */
        try {  /* foreign sheets cannot be read */
            for (const rule of sheet.cssRules)  /* every rule */
                if (rule.constructor.name === 'CSSPageRule')  /* page rules only */
                    size = rule.style.getPropertyValue('size') || size;  /* its size */
        } catch (e) {}  /* skip */
    }  /* end of sheets */
    const lengths = size.match(/[\\d.]+(px|pt|in|cm|mm)/g);  /* explicit lengths only */
    if (!lengths) return null;  /* named or missing size */
    const probe = document.body.appendChild(document.createElement('div'));  /* ruler */
    const pixels = lengths.map(length => { probe.style.width = length; return parseFloat(getComputedStyle(probe).width); });  /* convert */
    probe.remove();  /* tidy up */
    return [pixels[0], pixels[1] || pixels[0]];  /* width and height */
}"""  # end of script


def crop_pages(
    data: bytes, width: float, height: float
) -> bytes:  # undo the paper size
    """Firefox prints onto A4: small pages sit top left, large ones are shrunk and centred."""
    writer = PdfWriter(clone_from=io.BytesIO(data))  # editable copy
    for page in writer.pages:  # every page
        paper_width, paper_height = float(page.mediabox.width), float(
            page.mediabox.height
        )  # A4
        content_width, content_height = width * 0.75, height * 0.75  # pixels to points
        scale = min(
            1.0, paper_width / content_width, paper_height / content_height
        )  # shrink Firefox applied
        left = (
            (paper_width - content_width * scale) / 2 if scale < 1 else 0
        )  # horizontal position
        box = RectangleObject(
            [
                left,
                paper_height - content_height * scale,
                left + content_width * scale,
                paper_height,
            ]
        )  # content
        page.mediabox = page.cropbox = box  # keep only the content
    output = io.BytesIO()  # result
    writer.write(output)  # serialise
    return output.getvalue()  # cropped PDF


async def print_tab(page) -> bytes:  # let Firefox save this tab as a PDF
    PRINT_FILE.unlink(missing_ok=True)  # remove an old result
    await page.evaluate("window.print()")  # prints silently to PRINT_FILE
    deadline, last = time.monotonic() + RENDER_SECONDS, -1  # limit and last size
    while time.monotonic() < deadline:  # wait for a finished file
        await page.wait_for_timeout(1000)  # pause
        current = PRINT_FILE.stat().st_size if PRINT_FILE.exists() else 0  # size now
        if current and current == last and is_valid_pdf(PRINT_FILE):  # complete
            data = PRINT_FILE.read_bytes()  # read it
            PRINT_FILE.unlink()  # tidy up
            return data  # PDF bytes
        last = current  # remember
    raise StuckError("Firefox did not finish writing the PDF")  # give up


async def print_to_pdf(
    session: Session, url: str, pages: int
) -> bytes:  # render an eBook
    """Print the eBook from a temporary tab of the same browser."""
    log.info(
        "Building a %d-page PDF in a new tab. Print page: %s", pages, shorten_url(url)
    )  # explain
    page = await session.open_tab()  # new tab in the same window
    try:  # always close it
        await page.goto(url, wait_until="domcontentloaded")  # open the print page
        await page.evaluate(
            "document.images && Array.from(document.images).forEach(image => image.loading = 'eager')"
        )  # load all
        await page.evaluate(
            "window.scrollTo(0, document.body.scrollHeight)"
        )  # scroll to the end
        await wait_for_images(
            page, "eBook print page", RENDER_SECONDS, strict=True
        )  # wait for images
        result = await page.evaluate(
            IMAGE_SCRIPT, pages
        )  # retry broken images, then check
        if result["broken"]:  # some failed
            names = ", ".join(result["broken"][:5])  # first five
            if not result["harmless"]:  # pages are affected
                raise NoPdfError(
                    f"{len(result['broken'])} page image(s) would not load: {names}"
                )  # fail
            log.warning(
                "Ignoring broken image(s) that are not book pages: %s", names
            )  # otherwise warn
        page_size = await page.evaluate(PAGE_SIZE_SCRIPT)  # size the eBook wants
        data = await print_tab(page)  # make the PDF
        if page_size:  # cut the paper down to that size
            data = crop_pages(data, *page_size)  # crop
        validate_pdf(data, pages)  # validate page count
        return data  # PDF bytes
    finally:  # cleanup
        await page.close()  # close the print tab


async def wait_viewer_controls(
    session: Session, page, viewer, problems, deadline: float
):  # get a working toolbar
    controls = (
        EBOOK_PAGE,
        EBOOK_LAST,
        EBOOK_PRINT,
    )  # page box, last-page and print buttons
    woke = False  # whether the mouse was moved yet
    refresh = time.monotonic() + REFRESH_SECONDS  # when to reload the page
    log.info(
        "Waiting up to %d minutes for the flipbook toolbar", VIEWER_SECONDS // 60
    )  # explain
    while time.monotonic() < deadline:  # poll
        viewer = await find_ebook_frame(page) or viewer  # the frame may be replaced
        try:  # elements can vanish while polling
            visible = [
                await viewer.locator(control).first.is_visible() for control in controls
            ]  # one flag per control
        except PlaywrightError:  # frame is changing
            visible = [False]  # not ready
        if all(visible):  # everything shows
            return viewer  # done
        if not woke and time.monotonic() > refresh - REFRESH_SECONDS + 20:
            woke = True  # once per page load, twenty seconds in
            await page.mouse.move(600, 400)  # over the book
            await page.mouse.move(600, 860)  # towards the toolbar area
        if time.monotonic() >= refresh:  # still no toolbar, so reload
            log.info(
                "The toolbar is still not showing, refreshing the page: %s",
                shorten_url(page.url),
            )  # explain
            problems.clear()  # report only what goes wrong after the reload
            try:  # a slow reload must not end the wait
                await page.reload(wait_until="domcontentloaded")  # refresh
                await wait_for_images(page, "eBook viewer")  # let it load again
            except PlaywrightError as exception:  # try again at the next refresh
                log.warning("Refresh failed: %s", first_error_line(exception))
            refresh, woke = time.monotonic() + REFRESH_SECONDS, False  # restart
        await page.wait_for_timeout(500)  # pause
    raise NoPdfError(await viewer_report(page, viewer, problems))  # skip, no retry


async def viewer_report(page, viewer, problems) -> str:  # build the explanation
    facts = []  # sentences for the log
    try:  # the page may be gone
        title = (
            await viewer.locator(EBOOK_PAGE).first.get_attribute("title", timeout=3000)
            or ""
        )  # raw template?
        if "{{" in title:  # Vue never replaced its placeholders
            facts.append("the viewer's own script never started")  # key clue
        states = [
            f"{control}: {'visible' if await viewer.locator(control).first.is_visible() else 'hidden or missing'}"  # each control
            for control in (EBOOK_PAGE, EBOOK_LAST, EBOOK_PRINT)
        ]  # all three
        facts.append("controls: " + ", ".join(states))  # list them
    except PlaywrightError as exception:  # could not inspect
        facts.append(
            f"the controls could not be inspected ({first_error_line(exception)})"
        )  # say so
    if problems:  # what went wrong while loading
        facts.append("while loading: " + "; ".join(problems[:8]))  # first few
    return (
        "the flipbook toolbar never appeared at "
        + shorten_url(page.url)
        + ": "
        + "; ".join(facts)
    )  # message


async def capture_ebook(
    session: Session, page, viewer, known, problems, deadline: float
) -> tuple[str, bytes | None]:  # export a flipbook
    """Go to the last page, click Printing, then export pages 1 to last."""
    log.info(
        "This manual is a flipbook, so it will be converted: %s", shorten_url(page.url)
    )  # explain
    await wait_for_images(page, "eBook viewer")  # wait for the viewer
    viewer = await wait_viewer_controls(
        session, page, viewer, problems, deadline
    )  # make sure the toolbar works

    async def read_shown_page_number() -> int:  # current page number
        numbers = re.findall(
            r"\d+", await viewer.locator(EBOOK_PAGE).first.input_value()
        )  # read the box
        return max(map(int, numbers), default=0)  # highest number

    before = await read_shown_page_number()  # starting page
    await viewer.locator(EBOOK_LAST).first.click()  # jump to the end
    started, last, stable = time.monotonic(), 0, 0  # timing and stability
    while time.monotonic() - started < 15:  # up to 15s
        current = await read_shown_page_number()  # page now
        stable = stable + 1 if current and current == last else 0  # unchanged checks
        last = current  # remember
        if stable >= 3 and (
            current != before or time.monotonic() - started > 4
        ):  # settled
            break  # done
        await page.wait_for_timeout(300)  # pause

    seen: list[str] = []  # print page addresses
    pattern = re.compile(re.escape(EBOOK_PRINT_MARKER))  # matches the print page
    tabs = set(session.context.pages)  # tabs open before the click

    async def intercept_print_page(
        route,
    ):  # stop the main browser loading the print page
        seen.append(route.request.url)  # remember the address
        await route.fulfill(
            status=200, content_type="text/html", body=""
        )  # blank stand-in

    await session.context.route(pattern, intercept_print_page)  # watch for it
    try:  # always remove the watcher
        await viewer.locator(EBOOK_PRINT).first.click()  # ask for the print page
        deadline = time.monotonic() + WAIT_SECONDS  # time limit
        while not seen and time.monotonic() < deadline:  # wait for it
            await page.wait_for_timeout(250)  # pause
    finally:  # cleanup
        await session.context.unroute(pattern, intercept_print_page)  # stop watching
        for tab in session.context.pages:  # every tab
            if tab not in tabs:  # opened by the click
                await tab.close()  # close it
    if not seen:  # never appeared
        raise ScrapeError("the Printing button did not open the print page")  # fail
    print_url = make_https_url(seen[0])  # force https
    parameters = parse_qs(urlparse(print_url).query)  # read parameters
    total = max(
        (
            int(data_value)
            for data_key in ("start", "end")
            for data_value in parameters.get(data_key, [])
            if data_value.isdigit()
        ),
        default=0,
    )  # last page
    if not total or (last and last != total):  # counts disagree
        raise ScrapeError(
            f"eBook page mismatch: viewer {last}, print URL {total}"
        )  # fail
    full = re.sub(r"([?&])start=\d+", r"\g<1>start=1", print_url)  # start at page 1
    full = re.sub(r"([?&])end=\d+", rf"\g<1>end={total}", full)  # end at the last page
    stable_url = re.sub(
        r"&$|\?$", "", re.sub(r"([?&])c=[^&]*&?", r"\1", full)
    )  # drop cache parameter
    if known(stable_url):  # already saved
        return stable_url, None  # nothing to print
    await page.close()  # the viewer tab is no longer needed
    return stable_url, await print_to_pdf(session, full, total)  # convert


async def capture_pdf(
    session: Session, manual_url: str, known
) -> tuple[str, bytes | None]:  # get a manual
    """Open the viewer in a scratch tab: (final URL, bytes, or None if a copy already exists)."""
    if manual_url in session.gave_up:
        raise NoPdfError("skipped: already waited the full time in this run")
    log.info("Opening the manual viewer: %s", shorten_url(manual_url))  # explain
    page = await session.open_tab()  # scratch tab in the same window
    responses, downloads = [], []  # captured results
    problems: list[str] = []  # shown only if the viewer fails

    def on_response(response):  # spot PDF responses
        if 300 <= response.status < 400:  # a redirect has no body
            return  # ignore it
        if "pdf" in response.headers.get("content-type", "").lower() or urlparse(
            response.url
        ).path.lower().endswith(
            ".pdf"
        ):  # a PDF
            responses.append(response)  # keep it

    async def fetch_pdf_in_page(url: str) -> bytes:  # read a PDF from within the page
        try:  # the tab may refuse
            encoded = await page.evaluate(  # runs in the browser
                """async url => {  /* read the file */
                    const reply = await fetch(url, {cache: 'force-cache', credentials: 'include'});  /* cached copy */
                    if (!reply.ok || !reply.url.startsWith('https://')) return '';  /* unusable */
                    const blob = await reply.blob();  /* contents */
                    return await new Promise(done => {  /* encode */
                        const reader = new FileReader();  /* reader */
                        reader.onload = () => done(reader.result.split(',')[1] || '');  /* base64 part */
                        reader.readAsDataURL(blob);  /* start */
                    });  /* end of promise */
                }""",  # end of script
                url,  # argument
            )  # end of evaluate
            return base64.b64decode(encoded)  # bytes
        except PlaywrightError as exception:  # blocked or navigated away
            log.info(
                "The browser could not read %s: %s",
                shorten_url(url),
                first_error_line(exception),
            )  # explain
            return b""  # nothing

    page.on("response", on_response)  # watch responses
    page.on("download", lambda download: downloads.append(download))  # watch downloads
    page.on(
        "pageerror",
        lambda error: problems.append("script error " + first_error_line(error)[:150]),
    )  # keep for later
    page.on(
        "requestfailed",
        lambda event: problems.append(
            f"request failed {shorten_url(event.url)} ({event.failure})"
        ),
    )  # keep for later
    page.on(
        "response",
        lambda event: (
            problems.append(f"HTTP {event.status} from {shorten_url(event.url)}")
            if event.status >= 400
            else None
        ),
    )  # keep
    try:  # always close the tab
        status = None  # HTTP status of the viewer
        try:  # a direct download aborts navigation
            main_response = await page.goto(
                manual_url, wait_until="domcontentloaded", referer=f"{ORIGIN}/"
            )  # open viewer
            status = main_response.status if main_response else None  # record status
        except PlaywrightError as exception:  # expected when a PDF downloads directly
            log.debug("Viewer navigation ended: %s", exception)  # report it
        content_type = (  # what the manual address itself answered with
            main_response.headers.get("content-type", "").lower() if status else ""
        )  # empty when the navigation turned into a download
        if status and status < 400 and "application/pdf" in content_type:  # a PDF
            final_url = main_response.url  # address after redirects
            if known(final_url):  # already saved
                return final_url, None  # no bytes needed
            log.info("Downloading the PDF directly: %s", shorten_url(final_url))
            reply = await session.context.request.get(
                final_url,
                headers={"Referer": f"{ORIGIN}/"},
                timeout=RENDER_SECONDS * 1000,
            )  # fetch the file without a viewer
            data = await reply.body()  # file contents
            if data.startswith(b"%PDF-"):  # really a PDF
                return final_url, data  # done
            log.warning(
                "The direct download returned HTTP %s and no PDF; watching the tab",
                reply.status,
            )  # fall back to the loop below
        deadline = time.monotonic() + VIEWER_SECONDS  # then this manual is skipped
        refresh = time.monotonic() + REFRESH_SECONDS  # next reload
        tried: set = set()  # already examined
        report = time.monotonic() + 15  # next progress message
        while time.monotonic() < deadline:  # watch until something usable appears
            for download in [
                entry for entry in downloads if entry not in tried
            ]:  # new downloads
                tried.add(download)  # examine once
                if known(download.url):  # already saved
                    await download.cancel()  # stop the transfer to save bandwidth
                    return download.url, None  # no bytes needed
                if not await download.failure():  # succeeded
                    data = Path(await download.path()).read_bytes()  # read it
                    if data.startswith(b"%PDF-"):  # really a PDF
                        return download.url, data  # done
            for response in [
                event for event in responses if event not in tried
            ]:  # new responses
                tried.add(response)  # examine once
                request = response.request  # request behind this response
                while request.redirected_from:  # walk back to the first address
                    request = request.redirected_from  # previous hop
                source = request.url  # address that earlier runs stored
                if known(source):  # already saved
                    return source, None  # no bytes needed
                try:  # body may be unavailable
                    data = await response.body()  # read it
                except PlaywrightError:  # not kept by the browser
                    data = b""  # nothing
                if not data.startswith(b"%PDF-"):  # viewer page instead of the file
                    data = await fetch_pdf_in_page(response.url)  # read it from the tab
                if data.startswith(b"%PDF-"):  # got it
                    return source, data  # done
            if viewer := await find_ebook_frame(page):  # eBook viewer
                try:
                    return await capture_ebook(
                        session, page, viewer, known, problems, deadline
                    )  # export it
                except NoPdfError:
                    session.gave_up.add(manual_url)
                    raise
            if (
                status
                and status >= 400
                and time.monotonic() > deadline - VIEWER_SECONDS + WAIT_SECONDS
            ):  # still refused
                break  # stop waiting
            if time.monotonic() >= report:  # long wait
                report = time.monotonic() + 15  # again in 15s
                log.info(
                    "Still waiting on the viewer at %s", shorten_url(page.url)
                )  # progress
            if time.monotonic() >= refresh:  # no controls yet, so load it again
                log.info("No controls yet, refreshing: %s", shorten_url(manual_url))
                problems.clear()
                try:
                    reply = await page.goto(
                        manual_url,
                        wait_until="domcontentloaded",
                        referer=f"{ORIGIN}/",
                    )
                    status = reply.status if reply else status
                except PlaywrightError as exception:  # try again next minute
                    log.warning("Refresh failed: %s", first_error_line(exception))
                refresh = time.monotonic() + REFRESH_SECONDS
            await page.wait_for_timeout(500)  # pause
        links = await page.evaluate(  # links in the page
            """() => [...performance.getEntriesByType('resource').map(entry => entry.name),  /* loaded resources */
                      ...Array.from(document.querySelectorAll('iframe[src],embed[src],object[data],a[href]'),  /* elements */
                                    element => element.src || element.data || element.href)]  /* their addresses */"""  # end of script
        )  # end of evaluate
        for link in dict.fromkeys(links):  # unique links
            if isinstance(link, str) and urlparse(link).path.lower().endswith(
                ".pdf"
            ):  # SVG links are not text
                if known(link):  # already saved
                    return link, None  # no bytes needed
                if (data := await fetch_pdf_in_page(link)).startswith(
                    b"%PDF-"
                ):  # download works
                    return link, data  # done
        page_text = " ".join((await page.inner_text("body")).split())[
            :300
        ]  # what the page says
        if status and status >= 400:  # viewer error
            raise NoPdfError(
                f"the server kept answering HTTP {status} for {shorten_url(page.url)} (page says {page_text!r})"
            )  # no retry
        session.gave_up.add(manual_url)
        raise NoPdfError(
            f"no controls after {VIEWER_SECONDS // 60} minutes, skipping "
            f"(HTTP {status}, page text {page_text!r})"
        )  # not retried in this run
    finally:  # cleanup
        await close_extra_tabs(session)  # the viewer tab and any popups


async def save_manual(
    session: Session, url: str, destination: Path
) -> tuple[str, Path]:  # status and file
    """destination carries the heading name, used if the server gives none."""
    final_url, data = await capture_pdf(session, url, lambda address: False)
    if data is None:
        raise ScrapeError("the manual viewer returned no file")
    validate_pdf(data)
    path = destination.parent / (
        diagram_filename(final_url, destination.stem)
        if url_file_name(final_url)
        else destination.name  # flipbooks have no PDF address
    )
    if has_usable_pdf(path):
        return "skipped", path
    write_pdf_file(data, path)
    return "completed", path


async def process_manual_vehicle(
    session: Session, database, vehicle, statistics: Counter, failures: list
) -> None:  # one vehicle
    vehicle_id = vehicle["id"]  # database id
    label = f"{vehicle['year']} {vehicle['code']}"  # readable name
    if run_query(
        database, "SELECT 1 FROM vehicles WHERE id = ? AND manual_done = 1", vehicle_id
    ):  # finished earlier
        statistics["skipped"] += 1  # the startup scan already confirmed the files
        return  # no request at all
    try:  # report any failure
        section = await open_section(session, MANUALS_TILE)  # manuals section
        pattern = section_pattern(section)  # expected URL shape

        async def open_page():  # one attempt
            try:  # go straight to the vehicle
                await navigate(
                    session.page,
                    f"{section.rstrip('/')}/{vehicle['year']}/{vehicle['code']}",
                )  # open it
                match = pattern.search(
                    urlparse(session.page.url).path
                )  # where we landed
                if match and match["year"] == vehicle["year"]:  # right kind of page
                    links = await manual_links(session.page)  # read the manuals
                    if links or vehicle["code"] in await session.page.inner_text(
                        "body"
                    ):  # real vehicle page
                        return match["code"], links  # done
            except ScrapeError as exception:  # no such page
                log.info(
                    "The direct address did not work (%s); using the form", exception
                )  # explain
            url = await submit_vehicle(
                session, section, vehicle, MANUAL_BUTTONS
            )  # fallback: the form
            match = pattern.search(urlparse(url).path)  # extract year and code
            if not match or match["year"] != vehicle["year"]:  # wrong page
                raise ScrapeError(
                    f"unexpected manual page URL: {shorten_url(url)}"
                )  # fail
            return match["code"], await manual_links(session.page)  # code, links

        code, manuals = await run_with_retries(
            session, f"manual page of {label}", open_page
        )  # with retries
        vehicle["code"] = code  # the site's model code
        if not manuals:  # nothing to download, check again next run
            statistics["without manual"] += 1  # count it
            return  # nothing to do
        names = [f"{name}.pdf" for name in manuals]  # current file names
        placeholders = ", ".join("?" * len(names))  # placeholders
        run_query(
            database,
            f"DELETE FROM files WHERE vehicle_id = ? AND kind = ? AND item NOT IN ({placeholders})",
            vehicle_id,
            MANUAL,
            *names,
        )  # prune
        error_count = 0  # failed manuals
        for name, url in manuals.items():  # each manual
            item = f"{name}.pdf"  # identity in the database
            folder = vehicle_directory(vehicle)
            try:  # one failure must not stop the rest
                status = "skipped"
                path = held_file(database, vehicle, MANUAL, item)
                if not path:
                    status, path = await run_with_retries(
                        session,
                        f"{label} {name}",
                        lambda: save_manual(session, url, folder / item),
                        MANUAL_SECONDS,
                    )
                save_file(database, vehicle_id, MANUAL, item, path.name)
                statistics[
                    "saved" if status == "completed" else "skipped"
                ] += 1  # count it
            except Exception as exception:  # this manual failed
                error_count += 1  # for the vehicle
                statistics["failed"] += 1  # for the run
                failures.append(
                    f"{label} {name}: {first_error_line(exception)}"
                )  # remember it
                report_failure(
                    f"The manual {name} for {label} could not be saved", exception
                )  # report it
        set_done(
            database, vehicle_id, "manual_done", not error_count
        )  # finished only if all succeeded
    except Exception as exception:  # vehicle level failure
        failures.append(f"{label}: {first_error_line(exception)}")  # remember it
        report_failure(
            f"The manuals for {label} could not be processed", exception
        )  # report it


# --------------------------------------------------------------------------- #
# Scraping order: category, then year, then vehicle (manuals and parts together)
# --------------------------------------------------------------------------- #

SECTIONS = {"manuals": MANUALS_TILE, "parts": PARTS_TILE}


def note_failure(failures: list, what: str, exception) -> None:
    failures.append(f"{what}: {first_error_line(exception)}")
    report_failure(failures[-1], exception)


async def run_scrape(session: Session, database, wanted: list[str]) -> bool:
    statistics, failures = Counter(), []

    categories: dict = {}  # category -> {section: its dropdown option}, in site order
    for section in wanted:
        try:
            for option in await list_categories(session, SECTIONS[section]):
                slug = make_safe_name(option["text"])
                categories.setdefault(slug, {})[section] = option
        except Exception as exception:
            note_failure(failures, f"{section} categories", exception)

    def site_number(item) -> int:  # the dropdown's value: 1, 2, 3, ...
        value = next(iter(item[1].values()))["value"]
        return int(value) if value.isdigit() else sys.maxsize

    ordered = sorted(categories.items(), key=site_number)
    log.info("Category order: %s", ", ".join(slug for slug, _ in ordered))
    for number, (slug, offered) in enumerate(ordered, 1):
        log.info("##### Category %d of %d: %s #####", number, len(categories), slug)
        years: dict = {}  # year -> sections that list it
        for section, category in offered.items():
            try:
                for year in await list_years(session, SECTIONS[section], category):
                    years.setdefault(year, []).append(section)
            except Exception as exception:
                note_failure(failures, f"{section} years of {slug}", exception)

        newest_first = sorted(
            years, key=lambda y: int(y) if y.isdigit() else 0, reverse=True
        )
        for year in newest_first:
            vehicles: dict = {}  # vehicle id -> {section: vehicle}
            for section in years[year]:
                try:
                    for vehicle in await list_vehicles(
                        session, database, SECTIONS[section], offered[section], year
                    ):
                        vehicles.setdefault(vehicle["id"], {})[section] = vehicle
                except Exception as exception:
                    note_failure(
                        failures, f"{section} vehicles of {slug} {year}", exception
                    )

            for count, entry in enumerate(vehicles.values(), 1):
                first = next(iter(entry.values()))
                log.info(
                    "========== %s %s, vehicle %d of %d: %s ==========",
                    slug,
                    year,
                    count,
                    len(vehicles),
                    first["name"],
                )
                if "manuals" in entry:
                    await process_manual_vehicle(
                        session, database, entry["manuals"], statistics, failures
                    )
                if "parts" in entry:
                    if run_query(
                        database,
                        "SELECT 1 FROM vehicles WHERE id = ? AND parts_done = 1",
                        entry["parts"]["id"],
                    ):
                        log.info("All diagrams were finished earlier; skipping")
                    else:
                        await process_parts_vehicle(
                            session, database, entry["parts"], failures
                        )
            log.info("Finished %s %s", slug, year)
        log.info("Finished category %s", slug)

    log.info("Manuals: %s", dict(statistics))
    for failure in failures:
        log.info("  failed: %s", failure)
    return not failures


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def take_lock():  # one run per data folder, without any lock file
    """A Linux abstract socket: it exists only in the kernel and vanishes when the process ends."""
    if not sys.platform.startswith("linux"):  # only Linux has these
        log.warning(
            "No process lock on this system; do not start two runs at once"
        )  # explain
        return None  # carry on
    lock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # local socket
    try:  # the name can be bound only once
        lock.bind(
            "\0kawasaki:" + hashlib.sha256(str(BASE_DIR).encode()).hexdigest()
        )  # leading zero byte means no file
    except OSError:  # already bound
        log.error("Another run is already using %s", BASE_DIR)  # explain
        sys.exit(3)  # busy exit code
    return lock  # keep a reference so it stays open


async def run_workflows(
    workflows: list[str], database
) -> dict[str, bool]:  # browser work
    results: dict[str, bool] = {}  # outcome per workflow
    display, headless = start_display()  # screen for the browser
    try:  # always stop the display
        session = Session(headless)  # browser holder
        try:  # always close the browser
            name = " + ".join(workflows)
            results[name] = False  # assume failure
            try:
                for round_number in (1, 2):  # second pass retries failures
                    await session.ensure_working_browser()
                    results[name] = await run_scrape(session, database, workflows)
                    if results[name]:
                        break
                    if round_number == 1:
                        log.info("Making a second pass over what failed")
            except Exception:
                log.exception("Scraping failed")
        finally:  # browser cleanup
            await session.close()  # close it
    finally:  # display cleanup
        if display:  # we started one
            display.terminate()  # stop it
    return results  # outcomes


async def main(workflows: list[str]) -> int:  # run the chosen workflows
    started = time.monotonic()  # start time
    try:  # "systemctl stop" and EC2 shutdown send SIGTERM
        asyncio.get_running_loop().add_signal_handler(
            signal.SIGTERM, asyncio.current_task().cancel
        )  # stop cleanly
    except NotImplementedError:  # Windows
        pass  # not available there
    database = open_database()  # open the database
    try:  # always close it
        check_files_on_disk(database)  # reopen work whose file is gone
        try:
            results = await run_workflows(workflows, database)  # download
        except DiskFullError as exception:
            log.error("Stopped: %s. Free some space and run again.", exception)
            return 1
        for name, succeeded in results.items():  # each result
            log.info("%s: %s", name, "SUCCESS" if succeeded else "FAILED")  # print it
        log.info("Total time: %ds", time.monotonic() - started)  # duration
        return 0 if results and all(results.values()) else 1  # exit code
    finally:  # cleanup
        database.close()  # close the database


if __name__ == "__main__":  # only when run directly
    arguments = sys.argv[1:]  # command line arguments
    if arguments not in ([], ["manuals"], ["parts"]):  # invalid input
        print("Usage: python3 main.py [manuals|parts]", file=sys.stderr)  # show usage
        sys.exit(2)  # usage error code
    PDF_ROOT.mkdir(parents=True, exist_ok=True)  # data folders
    lock = take_lock()  # held until the process exits
    logging.basicConfig(  # configure logging
        level=logging.INFO,  # our own messages only
        format="%(asctime)s | %(levelname)-7s | %(message)s",  # aligned columns
        datefmt="%Y-%m-%d %H:%M:%S",  # long runs span several days
        stream=sys.stdout,  # console only
    )  # end of configuration
    logging.captureWarnings(True)  # route Python warnings to the log
    os.environ.pop("DEBUG", None)  # keeps Playwright from printing cookies and requests
    logging.getLogger("pypdf").setLevel(logging.ERROR)  # hide library chatter
    try:  # handle Ctrl+C and SIGTERM
        sys.exit(asyncio.run(main(arguments or ["manuals", "parts"])))  # run and exit
    except (KeyboardInterrupt, asyncio.CancelledError):  # stopped
        log.warning(
            "Interrupted; progress is saved and the next run will resume"
        )  # report it
        sys.exit(130)  # interrupted exit code
