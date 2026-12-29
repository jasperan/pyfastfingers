import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import pyfastfingers as pf

HERE = Path(__file__).parent


# --- against a local page, in a real browser --------------------------------


class QuietHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/klingon":
            self.send_response(302)
            self.send_header("Location", "/typing_test.html")
            self.end_headers()
        else:
            super().do_GET()

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=HERE))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def local(site, monkeypatch):
    """The command, pointed at the stand-in."""
    monkeypatch.setattr(pf, "ALLOWED_HOSTS", ("127.0.0.1",))
    monkeypatch.setattr(pf, "test_url", lambda language, advanced: f"{site}/typing_test.html?seconds=6")


@pytest.mark.parametrize(("wpm", "accuracy"), [(60, 100), (200, 100), (150, 80)])
def test_scores_what_was_asked(local, capsys, wpm, accuracy):
    assert pf.main(["--headless", "--wpm", str(wpm), "--accuracy", str(accuracy)]) == 0
    scored = capsys.readouterr().out.splitlines()[1].split()
    # A test of 6 seconds is short: one word more or less is 10 wpm.
    assert int(scored[1]) == pytest.approx(wpm, abs=20)
    assert int(scored[3].rstrip("%")) == pytest.approx(accuracy, abs=6)


def test_screenshot(local, tmp_path):
    shot = tmp_path / "result.png"
    assert pf.main(["--headless", "--screenshot", str(shot)]) == 0
    assert shot.read_bytes().startswith(b"\x89PNG")


def test_page_without_a_typing_test(site, monkeypatch, capsys):
    monkeypatch.setattr(pf, "ALLOWED_HOSTS", ("127.0.0.1",))
    monkeypatch.setattr(pf, "LOAD_TIMEOUT", 1)
    monkeypatch.setattr(pf, "test_url", lambda *a: f"{site}/nothing.html")
    assert pf.main(["--headless"]) == 1
    assert "no typing test at" in capsys.readouterr().err


def test_unknown_language(site, monkeypatch, capsys):
    # The site answers an unknown language with the English test.
    monkeypatch.setattr(pf, "ALLOWED_HOSTS", ("127.0.0.1",))
    monkeypatch.setattr(pf, "test_url", lambda *a: f"{site}/klingon")
    assert pf.main(["--headless"]) == 1
    assert "check the language" in capsys.readouterr().err


def test_browser_reaches_only_the_allowed_hosts(site):
    driver = pf.open_browser(headless=True)
    try:
        with pytest.raises(pf.WebDriverException, match="ERR_NAME_NOT_RESOLVED"):
            driver.get(site.replace("127.0.0.1", "localhost"))
    finally:
        driver.quit()


def test_browser_that_does_not_start(monkeypatch, capsys):
    def fail(options):
        raise pf.WebDriverException(
            "session not created: Chrome instance exited. Examine ChromeDriver log; For x"
        )

    monkeypatch.setattr(pf.webdriver, "Chrome", fail)
    assert pf.main([]) == 1
    message = capsys.readouterr().err
    assert message == (
        "error: cannot start Chrome: session not created: Chrome instance exited. "
        "On a machine without a screen, add --headless\n"
    )


# --- without a browser ------------------------------------------------------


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


@pytest.mark.parametrize("args", [["--wpm", "0"], ["--wpm", "nan"], ["--wpm", "fast"], ["--accuracy", "101"]])
def test_bad_numbers(args, capsys):
    with pytest.raises(SystemExit) as e:
        pf.main(args)
    assert e.value.code == 2
    assert "is not a number from" in capsys.readouterr().err
