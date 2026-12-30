"""Ship the desktop transport as owned helper resources, never arbitrary paths."""
import io
import json
from pathlib import Path

from types import SimpleNamespace

import pytest

import core


def piped(value):
    """Standard input as the installer reads it: UTF-8 bytes, whatever the text encoding of the session is."""
    return SimpleNamespace(buffer=io.BytesIO(json.dumps(value, ensure_ascii=False).encode("utf-8")))


def test_ssh_install_ships_stream_helper_with_transport(tmp_path, monkeypatch):
    names = ("remote.py", "desktop_remote.py", "desktop_stream.py")
    for name in names:
        (tmp_path / name).write_text("# synthetic " + name, encoding="utf-8")
    monkeypatch.setattr(core, "RESOURCE_DIR", tmp_path)
    client = core.SSH({"host": "synthetic-host"})
    calls = []
    revision = core.helper_revision()
    monkeypatch.setattr(core, "HELPER_STATE", {})
    monkeypatch.setattr(client, "run", lambda command, payload, timeout=30: calls.append(payload) or {"ok": True, "revision": revision})
    monkeypatch.setattr(client, "action", lambda action, **kwargs: {"action": action, **kwargs})
    installed = client.install()
    assert installed["action"] == "setup" and installed["helper_revision"] == revision
    assert set(calls[0]["sources"]) == set(names) and calls[0]["revision"] == revision
    assert calls[0]["sources"]["desktop_stream.py"] == "# synthetic desktop_stream.py"


def test_bootstrap_writes_only_named_helpers(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    files = {name: "# synthetic " + name for name in ("remote.py", "desktop_remote.py", "desktop_stream.py")}
    monkeypatch.setattr("sys.stdin", piped({"sources": files}))
    exec(core.BOOTSTRAP, {})
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] and answer["revision"] == core.helper_revision(files)
    directory = tmp_path / ".local/share/claude-bridge"
    assert {p.name for p in directory.iterdir()} == set(files) | {"desktop.lock"}, "Only the helpers and the helper's own lock"
    assert all((directory / name).read_text(encoding="utf-8") == value for name, value in files.items())
    monkeypatch.setattr("sys.stdin", piped({"sources": {"../outside.py": "untrusted"}}))
    with pytest.raises(ValueError, match="invalid helper"):
        exec(core.BOOTSTRAP, {})
    assert not (directory.parent / "outside.py").exists()
