import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import pyfastfingers as pf

STAND_IN = (Path(__file__).parent / "typing_test.html").read_bytes()


# --- against a local page, in a real browser --------------------------------


class Site(BaseHTTPRequestHandler):
    """The addresses of the real site, all answered with the stand-in."""

    def do_GET(self):
        if self.path == "/typing-test/klingon":  # an unknown language gets the English test
            self.send_response(302)
            self.send_header("Location", "/typing-test")
            self.end_headers()
            return
        found = self.path in ("/typing-test", "/typing-test/spanish")
        self.send_response(200 if found else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(STAND_IN if found else b"<title>Oops</title>")

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def site(server, monkeypatch):
    monkeypatch.setattr(pf, "SITE", server)
    monkeypatch.setattr(pf, "ALLOWED_HOSTS", ("127.0.0.1",))
    return server


@pytest.mark.parametrize(("wpm", "accuracy"), [(60, 100), (200, 100), (150, 80)])
def test_scores_what_was_asked(site, monkeypatch, capsys, wpm, accuracy):
    monkeypatch.setenv("LANGUAGE", "de")  # must not turn the site German
    assert pf.main(["--headless", "--wpm", str(wpm), "--accuracy", str(accuracy)]) == 0
    scored = capsys.readouterr().out.splitlines()[1].split()
    # A test of 6 seconds is short: one word more or less is 10 wpm.
    assert int(scored[1]) == pytest.approx(wpm, abs=20)
    assert int(scored[3].rstrip("%")) == pytest.approx(accuracy, abs=6)


def test_language_mode_and_screenshot(site, monkeypatch, tmp_path):
    typed = []
    press = pf.Page.press
    monkeypatch.setattr(pf.Page, "press", lambda *a: (typed.append(a[1]), press(*a)))
    shot = tmp_path / "result.png"
    assert pf.main(["--headless", "--language", " Spanish", "--advanced", "--screenshot", str(shot)]) == 0
    assert "".join(typed).startswith("government ")
    assert shot.read_bytes().startswith(b"\x89PNG")


def test_unknown_language(site, capsys):
    assert pf.main(["--headless", "--language", "klingon"]) == 1
    assert "Is the language right?" in capsys.readouterr().err


def test_page_without_a_typing_test(site, monkeypatch, capsys):
    monkeypatch.setattr(pf, "LOAD_TIMEOUT", 1)
    assert pf.main(["--headless", "--language", "nothing"]) == 1
    assert "no typing test at" in capsys.readouterr().err


def test_other_hosts_are_out_of_reach(site, monkeypatch, capsys):
    monkeypatch.setattr(pf, "SITE", site.replace("127.0.0.1", "localhost"))
    assert pf.main(["--headless"]) == 1
    assert "cannot load http://localhost" in (message := capsys.readouterr().err)
    assert "ERR_NAME_NOT_RESOLVED" in message


def descendants(session: int) -> list[str]:
    lines = subprocess.run(["ps", "-eo", "sid,stat,comm"], capture_output=True, text=True).stdout.splitlines()
    return [x for x in lines if x.split()[0] == str(session) and not x.split()[1].startswith("Z")]


def gone(session: int) -> bool:
    deadline = time.monotonic() + 10
    while descendants(session) and time.monotonic() < deadline:
        time.sleep(0.1)
    return not descendants(session)


@pytest.mark.skipif(sys.platform != "linux", reason="looks at processes with ps")
@pytest.mark.parametrize(
    ("moment", "signum", "code"),
    [("starting", signal.SIGINT, 130), ("typing", signal.SIGINT, 130), ("typing", signal.SIGTERM, 143)],
)
def test_no_browser_is_left_behind(site, moment, signum, code):
    program = f"""
import os, sys, pyfastfingers as pf
pf.SITE, pf.ALLOWED_HOSTS = {site!r}, ("127.0.0.1",)
start = pf.webdriver.ChromeService.start
def report(self):
    start(self)
    print(self.process.pid, flush=True)
pf.webdriver.ChromeService.start = report
press = pf.Page.press
pf.Page.press = lambda *a: (print("typing", flush=True), press(*a))
sys.exit(pf.main(["--headless"]))
"""
    run = subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE, text=True)
    driver = int(run.stdout.readline())
    if moment == "typing":
        assert run.stdout.readline() == "typing\n"
    else:
        deadline = time.monotonic() + 60
        while len(descendants(driver)) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    os.kill(run.pid, signum)
    assert run.wait(60) == code
    run.stdout.close()
    assert gone(driver)


@pytest.mark.skipif(sys.platform != "linux", reason="looks at processes with ps")
def test_driver_that_dies(site, monkeypatch, capsys):
    drivers = []
    start = pf.webdriver.ChromeService.start
    monkeypatch.setattr(
        pf.webdriver.ChromeService, "start", lambda self: (start(self), drivers.append(self.process.pid))
    )
    press = pf.Page.press

    def die(*args):
        os.kill(drivers[0], signal.SIGKILL)
        press(*args)

    monkeypatch.setattr(pf.Page, "press", die)
    assert pf.main(["--headless"]) == 1
    assert "lost the browser" in capsys.readouterr().err
    assert gone(drivers[0])


# --- without a browser ------------------------------------------------------


def test_browser_that_does_not_start(monkeypatch, capsys):
    def fail(**kwargs):
        raise pf.WebDriverException(
            "session not created: Chrome instance exited. Examine ChromeDriver log; For x"
        )

    monkeypatch.setattr(pf.webdriver, "Chrome", fail)
    assert pf.main([]) == 1
    assert capsys.readouterr().err == (
        "error: cannot start Chrome: session not created: Chrome instance exited. "
        "On a machine without a screen, add --headless\n"
    )


class SlowPage:
    """A page on a fake clock whose first key takes two seconds and whose tenth word takes three."""

    def __init__(self, monkeypatch, length):
        self.now, self.length, self.pressed, self.presses = 0.0, length, [], 0
        monkeypatch.setattr(pf.time, "monotonic", lambda: self.now)

    def words(self):
        return "word " * 9 if self.now < self.length else None

    def press(self, keys, pauses):
        self.presses += 1
        self.now += {1: 2, 10: 3}.get(self.presses, 0)
        for _, pause in zip(keys, pauses, strict=True):
            self.now += pause
            self.pressed.append(self.now)


def test_keys_keep_to_the_clock(monkeypatch):
    page = SlowPage(monkeypatch, length=62)
    list(pf.play(page, wpm=60, accuracy=1))
    first = page.pressed[0]
    assert page.pressed[1] - first == pytest.approx(0.2)  # the slow start is not made up for
    assert len(page.pressed) == pytest.approx(300, abs=5)  # the slow word is


def test_endless_test_is_given_up(monkeypatch):
    with pytest.raises(pf.PlayError, match="did not end"):
        list(pf.play(SlowPage(monkeypatch, length=1e9), wpm=60, accuracy=1))


def test_addresses():
    assert pf.test_url("english", False) == "https://10fastfingers.com/typing-test"
    assert pf.test_url("spanish", True) == "https://10fastfingers.com/typing-test/spanish#advanced"


@pytest.mark.parametrize("accuracy", [1, 0.99, 0.94, 0.8, 0.5])
def test_accuracy_is_kept_word_by_word(accuracy):
    typist = pf.Typist(accuracy)
    right = total = 0
    for word in ["the ", "of ", "government ", "a ", "people "] * 60:
        typed = typist.type(word)
        assert len(typed) == len(word) and typed[-1] == " "
        total += len(word)
        right += len(word) if typed == word else 0
    assert right / total == pytest.approx(accuracy, abs=0.02)


def test_words_that_start_with_punctuation_can_be_wrong_too():
    typist = pf.Typist(0.5)
    assert any(typist.type(word) != word for word in ["¿qué ", "¡no "])
    assert pf.Typist(0.5).type("1984 ") == "1984 "


def test_fit_counts_columns():
    assert pf.fit("one two", 3) == "two"
    assert pf.fit("歴史 番組", 5) == " 番組"
    assert pf.fit("ab", 5) == "ab"


@pytest.mark.parametrize(("letter", "key"), [("a", "s"), ("p", "o"), ("Q", "w"), ("ñ", "x"), ("я", "x")])
def test_neighbour(letter, key):
    assert pf.neighbour(letter) == key


def test_words_follow_the_moving_window():
    words = pf.Words()
    words.see("one two three four ")
    assert [words.next(), words.next()] == ["one ", "two "]
    words.see("two three four five six ")
    assert [words.next() for _ in range(4)] == ["three ", "four ", "five ", "six "]


def test_words_notice_a_different_text():
    words = pf.Words()
    words.see("one two three ")
    with pytest.raises(pf.PlayError, match="lost the place"):
        words.see("something else ")


def test_unreadable_result():
    with pytest.raises(pf.PlayError, match="cannot read the result"):
        pf.read_score("WELL DONE")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--wpm", "0"], "is not a number from"),
        (["--wpm", "nan"], "is not a number from"),
        (["--wpm", "401"], "is not a number from"),
        (["--accuracy", "101"], "is not a number from"),
        (["--wpm", "390", "--accuracy", "90"], "at 90% it allows 360 wpm"),
        (["--screenshot", "x.jpg"], "must end in .png"),
        (["--screenshot", "/nowhere/x.png"], "cannot write /nowhere/x.png"),
    ],
)
def test_bad_arguments(args, message, capsys):
    with pytest.raises(SystemExit) as e:
        pf.main(args)
    assert e.value.code == 2
    assert message in capsys.readouterr().err
