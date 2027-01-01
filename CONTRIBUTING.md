# Contributing

The most useful thing is a good report: a run that went wrong, and the smallest program that does it again. Ideas and questions go to
[Discussions](https://github.com/SaladDay/teem/discussions).

## Before you write code

Fix a bug that has an issue, or ask in the issue first. A pull request nobody has agreed to is usually closed, however good the code is.

New features have a hard time here. Teem gives you operations to compose; it does not contain ways of working (votes, reviews, roles,
debates). If you can write it with the public names, it belongs into your program, into `examples/`, or into a package of your own that
contains a `Shared`. If you cannot, open an issue that says what is missing: that is a feature we want.

Write with any tool you like, an agent included. You answer for the result: you have read every line, you have seen the test fail without
your change, and you answer review questions yourself, in your own words. Nothing is opened here by a program on its own. We close what
breaks this without discussing it.

## Working on it

```bash
uv sync
uv run pytest -n 4                   # a pretend model, costs nothing. Without OpenCode 2.7 only the engine is tested, without node not the page
uv run ruff check && uv run ty check
```

[DESIGN.md](DESIGN.md) says how it works inside; keep it true. `TEEM_OPENCODE=/path/to/opencode` picks another OpenCode.

- One change per pull request. A bug fix comes with one test that fails without it.
- Less code is better than more. A new dependency needs a very good reason.
- What users notice gets a line under "Unreleased" in [CHANGELOG.md](CHANGELOG.md).

## Releasing

For maintainers. `uv version 0.2.0`, name the top section of the changelog after the version and the date, commit, then
`git tag v0.2.0 && git push origin v0.2.0`. `.github/workflows/release.yml` does the rest after somebody approves it.
