import signal

import pytest

signal.signal(signal.SIGINT, signal.default_int_handler)  # a script ignores it for what it starts with `&`, and children inherit that


@pytest.fixture(autouse=True)
def user(tmp_path, monkeypatch):
    "An invented user, so that nothing of the real one is read."
    home = tmp_path / "user"
    (home / ".config/opencode").mkdir(parents=True)
    (home / ".local/share/opencode").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENCODE_DISABLE_MODELS_FETCH", "1")
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(k, "http://127.0.0.1:1")  # a dead one: nothing leaves this machine, and what is on it must be reached without
    for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "OPENCODE_CONFIG", "NO_PROXY", "no_proxy", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    return home
