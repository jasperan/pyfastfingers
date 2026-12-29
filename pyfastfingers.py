"""Plays the 10fastfingers.com typing test at the speed and accuracy you ask for."""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import shutil
import signal
import sys
import time
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.support.wait import WebDriverWait
from urllib3.exceptions import HTTPError

SITE = "https://10fastfingers.com"
# Everything else is out of reach for the browser: ads and trackers, but also the counters of
# visitors and tests taken, which should count people.
ALLOWED_HOSTS = ("10fastfingers.com",)

INPUT = '[data-testid="Typing-box-input"]'
WORDS = '[data-testid="word-box-words"]'
RESULT = '[data-testid="typing-test-result-root"]'

LOAD_TIMEOUT = 30
SETTLE_TIME = 1.5
TEST_TIMEOUT = 180  # the test takes 60 seconds
MAX_WPM = 400  # the test ends its count after 2000 characters
KEYBOARD = ("qwertyuiop", "asdfghjkl", "zxcvbnm")


class PlayError(Exception):
    """Something the user should read."""


class Stopped(KeyboardInterrupt):
    """Asked to end by a signal other than Ctrl-C."""

    def __init__(self, signum: int):
        self.signum = signum


@dataclass
class Score:
    wpm: int
    accuracy: int
    right: int  # keystrokes
    wrong: int


# --- what to type -----------------------------------------------------------


class Typist:
    """Decides which words to get wrong.

    One wrong letter costs the whole word and the space after it, so accuracy is a budget of
    keystrokes that is spent a word at a time.
    """

    def __init__(self, accuracy: float):
        self.error_rate = 1 - accuracy
        self.total = self.wrong = 0

    def type(self, word: str) -> str:
        cost = len(word)
        self.total += cost
        letters = [i for i, char in enumerate(word) if char.isalpha()]
        if letters and self.wrong + cost / 2 < self.error_rate * self.total:
            self.wrong += cost
            at = letters[(len(letters) - 1) // 2]
            return word[:at] + neighbour(word[at]) + word[at + 1 :]
        return word


def neighbour(letter: str) -> str:
    """A key next to the right one."""
    for row in KEYBOARD:
        if (i := row.find(letter.lower())) >= 0:
            return row[i - 1] if i else row[1]
    return "x"


class Words:
    """The endless text of the test, of which the page shows only the next few lines."""

    def __init__(self) -> None:
        self.ahead = ""

    def see(self, shown: str) -> None:
        """Take in what the page shows now: some typed words, then those still to come."""
        start = shown.find(self.ahead)
        if start < 0:
            raise PlayError("lost the place in the text, the page shows other words than before")
        self.ahead = shown[start:]

    def next(self) -> str:
        """The next word with the space after it."""
        word = re.match(r"\S+\s*|\s+", self.ahead)
        if not word:
            raise PlayError("the page ran out of words")
        self.ahead = self.ahead[word.end() :]
        return word[0]


# --- the page ---------------------------------------------------------------


class Page:
    def __init__(self, driver: webdriver.Chrome, url: str):
        self.driver = driver
        try:
            driver.get(url)
            WebDriverWait(driver, LOAD_TIMEOUT).until(
                lambda d: self.words() and d.find_elements("css selector", INPUT)
            )
        except TimeoutException as e:
            raise PlayError(
                f"no typing test at {url} (page title: {driver.title!r}). "
                "The site may be down, may have changed or may be asking for a captcha"
            ) from e
        except WebDriverException as e:
            if "net::" in (e.msg or ""):
                raise PlayError(f"cannot load {url}: {reason(e)}") from e
            raise
        if urlsplit(driver.current_url).path != urlsplit(url).path:
            raise PlayError(
                f"the site went to {driver.current_url} instead of {url}. Is the language right? "
                "Use its English name as in the site's addresses, e.g. spanish or simplified-chinese"
            )

    def words(self) -> str | None:
        """The text on show, or None once the test is over."""
        return self._text(WORDS, "textContent")

    def press(self, keys: str, pauses: list[float]) -> None:
        """Wait ``pauses[i]`` seconds, then press ``keys[i]``; all in one message to the browser."""
        actions = webdriver.ActionChains(self.driver, duration=0)
        for key, pause in zip(keys, pauses, strict=True):
            if pause > 0:
                actions.pause(pause)
            actions.send_keys(key)
        actions.perform()

    def score(self) -> Score:
        """Read the result once its numbers have stopped counting up."""
        before, deadline = None, time.monotonic() + LOAD_TIMEOUT
        while time.monotonic() < deadline:
            text = self._text(RESULT, "innerText")
            if text and text == before:
                return read_score(text)
            before = text
            time.sleep(SETTLE_TIME)
        raise PlayError("the test ended, but the page shows no result")

    def _text(self, selector: str, kind: str) -> str | None:
        return self.driver.execute_script(
            "return document.querySelector(arguments[0])?.[arguments[1]] ?? null", selector, kind
        )


def read_score(text: str) -> Score:
    found = re.search(
        r"WORDS PER MINUTE\s+(\d+).*?ACCURACY\s+(\d+)\s*%.*?RAW\s+\d+\s+(\d+)\s+(\d+)", text, re.S
    )
    if not found:
        raise PlayError(f"cannot read the result: {text[:200]!r}")
    return Score(*map(int, found.groups()))


@contextlib.contextmanager
def browser(headless: bool) -> Iterator[webdriver.Chrome]:
    """Chrome for the length of the block. Nothing is left running, however the block ends."""
    os.environ.setdefault("SE_AVOID_STATS", "true")  # Selenium reports usage by default
    options = webdriver.ChromeOptions()
    # The site picks its own language from this, and its result is read in English.
    options.add_experimental_option("prefs", {"intl.accept_languages": "en-US,en"})
    options.add_argument("--window-size=1280,900")
    excluded = "".join(f" , EXCLUDE {host}" for host in ALLOWED_HOSTS)
    options.add_argument(f"--host-resolver-rules=MAP * ~NOTFOUND{excluded}")
    if headless:
        options.add_argument("--headless=new")
    # In its own session the driver does not get our Ctrl-C, and shares a process group with Chrome only.
    service = webdriver.ChromeService(popen_kw={"start_new_session": True})
    driver = None
    try:
        try:
            driver = webdriver.Chrome(options=options, service=service)
        except WebDriverException as e:
            hint = "" if headless else ". On a machine without a screen, add --headless"
            raise PlayError(f"cannot start Chrome: {reason(e)}{hint}") from e
        yield driver
    finally:
        with contextlib.suppress(WebDriverException, HTTPError):
            if driver:
                driver.quit()
        process = getattr(service, "process", None)  # not there when the driver was never started
        if process and hasattr(os, "killpg"):
            with contextlib.suppress(OSError):  # usually all gone already
                os.killpg(process.pid, signal.SIGKILL)


def reason(error: WebDriverException) -> str:
    """The first sentence; the rest is about driver logs and documentation."""
    return re.split(r"\.? *(?:\n|Examine |; For )", error.msg or "unknown reason")[0]


# --- playing ----------------------------------------------------------------


def play(page: Page, wpm: float, accuracy: float) -> Iterator[tuple[float, str]]:
    """Type until the test is over. Yields the seconds since the start and each word typed."""
    # Only correct words count towards the score, so type faster to make up for the wrong ones.
    gap = 12 / (wpm / accuracy)  # a "word" is five keystrokes: 60 s / 5 = 12
    words, typist = Words(), Typist(accuracy)
    start = due = None
    while (shown := page.words()) is not None:
        words.see(shown)
        keys = rest = typist.type(words.next())
        if start is None:
            page.press(keys[0], [0])  # starts the clock of the site, so ours starts now too
            start = time.monotonic()
            due, rest = start + gap, keys[1:]
        if time.monotonic() - start > TEST_TIMEOUT:
            raise PlayError(f"the test did not end after {TEST_TIMEOUT} seconds")
        # Every key has its moment, counted from the start, so that delays do not add up.
        clock = time.monotonic()
        pauses = []
        for _ in rest:
            pauses.append(max(0.0, due - clock))
            clock = max(clock, due)
            due += gap
        page.press(rest, pauses)
        yield time.monotonic() - start, keys


def test_url(language: str, advanced: bool) -> str:
    path = "" if language == "english" else f"/{language}"
    return f"{SITE}/typing-test{path}{'#advanced' if advanced else ''}"


def fit(text: str, columns: int) -> str:
    """The end of ``text`` that fits; Chinese, Japanese and Korean characters take two columns."""
    for i in range(len(text), 0, -1):
        columns -= 1 + (unicodedata.east_asian_width(text[i - 1]) in "WF")
        if columns < 0:
            return text[i:]
    return text


def number(low: float, high: float):
    def parse(value: str) -> float:
        try:
            result = float(value)
        except ValueError:
            result = float("nan")
        if not low <= result <= high:
            raise argparse.ArgumentTypeError(f"{value!r} is not a number from {low} to {high}")
        return result

    return parse


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pyfastfingers", description=__doc__)
    p.add_argument(
        "--wpm",
        type=number(1, MAX_WPM),
        default=80,
        help=f"words per minute to score, up to {MAX_WPM} (default: 80)",
    )
    p.add_argument("--accuracy", type=number(10, 100), default=100, help="percent to score (default: 100)")
    p.add_argument(
        "--language", default="english", help="as in the site's addresses, e.g. spanish or simplified-chinese"
    )
    p.add_argument("--advanced", action="store_true", help="the test with the 1000 most common words")
    p.add_argument("--headless", action="store_true", help="do not show the browser")
    p.add_argument("--screenshot", type=Path, metavar="FILE", help="save the result page as a PNG")
    p.add_argument("--version", action="version", version=f"%(prog)s {version('pyfastfingers')}")
    args = p.parse_args(argv)
    limit = MAX_WPM * args.accuracy / 100
    if args.wpm > limit:
        # Wrong words use up the text as well.
        p.error(f"the site's text is too short for that: at {args.accuracy:g}% it allows {limit:g} wpm")
    if args.screenshot:
        if args.screenshot.suffix.lower() != ".png":
            p.error("the screenshot is a PNG, so FILE must end in .png")
        if args.screenshot.is_dir() or not os.access(args.screenshot.absolute().parent, os.W_OK):
            p.error(f"cannot write {args.screenshot}")
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), raise_stopped)
    try:
        return run(args)
    except PlayError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except WebDriverException as e:
        print(f"error: lost the browser: {reason(e)}", file=sys.stderr)
        return 1
    except HTTPError:
        print("error: lost the browser: its driver is gone", file=sys.stderr)
        return 1
    except Stopped as e:
        return 128 + e.signum
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


def raise_stopped(signum: int, frame: object) -> None:
    raise Stopped(signum)


def run(args: argparse.Namespace) -> int:
    live = sys.stderr.isatty()
    with browser(args.headless) as driver:
        page = Page(driver, test_url(args.language.strip().lower(), args.advanced))
        typed = ""
        for seconds, keys in play(page, args.wpm, args.accuracy / 100):
            if live:
                typed = (typed + keys)[-60:]
                tail = fit(typed, min(60, shutil.get_terminal_size().columns - 9))
                print(f"\r\033[K{seconds:4.0f} s  {tail}", end="", file=sys.stderr, flush=True)
        if live:
            print("\r\033[K", end="", file=sys.stderr)
        score = page.score()
        keystrokes = f"{score.right} keystrokes right, {score.wrong} wrong"
        print(f"asked   {args.wpm:4g} wpm  {args.accuracy:3g}%")
        print(f"scored  {score.wpm:4} wpm  {score.accuracy:3}%  ({keystrokes})", flush=True)
        if args.screenshot and not driver.save_screenshot(str(args.screenshot)):
            raise PlayError(f"cannot write {args.screenshot}")
        if not args.headless and sys.stdin.isatty():
            with contextlib.suppress(EOFError, KeyboardInterrupt):
                input("Press Enter to close the browser. ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
