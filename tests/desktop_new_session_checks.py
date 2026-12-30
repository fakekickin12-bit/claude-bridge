"""A new local Code session in the current Claude layout: the selectors sit in a footer beside the composer
("Runs on: Local", "Folder: <name>" with the path in its native description). Target discovery, readiness,
the first message with an attachment and its receipt. Synthetic accessibility trees, folders and files only."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import os
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desktop_remote as d

SHOWING, ENABLED, EDITABLE, SENSITIVE, FOCUSED = "showing", "enabled", "editable", "sensitive", "focused"
VISIBLE, DEFUNCT = "visible", "defunct"      # a shown node is also visible; a node the client dropped is defunct and neither
FAKE_ATSPI = SimpleNamespace(STATE_SHOWING=SHOWING, STATE_ENABLED=ENABLED, STATE_EDITABLE=EDITABLE, STATE_SENSITIVE=SENSITIVE,
                             STATE_VISIBLE=VISIBLE, STATE_DEFUNCT=DEFUNCT, STATE_FOCUSED=FOCUSED, STATE_SELECTED="selected", STATE_PRESSED="pressed", STATE_CHECKED="checked",
                             Registry=SimpleNamespace(getDesktop=lambda index: []))
NEW = "https://claude.ai/epitaxy"
CREATED = "https://claude.ai/epitaxy/local_12345678-1234-1234-1234-123456789abc"
PID = 42
TEXT = "Please review the synthetic project and report the result."


class Node:
    serial = 0

    def __init__(self, role="section", name="", attrs=(), children=(), states=(SHOWING, ENABLED, SENSITIVE), value="",
                 description=""):
        Node.serial += 1
        self.role, self.name, self.attrs, self.children = role, name, list(attrs), []
        self.states, self.value, self.parent, self.pressed, self.description = set(states), value, None, 0, description
        for child in children:
            self.add(child)

    def add(self, child, index=None):
        child.parent = self
        self.children.insert(len(self.children) if index is None else index, child)
        return child

    def remove(self, child):
        self.children.remove(child)

    def getRoleName(self): return self.role
    def getAttributes(self): return self.attrs
    def getChildAtIndex(self, index): return self.children[index]
    def __iter__(self): return iter(self.children)
    def getState(self):
        # Whatever is showing is also visible, so the fixture fits a helper that asks for either state.
        return SimpleNamespace(contains=lambda flag: flag in self.states or flag == VISIBLE and SHOWING in self.states)
    def queryText(self): return SimpleNamespace(getText=lambda start, end: self.value)
    def queryCollection(self): raise RuntimeError("No native collection in a synthetic tree")

    def queryAction(self):
        def press(index):
            self.pressed += 1
            return self.on_press() if hasattr(self, "on_press") else True
        return SimpleNamespace(doAction=press)

    @property
    def childCount(self): return len(self.children)


def button(name, **options):
    return Node("push button", name, **options)


class Client:
    """One synthetic Claude window on the New Session page.

    layout "footer": the current layout, with the footer inside the dock beside the rounded composer;
    layout "outside": the same, with the dock around the prompt body only and the footer beside it;
    layout "legacy": the older layout, with "Environment" and a path in the Folder label inside the dock.
    """

    def __init__(self, project, layout="footer", description=None, name=None):
        self.uri, self.layout, self.project = NEW, layout, Path(project)
        self.entry = Node("entry", "Prompt", ["class:tiptap ProseMirror"], states=(SHOWING, ENABLED, EDITABLE, FOCUSED))
        self.talk = button("Talk to Claude")
        self.body_buttons = Node(children=[button("Add"), self.talk])
        self.shelf_slot = Node()
        self.prompt_body = Node(attrs=["class:rounded-composer"], children=[self.shelf_slot, Node(children=[self.entry]), self.body_buttons])
        self.model = button("Model: Synthetic")
        if layout == "legacy":
            self.runs = button("Environment: This computer", attrs=["id:environment-selector"])
            self.folder = button("Folder: " + str(project), attrs=["id:folder-selector"])
            self.footer = Node(attrs=["class:w-full"], children=[self.runs, self.folder, self.model,
                                                                 button("Permissions: Ask"), button("Usage: 7%")])
            self.send_button = button("Send", states=(SHOWING,))
            self.dock = Node(attrs=["class:group/approval-dock"], children=[Node(children=[self.entry, self.send_button]), self.footer])
            self.shell = Node(children=[self.dock])
        else:
            self.runs = button("Runs on: Local", attrs=["id:runs-on"])
            self.folder = button("Folder: " + (name or self.project.name), attrs=["id:folder", "haspopup:menu"],
                                 description=str(project) if description is None else description)
            self.footer = Node(attrs=["class:w-full"], children=[Node(children=[self.runs, self.folder]), self.model])
            self.send_button = self.talk
            if layout == "footer":
                self.dock = Node(attrs=["class:group/approval-dock primary tiles-shell"], children=[self.prompt_body, self.footer])
                self.shell = self.dock
            else:
                self.dock = Node(attrs=["class:group/approval-dock"], children=list(self.prompt_body.children))
                self.prompt_body.children = []
                self.prompt_body.add(self.dock)
                self.shell = Node(attrs=["class:primary tiles-shell"], children=[self.prompt_body, self.footer])
        self.feed = Node("panel", "Chat messages", ["xml-roles:feed"], [Node()])
        self.panel = Node(attrs=["class:epitaxy-chat-panel"], children=[self.shell])
        self.page = Node("document web", children=[Node(attrs=["class:sidebar"], children=[button("Sessions")]), self.panel])
        self.send_button.on_press = self.submit
        self.phase, self.sent, self.shown = "new", None, None
        self.type("")

    # --- what the user or the client does -------------------------------------------------------------
    def type(self, value):
        self.entry.value = value
        if self.layout == "legacy":
            self.send_button.states = {SHOWING, ENABLED, SENSITIVE} if value else {SHOWING}
        else:
            self.talk.name = "Send" if value else "Talk to Claude"

    def attach(self, paths):
        shelf = Node(attrs=["class:epitaxy-attachment-shelf"], children=[
            Node(attrs=["class:group/tile"], children=[button("Remove " + Path(path).name)]) for path in paths])
        (self.shelf_slot if self.layout != "legacy" else self.dock.children[0]).add(shelf)
        self.shelf = shelf

    def attachments(self):
        return [node.name[len("Remove "):] for node in d.walk(self.dock) if node.role == "push button" and node.name.startswith("Remove ")]

    def submit(self):
        self.sent, self.phase = self.entry.value, "starting"
        return True

    def advance(self):
        """What the client shows next after Send: the setup footer goes, the session is created, the message mounts."""
        if self.phase == "starting":
            self.type("")
            if getattr(self, "shelf", None) is not None and self.shelf.parent is not None:
                self.shelf.parent.remove(self.shelf)
            if self.footer.parent is not None:
                self.footer.parent.remove(self.footer)
            self.phase = "created"
        elif self.phase == "created":
            self.uri = CREATED
            self.shell.add(self.feed, 0)
            self.phase = "mounting"
        elif self.phase == "mounting":
            shown = self.sent if self.shown is None else self.shown
            self.feed.children[0].add(Node("article", children=[
                Node("heading", "You said: synthetic", ["class:sr-only"]),
                Node(attrs=["class:bg-[var(--cds-bg-user-message)]"], children=[
                    Node("paragraph", attrs=["tag:p"], children=[Node("static", shown)])])]))
            self.phase = "done"

    # --- the helper's view ------------------------------------------------------------------------------
    def patches(self, stack, root, *, after_load=None):
        application = Node("application", "claude-desktop")
        application.get_process_id = lambda: PID

        def document(application=None):
            return self.page, {"URI": self.uri, "Title": "Synthetic new session"}

        def paste(value, expected_context=None, **options):
            assert expected_context == self.context(), "Text is loaded only into the bound new session"
            self.type(value.strip())
            if after_load:
                after_load()

        def drop(paths, expected_context):
            assert expected_context == self.context(), "Files are dropped only into the bound new session"
            self.attach(paths)

        clock = [1000.0]

        def sleep(seconds):
            clock[0] += seconds
            if self.phase in {"starting", "created", "mounting"}:
                self.advance()

        for name, value in {
                "ROOT": root, "initialize": lambda: FAKE_ATSPI, "pump_events": lambda: None, "app": lambda: application,
                "document": document, "desktop_locked": lambda: False, "input_window": lambda: 100, "window_id": lambda: 100,
                "native_attachment_capabilities": lambda *arguments: {"native_attachments": True},
                "confirm_page_context": lambda expected: None, "paste": paste, "drop_files": drop}.items():
            stack.enter_context(patch.object(d, name, value))
        stack.enter_context(patch.object(d.time, "sleep", side_effect=sleep))
        stack.enter_context(patch.object(d.time, "monotonic", side_effect=lambda: clock[0]))
        self.keyboard = stack.enter_context(patch.object(d, "xcommand", side_effect=AssertionError("No keyboard input is used")))

    def context(self):
        return d.status()["context"]


def refused(call, *fragments):
    try:
        call()
    except d.DesktopError as error:
        for fragment in fragments:
            assert fragment in str(error), (fragment, str(error))
        return error
    raise AssertionError("An unsafe send was accepted")


def ledger(root, rid):
    return json.loads((Path(root) / "desktop-deliveries" / (rid + ".json")).read_text())


with tempfile.TemporaryDirectory(prefix="bridge-new-session-") as directory, patch.dict(os.environ, {"HOME": directory}):
    home = Path(directory).resolve()
    project = home / "projects" / "synthetic-project"
    other_project = home / "projects" / "another-project"
    for folder in (project, other_project):
        folder.mkdir(parents=True)
    attachment = home / "uploads" / "synthetic-notes.txt"
    attachment.parent.mkdir()
    attachment.write_text("Synthetic attachment")
    root = home / "helper"
    root.mkdir()

    # --- The reported page: Local and a real project are selected under the composer ------------------------
    for layout in ("footer", "outside"):
        with ExitStack() as stack:
            page = Client(project, layout, description="~/projects/synthetic-project")
            page.patches(stack, root)
            state = d.status()
            assert state["new_session"] and state["session_kind"] == "new" and state["session_ready"] is True, (layout, state["reason"])
            assert state["workspace"] == str(project) and state["reason"] == "可以接收指令" and state["send_ready"], layout
            assert state["approval"] is False, "The ordinary footer is not a permission request"
            assert state["setup_visible"] is True and state["model"] == "Synthetic", layout
            target = d.new_code_target({"URI": NEW}, page.dock, page.entry)
            assert target == {"workspace": str(project), "environment": "Local", "folder": "synthetic-project",
                              "selector_ids": ["runs-on", "folder"]}
            assert d.check_ready({"for_send": True})["workspace"] == str(project)
            # The identity of this conversation includes the environment and the folder.
            context = state["context"]
            assert context == d.conversation_context(PID, NEW, target) != d.conversation_context(PID, NEW, None)
            page.folder.description = str(other_project)
            page.folder.name = "Folder: another-project"
            assert d.status()["workspace"] == str(other_project) and d.status()["context"] != context
            refused(lambda: d.check_ready({"for_send": True, "context": context}), "已切换")
            page.folder.description, page.folder.name = "~/projects/synthetic-project", "Folder: synthetic-project"
            assert d.status()["context"] == context

    with ExitStack() as stack:
        page = Client(project, "footer")
        page.patches(stack, root)
        ready_context = d.status()["context"]

        def blocked(*fragments, kind=None):
            status = d.status()
            assert not status["session_ready"] and not status["send_ready"] and status["workspace"] is None, status["reason"]
            for fragment in fragments:
                assert fragment in status["reason"], (fragment, status["reason"])
            error = refused(lambda: d.check_ready({"for_send": True}), "尚未就绪")
            assert getattr(error, "hint", "") == "session_setup"
            assert status["context"] != ready_context, "An unconfirmed target is never the confirmed conversation"

        # --- The folder comes from the native description only, never from the displayed name -----------------
        (home / "synthetic-project").mkdir()                     # a directory that merely has the displayed name
        here = os.getcwd()
        os.chdir(home)
        try:
            for description in ("", "synthetic-project", "projects/synthetic-project", str(home / "missing-project"),
                                str(attachment), "~/projects/synthetic-project\n/tmp", "Folder: ~/projects/synthetic-project"):
                page.folder.description = description
                blocked("没有给出可核对的本机目录", "synthetic-project")
        finally:
            os.chdir(here)
        # The description may also arrive as a native attribute.
        page.folder.description = ""
        page.folder.attrs.append("description:~/projects/synthetic-project")
        assert d.status()["workspace"] == str(project) and d.status()["context"] == ready_context
        page.folder.attrs.pop()
        page.folder.description = str(project)

        # --- Cloud-only, absent or ambiguous selectors ----------------------------------------------------------
        page.runs.name = "Runs on: Cloud"
        blocked("「Cloud」", "Local")
        page.runs.name = "Runs on: Local"
        page.runs.states.discard(SHOWING)
        blocked("还没有选择运行环境", "Runs on")
        page.runs.states.add(SHOWING)
        second = page.footer.add(button("Runs on: Local"))
        blocked("多个运行环境")
        page.footer.remove(second)
        page.folder.states.discard(SHOWING)
        blocked("还没有选择项目目录")
        page.folder.states.add(SHOWING)
        second = page.footer.add(button("Folder: another-project", description=str(other_project)))
        blocked("多个项目目录")
        page.footer.remove(second)
        # A selector that is not in this composer's own footer makes the target unconfirmed.
        stray = page.dock.add(Node(children=[button("Folder: another-project", description=str(other_project))]))
        blocked("无法唯一确认")
        page.dock.remove(stray)
        other_footer = page.dock.add(Node(attrs=["class:w-full"], children=[button("Runs on: Local")]))
        blocked("无法唯一确认")
        page.dock.remove(other_footer)
        page.footer.states.discard(SHOWING)
        blocked("无法唯一确认")
        page.footer.states.add(SHOWING)
        # Another pane's shell and footer are not this composer's.
        pane = page.panel.add(Node(attrs=["class:tiles-shell"], children=[
            Node(attrs=["class:w-full"], children=[button("Runs on: Cloud"), button("Folder: another-project", description=str(other_project))])]))
        assert d.status()["workspace"] == str(project) and d.status()["context"] == ready_context
        page.panel.remove(pane)
        # Without the rounded composer under a tiles shell this is not the layout that was verified.
        page.prompt_body.attrs = ["class:plain-composer"]
        blocked("还没有选择运行环境", "This computer")
        page.prompt_body.attrs = ["class:rounded-composer"]

        # --- Real permission requests and dialogs still stop the send ------------------------------------------
        for control in (button("Allow once"), Node("radio button", "Allow this action"), button("Sign in again")):
            panel = page.dock.add(Node(children=[control]))
            status = d.status()
            assert status["approval"] is True and not status["send_ready"] and "可以接收指令" != status["reason"]
            page.dock.remove(panel)
            extra = page.footer.add(control)
            assert d.status()["approval"] is True, "A request inside the footer is still a request"
            page.footer.remove(extra)
        with patch.object(d, "role_nodes", side_effect=lambda node, roles: [Node("dialog", "Synthetic dialog")] if "dialog" in roles
                          else [item for item in d.walk(node) if item.getRoleName() in roles]):
            assert d.status()["dialogs"] and not d.status()["send_ready"]
        card = page.shell.add(Node(attrs=["class:epitaxy-question-card"], children=[button("Option one")]))
        assert d.status()["awaiting_input"] and not d.status()["send_ready"]
        page.shell.remove(card)
        assert d.status()["send_ready"] and d.status()["context"] == ready_context

    # In the layout with the dock around the prompt body only, a request beside the prompt is still a request.
    with ExitStack() as stack:
        page = Client(project, "outside")
        page.patches(stack, root)
        assert d.status()["approval"] is False and d.status()["send_ready"]
        request = page.dock.add(Node(children=[button("Allow once")]))
        assert d.status()["approval"] is True and not d.status()["send_ready"]
        page.dock.remove(request)
        mixed = page.body_buttons.add(button("Deny"))
        assert d.status()["approval"] is True
        page.body_buttons.remove(mixed)

    # --- The first message with an attachment: loaded once, sent once, confirmed by the created session --------
    for layout in ("footer", "outside", "legacy"):
        with ExitStack() as stack:
            page = Client(project, layout)
            (root / layout).mkdir()
            page.patches(stack, root / layout)
            stack.enter_context(patch.object(d, "attachment_paths", lambda request: [str(attachment)]))
            context = d.status()["context"]
            assert d.status()["send_ready"], layout
            rid = ("a1" if layout == "footer" else "b2" if layout == "outside" else "c3") * 16
            sent = d.send({"request_id": rid, "text": TEXT, "context": context, "enter": True, "attachment_batch": "f" * 32})
            assert sent["state"] == "submitted" and sent["initial_context"] == context and sent["workspace"] == str(project), layout
            assert sent["session_id"] == "/epitaxy/local_12345678-1234-1234-1234-123456789abc"
            assert sent["context"] == d.conversation_context(PID, CREATED) and sent["native_labels"] == ["synthetic-notes.txt"]
            assert page.send_button.pressed == 1 and page.phase == "done" and not page.keyboard.called, layout
            assert attachment.read_text() == "Synthetic attachment", "The user's file is untouched"
            # The same request again is answered from its receipt.
            assert d.send({"request_id": rid, "text": TEXT, "context": context, "enter": True, "attachment_batch": "f" * 32})["repeated"]
            assert page.send_button.pressed == 1

    # --- The target changes while the draft is being loaded: nothing is submitted, the draft stays -------------
    with ExitStack() as stack:
        page = Client(project, "footer")

        def switch_folder():
            page.folder.description, page.folder.name = str(other_project), "Folder: another-project"
        page.patches(stack, root, after_load=switch_folder)
        stack.enter_context(patch.object(d, "attachment_paths", lambda request: [str(attachment)]))
        context = d.status()["context"]
        error = refused(lambda: d.send({"request_id": "d4" * 16, "text": TEXT, "context": context, "enter": True, "attachment_batch": "f" * 32}))
        assert getattr(error, "not_submitted", False) is True and page.send_button.pressed == 0
        assert page.entry.value == TEXT and page.attachments() == ["synthetic-notes.txt"], "The draft and its attachment are still there"
        # The receipt never claims a submission: either it stops at a pre-submit state, or says "not submitted" outright.
        receipt = ledger(root, "d4" * 16)
        assert receipt["state"] in {"preparing", "pasted", "not_submitted"} and receipt.get("not_submitted", True) is True
        status = d.delivery_status({"request_id": "d4" * 16, "fingerprint": receipt["fingerprint"]})
        assert status["completed"] is False and status["context"] == context
        # A node the client has dropped (defunct) is not a selector: the target is then not confirmed.
        page.folder.description, page.folder.name = str(project), "Folder: synthetic-project"
        page.type("")
        page.runs.states = {DEFUNCT}
        assert not d.status()["session_ready"] and "还没有选择运行环境" in d.status()["reason"]
        page.runs.states = {SHOWING, ENABLED, SENSITIVE}

    # --- After Send: a changed target or another first message is an unconfirmed result, never a resend --------
    for case in ("target changes", "other message"):
        with ExitStack() as stack:
            page = Client(project, "footer")
            page.patches(stack, root)
            context = d.status()["context"]
            rid = ("e5" if case == "target changes" else "f6") * 16
            if case == "target changes":
                def stay_and_switch():
                    page.sent, page.phase = page.entry.value, "switched"
                    page.type("")
                    page.folder.description, page.folder.name = str(other_project), "Folder: another-project"
                    return True
                page.send_button.on_press = stay_and_switch
            else:
                page.shown = "A different synthetic first message"
            error = refused(lambda: d.send({"request_id": rid, "text": TEXT, "context": context, "enter": True}),
                            "环境或目录发生变化" if case == "target changes" else "未核对到本次首条消息")
            assert not getattr(error, "not_submitted", False), "It may have been sent"
            assert page.send_button.pressed == 1 and ledger(root, rid)["state"] == "submitting"
            refused(lambda: d.send({"request_id": rid, "text": TEXT, "context": context, "enter": True}), "不会自动重发")
            assert page.send_button.pressed == 1, "The same request never presses Send again"
            receipt = d.delivery_status({"request_id": rid, "fingerprint": ledger(root, rid)["fingerprint"]})
            assert receipt["state"] == "submitting" and not receipt["completed"]

    # --- A text-only first message, and the footer going away before the session exists is waited out ---------
    with ExitStack() as stack:
        page = Client(project, "outside")
        page.patches(stack, root)
        context = d.status()["context"]
        sent = d.send({"request_id": "a7" * 16, "text": TEXT, "context": context, "enter": True})
        assert sent["state"] == "submitted" and sent["workspace"] == str(project) and page.send_button.pressed == 1

    # --- An existing local session in the current layout: its footer is not a pending request -------------------
    with ExitStack() as stack:
        page = Client(project, "footer")
        page.uri = CREATED
        page.shell.add(page.feed, 0)
        page.feed.children[0].add(Node(attrs=["class:group/message-row"], children=[Node("paragraph", attrs=["tag:p"], children=[Node("static", "Synthetic reply")])]))
        page.patches(stack, root)
        state = d.status()
        assert state["session_kind"] == "local" and state["approval"] is False and state["send_ready"], state["reason"]
        assert state["model"] == "Synthetic" and state["workspace"] is None and state["new_session"] is False

    # --- The older layout keeps working, and its rules are not loosened ------------------------------------------
    with ExitStack() as stack:
        page = Client(project, "legacy")
        page.patches(stack, root)
        state = d.status()
        assert state["session_ready"] and state["workspace"] == str(project) and state["approval"] is False
        assert d.new_code_target({"URI": NEW}, page.dock, page.entry) == d.new_code_target({"URI": NEW}, page.dock) == {
            "workspace": str(project), "selector_ids": ["environment-selector", "folder-selector"]}
        page.runs.name = "Environment: Cloud"
        assert not d.status()["session_ready"] and "「Cloud」" in d.status()["reason"]
        page.runs.name = "Runs on: Local"            # the new label does not make the older layout a target
        assert not d.status()["session_ready"]
        page.runs.name = "Environment: This computer"
        page.folder.name = "Folder: synthetic-project"
        page.folder.description = str(project)       # the older layout takes the path from the label, as before
        assert not d.status()["session_ready"]

print("New session checks passed: footer selectors scoped to this composer in two nestings, Local accepted, folder from "
      "the native description only, environment and folder bound in the context, Cloud/absent/ambiguous/stray selectors "
      "and invalid folders refused, real permission requests and dialogs still stop the send, first message with an "
      "attachment sent once and confirmed, changed target before or after Send never resent, existing local session and "
      "the older layout unchanged")
