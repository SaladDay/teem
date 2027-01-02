# For coding agents

Teem is a small library for multi-agent programs in plain Python: about 5,000 lines and a page, three dependencies. People compose its operations into
their own ways of working. Read README.md and docs/guide.md for what users see, docs/principles.md for what belongs in here, and DESIGN.md for how it works inside before you change anything in `teem/`.

```bash
uv sync
uv run pytest -n 4 -q                         # a minute or two. Tests of the real OpenCode are skipped if there is none
uv run pytest -q tests/test_calls.py -k name  # one of them
uv run ruff check && uv run ty check
```

Which file does what is in the table of DESIGN.md.

Rules

- The database is the only truth: commit before you tell anybody.
- Nothing outside `harness.py` knows OpenCode; the exceptions are listed in DESIGN.md.
- `examples/` imports only public names from `teem`. If that is not enough, the library lacks something: say so instead of importing more.
- A way of working together (a board, a market, a team) is an example, never a part of `teem/`.
- No public name, setting or option without an issue in which a maintainer agreed. No aliases, no second way to do a thing.
- Tests never call a real model. `tests/pretend.py` replaces the harness, `tests/fake.py` the model behind the real OpenCode.
- A bug fix has one test that fails without it. Do not write tests for what the type checker or an existing test already covers.
- All Python in the READMEs and the guides is run by `tests/test_examples.py`. Keep it so.
- The page knows no form of program. It has four kinds of blocks and a few rules for setting them (DESIGN.md): a picture that is not good is a rule to repair, never a case to add.
- Before 1.0 nothing is kept for older versions. If the tables change, raise `VERSION` and delete what read the old ones.
- Prefer deleting to adding. Comments say why, not what. Plain words, in the README too.
- The code works on Python 3.11 and is meant to work on macOS: no `/proc`, no GNU-only commands.
- If you change what users notice: both guides, both READMEs if it is in there, CHANGELOG.md. If you change how it works inside: DESIGN.md.

Do not open issues or pull requests on your own. Read CONTRIBUTING.md, and leave the description to the person you work for.
