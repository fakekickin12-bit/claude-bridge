"""Release regression: the program that is shipped carries the corrected Ubuntu helper, the Ubuntu installer
puts exactly that helper in place, and the phone backend in the same package carries the same one.

    python tests/release_helper_checks.py --build        build the distributable program first, then check it
    python tests/release_helper_checks.py                check an existing build in dist/ and release/

It asks the built program itself (not the source tree) which helper it carries, runs the real installer
with that program's helper files against a temporary folder standing in for the Ubuntu home, and reads the
phone backend out of the release archive. No network, no SSH, no real account or message.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import core
import release_bridge

# What the corrected helper must contain: the reply reader, Cloud sending and the current new-session layout.
REQUIRED_FUNCTIONS = {"turn_article_speaker", "current_turn_snapshot", "verified_rows", "preserved_turn_reply",
                      "cloud_conversation", "composer_shell", "footer_selectors", "selector_folder", "new_code_target",
                      "code_setup_reason", "code_approval_pending"}
REQUIRED_CONSTANTS = {"CODE_CLOUD_SESSION", "FOOTER_SELECTORS", "FOOTER_CONTROLS", "LOCAL_RUNS_ON", "PROMPT_BODY_BUTTONS",
                      "TURN_PRESERVED_REASON", "TURN_PROVISIONAL_REASON"}
OLD_READER_MESSAGE = "当前消息的归属尚未确认，请稍后刷新本轮回复。"


def run(command, **options):
    print("+", " ".join(str(part) for part in command), flush=True)
    return subprocess.run(command, check=True, **options)


def corrected(source, where):
    """The helper source is the corrected one: the new functions exist and the old reader's dead end does not."""
    tree = ast.parse(source)
    functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
    constants = {target.id for node in tree.body if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name)}
    assert REQUIRED_FUNCTIONS <= functions, (where, sorted(REQUIRED_FUNCTIONS - functions))
    assert REQUIRED_CONSTANTS <= constants, (where, sorted(REQUIRED_CONSTANTS - constants))
    assert OLD_READER_MESSAGE not in source, where + " still has the reader that stops at the first unattributed article"
    snapshot = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "new_code_target")
    assert "footer_selectors" in {call.func.id for call in ast.walk(snapshot) if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)}, where


def ask_program(executable, directory):
    """What the built program says it carries."""
    report = Path(directory) / "helper-report.json"
    run([str(executable), "--helper-revision", str(report)], timeout=300,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    answer = json.loads(report.read_text(encoding="utf-8"))
    assert answer["frozen"] is True, "The report must come from the built program, not from the source tree"
    return answer


def install_on_ubuntu(sources, revision, directory):
    """Run the real installer the way the SSH client does, against a folder standing in for the Ubuntu home."""
    home = Path(directory) / "ubuntu-home"
    home.mkdir()
    environment = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    payload = json.dumps({"sources": sources, "revision": revision}, ensure_ascii=False)
    installed = subprocess.run([sys.executable, "-c", core.BOOTSTRAP], input=payload, capture_output=True, text=True,
                               encoding="utf-8", env=environment, timeout=120)
    assert installed.returncode == 0, installed.stderr[-800:]
    answer = json.loads(installed.stdout)
    assert answer["ok"] is True, answer
    folder = home / ".local/share/claude-bridge"
    for name, text in sources.items():
        assert (folder / name).read_bytes() == text.encode("utf-8"), name + " on Ubuntu is not the program's file"
    if os.name != "nt":
        # On a POSIX machine the guard also runs: it starts the helper at this revision and refuses any other.
        probe = subprocess.run(["sh", "-c", core.helper_command(revision=revision)], input='{"action": "probe"}',
                               capture_output=True, text=True, env=environment, timeout=120)
        assert json.loads(probe.stdout)["ok"] is True, probe.stdout[-400:] + probe.stderr[-400:]
        other = subprocess.run(["sh", "-c", core.helper_command(revision="0" * 64)], input='{"action": "probe"}',
                               capture_output=True, text=True, env=environment, timeout=120)
        refused = json.loads(other.stdout)
        assert refused["ok"] is False and refused["helper"]["revision"] == revision, refused
    return answer


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build", action="store_true", help="build the distributable program (and, on Windows, the package) first")
    args = parser.parse_args(argv)
    if args.build:
        run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "ClaudeBridgePortable.spec"], cwd=ROOT)
        if os.name == "nt":
            run([sys.executable, "scripts/package_windows.py"], cwd=ROOT)
    application = ROOT / "dist" / "ClaudeBridge"
    executable = next((path for path in (application / "ClaudeBridge.exe", application / "ClaudeBridge") if path.is_file()), None)
    assert executable is not None, "No built program in dist/ClaudeBridge: run with --build"
    source_revision = core.helper_revision()
    assert source_revision == release_bridge.helper_revision(ROOT), "The release script and the program agree on the source revision"
    corrected((ROOT / "desktop_remote.py").read_text(encoding="utf-8"), "The source tree")

    with tempfile.TemporaryDirectory(prefix="bridge-release-check-") as directory:
        # 1. The built program carries the corrected helper, and says so itself.
        embedded = {name: (application / "_internal" / name).read_text(encoding="utf-8") for name in core.HELPER_FILES}
        corrected(embedded["desktop_remote.py"], "The built program")
        report = ask_program(executable, directory)
        program_revision = report["revision"]
        assert program_revision == core.helper_revision(embedded), "The program reports the helper that is packed beside it"
        assert program_revision == source_revision, (
            f"The built program carries helper {program_revision[:12]}, the source tree is {source_revision[:12]}: a stale build")
        assert report["files"] == {name: hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in embedded.items()}
        assert release_bridge.verify_desktop_helper(executable, source_revision) == program_revision, "The release script's own check agrees"

        # 2. The Ubuntu installer, given the program's helper, reports the same revision.
        installed = install_on_ubuntu(embedded, program_revision, directory)
        assert installed["revision"] == program_revision, (installed["revision"][:12], program_revision[:12])

        # 3. The phone backend in the same package carries the same helper and the same client code.
        archive = ROOT / "release" / "ClaudeBridge-Windows.zip"
        package = {"checked": False}
        if os.name == "nt" or archive.is_file():
            assert archive.is_file(), "No release archive: run with --build"
            with zipfile.ZipFile(archive) as bundle:
                read = lambda name: bundle.read("ClaudeBridge/" + name)
                backend = {name: read("mobile-service/" + name).decode("utf-8").replace("\r\n", "\n") for name in core.HELPER_FILES}
                packed = {name: read("_internal/" + name).decode("utf-8").replace("\r\n", "\n") for name in core.HELPER_FILES}
                info = json.loads(read("BUILD-INFO.json"))
                sums = dict(reversed(line.split("  ", 1)) for line in read("FILE-SHA256SUMS.txt").decode().splitlines())
                for name in core.HELPER_FILES:
                    for prefix in ("mobile-service/", "_internal/"):
                        assert sums[prefix + name] == hashlib.sha256(read(prefix + name)).hexdigest(), prefix + name
                assert read("mobile-service/core.py") == (ROOT / "core.py").read_bytes(), "The backend uses this tree's SSH client"
                assert read("ClaudeBridge.exe") == executable.read_bytes() if executable.suffix == ".exe" else True
            corrected(backend["desktop_remote.py"], "The phone backend in the package")
            assert core.helper_revision(backend) == core.helper_revision(packed) == program_revision, "One helper in the whole package"
            assert info["helper_revision"] == program_revision, "The package states the helper it carries"
            commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
            if commit.returncode == 0:
                assert info["source_commit"] == commit.stdout.strip(), "The package is built from the checked-out commit"
            package = {"checked": True, "source_commit": info["source_commit"], "archive": archive.name,
                       "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
        else:
            # Without a Windows package the same comparison is made on the files the package would take.
            backend = {name: (ROOT / name).read_text(encoding="utf-8") for name in core.HELPER_FILES}
            assert core.helper_revision(backend) == program_revision

    print(json.dumps({"ok": True, "helper_revision": program_revision, "program": executable.name,
                      "installer_revision": installed["revision"], "package": package}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
