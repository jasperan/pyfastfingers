"""Plays the 10fastfingers.com typing test at the speed and accuracy you ask for."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.support.wait import WebDriverWait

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
KEYBOARD = ("qwertyuiop", "asdfghjkl", "zxcvbnm")


class PlayError(Exception):
    """Something the user should read."""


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
        if self.wrong + cost / 2 < self.error_rate * self.total and word[0].isalpha():
            self.wrong += cost
            middle = (len(word.rstrip()) - 1) // 2
            return word[:middle] + neighbour(word[middle]) + word[middle + 1 :]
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
            self.input = WebDriverWait(driver, LOAD_TIMEOUT).until(
                lambda d: self.words() and d.find_element("css selector", INPUT)
            )
        except TimeoutException as e:
            raise PlayError(
                f"no typing test at {url} (page title: {driver.title!r}). "
                "The site may be down, may have changed or may be asking for a captcha"
            ) from e

        if urlsplit(driver.current_url).path != urlsplit(url).path:
            raise PlayError(f"the site has no typing test at {url}, check the language")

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


def open_browser(headless: bool) -> webdriver.Chrome:
    os.environ.setdefault("SE_AVOID_STATS", "true")  # Selenium reports usage by default
    options = webdriver.ChromeOptions()
    options.add_argument("--lang=en")
    options.add_argument("--window-size=1280,900")
    excluded = "".join(f" , EXCLUDE {host}" for host in ALLOWED_HOSTS)
    options.add_argument(f"--host-resolver-rules=MAP * ~NOTFOUND{excluded}")
    if headless:
        options.add_argument("--headless=new")
    try:
        return webdriver.Chrome(options=options)
    except WebDriverException as e:
        hint = "" if headless else ". On a machine without a screen, add --headless"
        raise PlayError(f"cannot start Chrome: {reason(e)}{hint}") from e


def reason(error: WebDriverException) -> str:
    """The first sentence; the rest is about driver logs and documentation."""
    return re.split(r"\.? *(?:\n|Examine |; For )", error.msg or "unknown reason")[0]


# --- playing ----------------------------------------------------------------


def play(page: Page, wpm: float, accuracy: float) -> Iterator[tuple[float, str]]:
    """Type until the test is over. Yields the seconds since the start and each word typed."""
    # Only correct words count towards the score, so type faster to make up for the wrong ones.
    gap = 12 / (wpm / accuracy)  # a "word" is five keystrokes: 60 s / 5 = 12
    words, typist = Words(), Typist(accuracy)
    start = due = time.monotonic()
    while (shown := page.words()) is not None:
        if time.monotonic() - start > TEST_TIMEOUT:
            raise PlayError(f"the test did not end after {TEST_TIMEOUT} seconds")
        words.see(shown)
        keys = typist.type(words.next())
        # Every key has its moment, counted from the start, so that delays do not add up.
        clock = time.monotonic()
        pauses = []
        for _ in keys:
            pauses.append(max(0.0, due - clock))
            clock = max(clock, due)
            due += gap
        page.press(keys, pauses)
        yield time.monotonic() - start, keys


def test_url(language: str, advanced: bool) -> str:
    path = "" if language == "english" else f"/{language}"
    return f"{SITE}/typing-test{path}{'#advanced' if advanced else ''}"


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
    p.add_argument("--wpm", type=number(1, 1000), default=80, help="words per minute to score (default: 80)")
    p.add_argument("--accuracy", type=number(10, 100), default=100, help="percent to score (default: 100)")
    p.add_argument("--language", default="english", help="as in the site's address, e.g. spanish")
    p.add_argument("--advanced", action="store_true", help="the test with the 1000 most common words")
    p.add_argument("--headless", action="store_true", help="do not show the browser")
    p.add_argument("--screenshot", type=Path, metavar="FILE", help="save the result page as a PNG")
    p.add_argument("--version", action="version", version=f"%(prog)s {version('pyfastfingers')}")
    args = p.parse_args(argv)
    try:
        return run(args)
    except PlayError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except WebDriverException as e:
        print(f"error: lost the browser: {reason(e)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


def run(args: argparse.Namespace) -> int:
    live = sys.stderr.isatty()
    driver = open_browser(args.headless)
    try:
        page = Page(driver, test_url(args.language.lower(), args.advanced))
        tail = ""
        for seconds, keys in play(page, args.wpm, args.accuracy / 100):
            if live:
                tail = (tail + keys)[-min(50, max(1, shutil.get_terminal_size().columns - 10)) :]
                print(f"\r\033[K{seconds:4.0f} s  {tail}", end="", file=sys.stderr, flush=True)
        if live:
            print("\r\033[K", end="", file=sys.stderr)
        score = page.score()
        keystrokes = f"{score.right} keystrokes right, {score.wrong} wrong"
        print(f"asked   {args.wpm:4g} wpm  {args.accuracy:3g}%")
        print(f"scored  {score.wpm:4} wpm  {score.accuracy:3}%  ({keystrokes})")
        if args.screenshot:
            driver.save_screenshot(str(args.screenshot))
        if not args.headless and sys.stdin.isatty():
            input("Press Enter to close the browser. ")
    finally:
        driver.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
