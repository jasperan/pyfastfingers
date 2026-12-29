# pyfastfingers

Plays the [10fastfingers.com](https://10fastfingers.com/typing-test) typing test in Chrome, at the speed and accuracy you
ask for, and shows what the site made of it.

![The browser types the words of the test, gets one wrong on purpose, and the site scores 121 wpm at 94%](docs/demo.gif)

```console
$ pyfastfingers --wpm 120 --accuracy 94
asked    120 wpm   94%
scored   121 wpm   94%  (605 keystrokes right, 40 wrong)
```

It is a small, readable example of driving a live web page with [Selenium](https://www.selenium.dev) against the clock.

## Install

With [uv](https://docs.astral.sh/uv/):

```sh
uv tool install git+https://github.com/jasperan/pyfastfingers
```

Or `pip install git+https://github.com/jasperan/pyfastfingers`. Python 3.10 or later. Selenium finds your Chrome and
downloads the matching driver on the first run; if there is no Chrome it downloads one.

## Use

```sh
pyfastfingers                                        # 80 wpm, no mistakes
pyfastfingers --wpm 120 --accuracy 94
pyfastfingers --language spanish --advanced          # the 1000 most common Spanish words
pyfastfingers --headless --screenshot result.png     # no window, keep the result page
```

The test takes a minute. In a terminal, the visible browser stays open until you press Enter.

<details><summary>Languages</summary>

albanian, arabic, armenian, azerbaijani, bengali, bulgarian, catalan, croatian, czech, danish, dutch, english, esperanto,
estonian, filipino, finnish, french, galician, georgian, german, greek, hebrew, hindi, hungarian, icelandic, indonesian,
italian, japanese, korean, kurdish, latvian, lithuanian, macedonian, malagasy, malayalam, malaysian, norwegian, pashto,
persian, polish, portuguese, romanian, russian, serbian, simplified-chinese, slovak, slovenian, spanish, swedish, thai,
traditional-chinese, turkish, ukrainian, urdu, vietnamese

These are the names in the addresses of the site, as in `https://10fastfingers.com/typing-test/spanish`.

</details>

## How close it gets

Single runs in headless Chrome 159 on a Linux server:

| Asked | Scored | Test |
|---|---|---|
| 100 wpm, 100% | 102 wpm, 100% | Japanese |
| 120 wpm, 94% | 121 wpm, 94% | English |
| 400 wpm, 100% | 399 wpm, 100% | Russian |

400 wpm is the most you can ask for. The site stops counting after about 2000 characters, however fast they come, and words
typed wrong use them up too: at 90% accuracy the limit is 360 wpm.

## How it works

- **Speed.** Every key has its own due time, counted from the first key, so a slow moment is caught up instead of adding up.
  A word goes to the browser as one message with the pauses in it.
- **Accuracy.** On this site one wrong letter costs the whole word and the space after it. The program spends its mistakes a word
  at a time, by hitting a neighbouring key, and types faster to make up for the words that will not count.
- **Text.** The page shows a few lines of an endless text. The program reads them before every word and finds its place by the
  words themselves, not by the page's styling, whose names change.

All of it is in [`pyfastfingers.py`](pyfastfingers.py).

## What it does not do

It plays as a guest, whose results the site does not save or rank. The browser can reach 10fastfingers.com and nothing else, so
a run loads no ads and does not reach the site's own counters of people online and tests taken. For the same reason it does not
work through a proxy. It does not hide that Chrome is automated.

The 2019 version could also log in, join competitions and multiplayer races, and play in a loop. Those are gone on purpose: they
put a program's scores in front of people who typed theirs. Remove `FINGERS_EMAIL` and `FINGERS_PASSWORD` from your
environment, nothing reads them any more.

The site can change at any time. If it does, the program says what it could not find.

## Development

```sh
uv sync
uv run pytest        # needs Chrome; plays against a local stand-in, never the real site
uv run ruff check .
```

## License

[MIT](LICENSE)
