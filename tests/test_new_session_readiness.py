"""New-session readiness on any operating system.

The Ubuntu helper cannot be imported on Windows (it needs fcntl), so the readiness functions are taken out of
its source by name and run against synthetic accessibility nodes. The fixture lists every helper and constant
those functions use; a function added to the readiness path must be added here too."""
import ast
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "desktop_remote.py"
FUNCTIONS = ("walk", "role_nodes", "buttons", "showing", "node_attributes", "node_classes", "composer_shell",
             "footer_selectors", "selector_folder", "new_code_target", "code_setup_reason", "code_approval_pending",
             "conversation_context")
CONSTANTS = ("STOP_BUTTONS", "CODE_LOCAL_SESSION", "CODE_NEW_PATHS", "CODE_CLOUD_SESSION", "CLOUD_SEND_LABELS",
             "CLOUD_QUEUE_LABELS", "FOOTER_SELECTORS", "FOOTER_CONTROLS", "LOCAL_RUNS_ON", "PROMPT_BODY_BUTTONS")
SHOWING, VISIBLE, DEFUNCT, ENABLED = "showing", "visible", "defunct", "enabled"
NEW = {"URI": "https://claude.ai/epitaxy"}


@pytest.fixture(scope="module")
def d():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    wanted = [node for node in tree.body
              if isinstance(node, ast.FunctionDef) and node.name in FUNCTIONS
              or isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id in CONSTANTS for target in node.targets)]
    found = {node.name for node in wanted if isinstance(node, ast.FunctionDef)} | {
        target.id for node in wanted if isinstance(node, ast.Assign) for target in node.targets}
    assert found == set(FUNCTIONS) | set(CONSTANTS), sorted((set(FUNCTIONS) | set(CONSTANTS)) - found)
    atspi = SimpleNamespace(STATE_SHOWING=SHOWING, STATE_VISIBLE=VISIBLE, STATE_DEFUNCT=DEFUNCT, STATE_ENABLED=ENABLED)
    namespace = {"re": re, "json": json, "hashlib": hashlib, "Path": Path, "urlsplit": urlsplit, "initialize": lambda: atspi,
                 "app": lambda: (_ for _ in ()).throw(AssertionError("No desktop is used"))}
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(SOURCE), "exec"), namespace)
    return SimpleNamespace(**namespace)


class Node:
    def __init__(self, role="section", name="", attrs=(), children=(), description="", states=(SHOWING, VISIBLE, ENABLED)):
        self.role, self.name, self.attrs, self.children = role, name, list(attrs), []
        self.description, self.states, self.parent = description, set(states), None
        for child in children:
            self.add(child)

    def add(self, child):
        child.parent = self
        self.children.append(child)
        return child

    def hide(self, defunct=False):
        self.states = {DEFUNCT} if defunct else set()

    def show(self):
        self.states = {SHOWING, VISIBLE, ENABLED}

    def getRoleName(self): return self.role
    def getAttributes(self): return self.attrs
    def getChildAtIndex(self, index): return self.children[index]
    def getState(self): return SimpleNamespace(contains=lambda flag: flag in self.states)
    def queryCollection(self): raise RuntimeError("No native collection in a synthetic tree")
    def __iter__(self): return iter(self.children)

    @property
    def childCount(self): return len(self.children)


def button(name, **options):
    return Node("push button", name, **options)


def current_layout(project, description=None):
    """The current layout: a rounded composer and, beside it under the same primary shell, the selector footer."""
    page = SimpleNamespace()
    page.entry = Node("entry", "Prompt")
    page.body = Node(attrs=["class:rounded-composer"], children=[Node(children=[page.entry]), Node(children=[button("Add"), button("Talk to Claude")])])
    page.runs = button("Runs on: Local", attrs=["id:runs-on"])
    # The helper runs on Ubuntu, so the described path is a POSIX one: under ~/ here, which also resolves on Windows.
    page.folder = button("Folder: " + Path(project).name, attrs=["id:folder", "haspopup:menu"],
                         description="~/projects/" + Path(project).name if description is None else description)
    page.footer = Node(attrs=["class:w-full"], children=[page.runs, page.folder, button("Model: Synthetic")])
    page.dock = Node(attrs=["class:group/approval-dock primary tiles-shell"], children=[page.body, page.footer])
    return page


def older_layout(project):
    page = SimpleNamespace()
    page.entry = Node("entry", "Prompt")
    page.runs = button("Environment: This computer", attrs=["id:environment-selector"])
    page.folder = button("Folder: " + str(project), attrs=["id:folder-selector"])
    page.footer = Node(attrs=["class:w-full"], children=[page.runs, page.folder, button("Model: Synthetic"), button("Permissions: Ask")])
    page.dock = Node(attrs=["class:group/approval-dock"], children=[Node(children=[page.entry, button("Send")]), page.footer])
    return page


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    project = tmp_path / "projects" / "synthetic-project"
    project.mkdir(parents=True)
    (tmp_path / "projects" / "another-project").mkdir()
    return SimpleNamespace(root=tmp_path, project=project.resolve(), other=(tmp_path / "projects" / "another-project").resolve())


def test_current_layout_new_session_is_ready_and_bound_to_its_environment_and_folder(d, home):
    page = current_layout(home.project, description="~/projects/synthetic-project")
    target = d.new_code_target(NEW, page.dock, page.entry)
    assert target == {"workspace": str(home.project), "environment": "Local", "folder": "synthetic-project",
                      "selector_ids": ["runs-on", "folder"]}
    assert not d.code_approval_pending(page.dock, page.entry), "The ordinary footer is not a pending request"
    context = d.conversation_context(42, NEW["URI"], target)
    page.folder.description, page.folder.name = "~/projects/another-project", "Folder: another-project"
    changed = d.new_code_target(NEW, page.dock, page.entry)
    assert changed["workspace"] == str(home.other) and d.conversation_context(42, NEW["URI"], changed) != context
    assert d.conversation_context(42, NEW["URI"], None) != context
    assert d.new_code_target({"URI": "https://claude.ai/epitaxy/local_12345678-1234-1234-1234-123456789abc"}, page.dock, page.entry) is None


def test_folder_comes_from_the_native_description_only(d, home, monkeypatch):
    page = current_layout(home.project)
    (home.root / "synthetic-project").mkdir()             # a folder that merely has the displayed name
    monkeypatch.chdir(home.root)
    file = home.root / "notes.txt"
    file.write_text("Synthetic")
    for description in ("", "synthetic-project", "projects/synthetic-project", "~/missing", "~/notes.txt",
                        "~/projects/synthetic-project\n/tmp", "Folder: ~/projects/synthetic-project"):
        page.folder.description = description
        assert d.new_code_target(NEW, page.dock, page.entry) is None, description
        assert "没有给出可核对的本机目录" in d.code_setup_reason("/epitaxy", page.dock, page.entry)
    page.folder.description = ""
    page.folder.attrs.append("description:~/projects/synthetic-project")
    assert d.new_code_target(NEW, page.dock, page.entry)["workspace"] == str(home.project)


def test_cloud_absent_ambiguous_or_stray_selectors_are_not_a_target(d, home):
    page = current_layout(home.project)
    reason = lambda: d.code_setup_reason("/epitaxy", page.dock, page.entry)
    ready = lambda: d.new_code_target(NEW, page.dock, page.entry) is not None
    assert ready()
    page.runs.name = "Runs on: Cloud"
    assert not ready() and "「Cloud」" in reason()
    page.runs.name = "Runs on: Local"
    for defunct in (False, True):                           # hidden, or a stale node the client has dropped
        page.runs.hide(defunct)
        assert not ready() and "还没有选择运行环境" in reason()
        page.runs.show()
        page.folder.hide(defunct)
        assert not ready() and "还没有选择项目目录" in reason()
        page.folder.show()
        page.footer.hide(defunct)
        assert not ready() and "无法唯一确认" in reason()
        page.footer.show()
    extra = page.footer.add(button("Runs on: Local"))
    assert not ready() and "多个运行环境" in reason()
    page.footer.children.remove(extra)
    extra = page.footer.add(button("Folder: another-project", description="~/projects/another-project"))
    assert not ready() and "多个项目目录" in reason()
    page.footer.children.remove(extra)
    stray = page.dock.add(Node(children=[button("Folder: another-project", description="~/projects/another-project")]))
    assert not ready() and "无法唯一确认" in reason()
    page.dock.children.remove(stray)
    page.body.attrs = ["class:plain-composer"]              # not the layout that was verified
    assert not ready()
    page.body.attrs = ["class:rounded-composer"]
    assert ready()


def test_real_requests_beside_the_composer_are_still_pending(d, home):
    page = current_layout(home.project)
    for control in (button("Allow once"), Node("radio button", "Allow this action"), button("Sign in again")):
        panel = page.dock.add(Node(children=[control]))
        assert d.code_approval_pending(page.dock, page.entry)
        page.dock.children.remove(panel)
        page.footer.add(control)
        assert d.code_approval_pending(page.dock, page.entry), "A request inside the footer is still a request"
        page.footer.children.remove(control)
    assert not d.code_approval_pending(page.dock, page.entry)


def test_older_layout_is_unchanged(d, home):
    page = older_layout(home.project)
    expected = {"workspace": str(home.project), "selector_ids": ["environment-selector", "folder-selector"]}
    assert d.new_code_target(NEW, page.dock, page.entry) == d.new_code_target(NEW, page.dock) == expected
    assert not d.code_approval_pending(page.dock, page.entry)
    page.runs.name = "Environment: Cloud"
    assert d.new_code_target(NEW, page.dock, page.entry) is None and "「Cloud」" in d.code_setup_reason("/epitaxy", page.dock, page.entry)
    page.runs.name = "Runs on: Local"                        # the new label does not make the older layout a target
    assert d.new_code_target(NEW, page.dock, page.entry) is None
    page.runs.name = "Environment: This computer"
    page.folder.name, page.folder.description = "Folder: synthetic-project", "~/projects/synthetic-project"
    assert d.new_code_target(NEW, page.dock, page.entry) is None, "The older layout takes the path from the label only"
    page.footer.add(button("Approve"))
    assert d.code_approval_pending(page.dock, page.entry)
