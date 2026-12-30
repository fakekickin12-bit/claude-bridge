"""Text sending to an open Claude Code Cloud conversation: readiness, binding, submission and receipts.
Synthetic accessibility trees, messages and mocks only: no desktop, clipboard, keyboard or network."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import hashlib
import json
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desktop_remote as d

SHOWING, ENABLED, EDITABLE, SENSITIVE, FOCUSED = "showing", "enabled", "editable", "sensitive", "focused"
VISIBLE, DEFUNCT = "visible", "defunct"      # a shown node is also visible; a node the client dropped is defunct and neither
FAKE_ATSPI = SimpleNamespace(STATE_SHOWING=SHOWING, STATE_ENABLED=ENABLED, STATE_EDITABLE=EDITABLE, STATE_SENSITIVE=SENSITIVE,
                             STATE_VISIBLE=VISIBLE, STATE_DEFUNCT=DEFUNCT, STATE_FOCUSED=FOCUSED, STATE_SELECTED="selected", STATE_PRESSED="pressed", STATE_CHECKED="checked",
                             Registry=SimpleNamespace(getDesktop=lambda index: []))
LOCAL = "https://claude.ai/epitaxy/local_12345678-1234-1234-1234-123456789abc"
CLOUD = "https://claude.ai/epitaxy/session_01SyntheticCloud0123456789"
OTHER_CLOUD = "https://claude.ai/epitaxy/session_01AnotherCloud9876543210"
PID = 42


class Node:
    serial = 0

    def __init__(self, role="section", name="", attrs=(), children=(), states=(SHOWING, ENABLED, SENSITIVE), value=""):
        Node.serial += 1
        self.path = "/org/a11y/atspi/accessible/cloud_" + str(Node.serial)
        self.role, self.name, self.attrs, self.children = role, name, list(attrs), list(children)
        self.states, self.value, self.parent, self.pressed = set(states), value, None, 0
        for child in self.children:
            child.parent = self

    def add(self, child, index=None):
        child.parent = self
        self.children.insert(len(self.children) if index is None else index, child)
        return child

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


def paragraph(value):
    return Node("paragraph", attrs=["tag:p"], children=[Node("static", value)])


def reply(value):
    return Node(attrs=["class:group/message-row"], children=[paragraph(value)])


def human(value):
    return Node("article", children=[Node("heading", "You said: " + value[:20], ["class:sr-only"]),
                                      Node(attrs=["class:group/bubble"], children=[paragraph(value)])])


class Client:
    """One synthetic Claude window: a Code page with a message feed and the native composer."""

    def __init__(self, uri=CLOUD, messages=None):
        self.uri = uri
        self.history = Node(children=[human("Synthetic first task"), reply("Synthetic first answer.")] if messages is None else messages)
        self.feed = Node("panel", "Chat messages", ["xml-roles:feed"], [self.history])
        self.entry = Node("entry", "Prompt", ["class:tiptap ProseMirror"], states=(SHOWING, ENABLED, EDITABLE, FOCUSED))
        self.send_button = Node("push button", "Send", states=(SHOWING,))
        self.buttons = Node(attrs=["class:z-0"], children=[self.send_button, Node("push button", "Model: Synthetic")])
        self.dock = Node(attrs=["class:group/approval-dock"], children=[Node(children=[self.entry]), self.buttons])
        self.panel = Node(attrs=["class:epitaxy-chat-panel"], children=[self.feed, self.dock])
        self.page = Node("document web", children=[Node(attrs=["class:sidebar"], children=[Node("push button", "Sessions")]), self.panel])
        self.send_button.on_press = self.submit
        self.accept = True        # whether the conversation shows the message after Send
        self.clear = True         # whether the composer empties after Send

    def type(self, value):
        self.entry.value = value
        self.send_button.states = {SHOWING, ENABLED, SENSITIVE} if value else {SHOWING}

    def submit(self):
        value = self.entry.value
        if self.clear:
            self.type("")
        if self.accept:
            self.history.add(human(value))
        return True

    def busy(self, running=True):
        self.buttons.children = [n for n in self.buttons.children if n.name != "Stop"]
        if running:
            self.buttons.add(Node("push button", "Stop"))

    def patches(self, stack, root, *, pasted=None):
        application = Node("application", "claude-desktop")
        application.get_process_id = lambda: PID
        for name, value in {
                "ROOT": root, "initialize": lambda: FAKE_ATSPI, "pump_events": lambda: None, "app": lambda: application,
                "document": lambda application=None: (self.page, {"URI": self.uri, "Title": "Synthetic conversation"}),
                "desktop_locked": lambda: False, "input_window": lambda: 100, "window_id": lambda: 100,
                "native_attachment_capabilities": lambda *arguments: {"native_attachments": True},
                "attachment_paths": lambda request: [], "confirm_page_context": lambda expected: self.confirm(expected),
                "paste": (lambda value, expected_context=None, **options: self.paste(value, expected_context, pasted))}.items():
            stack.enter_context(patch.object(d, name, value))
        # Waiting is simulated: each sleep moves a synthetic clock, so deadlines pass without real time.
        clock = [1000.0]
        stack.enter_context(patch.object(d.time, "sleep", side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
        stack.enter_context(patch.object(d.time, "monotonic", side_effect=lambda: clock[0]))
        self.keyboard = stack.enter_context(patch.object(d, "xcommand", side_effect=AssertionError("No keyboard input is used")))
        self.native_keys = stack.enter_context(patch.object(d, "NativeKeyboard", side_effect=AssertionError("No native key is sent")))
        self.dropped = stack.enter_context(patch.object(d, "drop_files", side_effect=AssertionError("No file is dropped")))
        self.navigated = stack.enter_context(patch.object(d, "navigate_project", side_effect=AssertionError("No navigation")))

    def confirm(self, expected):
        if d.conversation_context(PID, self.uri) != expected:
            raise d.DesktopError("Synthetic conversation changed")

    def paste(self, value, expected_context, pasted):
        assert expected_context == d.conversation_context(PID, self.uri), "Text is loaded only into the bound conversation"
        if pasted is not None:
            pasted.append(value)
        self.type(value.strip())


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


TEXT = "Please review the synthetic change and report the result."
with tempfile.TemporaryDirectory(prefix="bridge-cloud-send-") as directory, ExitStack() as stack:
    cloud, pasted = Client(), []
    cloud.patches(stack, Path(directory), pasted=pasted)
    context = d.conversation_context(PID, CLOUD)

    # --- Readiness: an open Cloud conversation is a send target, bound to exactly that conversation ----
    state = d.status()
    assert state["mode"] == "Code" and state["session_kind"] == "cloud" and state["session_ready"] is True, state["reason"]
    assert state["context"] == context and state["send_ready"] and state["input_ready"] and state["send_mode"] == "idle"
    assert state["session_id"] is None and state["new_session"] is False and state["running_input_capable"] is False
    assert state["capabilities"]["native_attachments"] is False and "文字" in state["capabilities"]["attachment_reason"]
    assert "云端" in state["reason"]
    ready = d.check_ready({"for_send": True})
    assert ready["context"] == context and ready["session_kind"] == "cloud" and ready["allow_running"] is False

    # --- The text reaches the conversation once, and the receipt is the new message itself ---------------
    rid = "a" * 32
    sent = d.send({"request_id": rid, "text": TEXT, "context": context, "enter": True})
    assert sent["state"] == "submitted" and sent["context"] == context and sent["delivery_mode"] == "cloud_text"
    assert sent["submission_evidence"]["kind"] == "new_user_message"
    assert pasted == [TEXT] and cloud.send_button.pressed == 1 and cloud.entry.value == ""
    assert not cloud.keyboard.called and not cloud.native_keys.called and not cloud.dropped.called and not cloud.navigated.called
    assert TEXT not in json.dumps(ledger(directory, rid)), "The receipt holds a hash of the text, not the text"
    # The same request again is answered from the receipt: nothing is loaded or pressed twice.
    again = d.send({"request_id": rid, "text": TEXT, "context": context, "enter": True})
    assert again["repeated"] is True and pasted == [TEXT] and cloud.send_button.pressed == 1
    fingerprint = sent["fingerprint"]
    receipt = d.delivery_status({"request_id": rid, "fingerprint": fingerprint})
    assert receipt["completed"] and receipt["state"] == "submitted" and receipt["context"] == context

    # Loading a draft without submitting works the same way and presses nothing.
    cloud.type("")
    draft_only = d.send({"request_id": "b" * 32, "text": "Synthetic draft only.", "context": context, "enter": False})
    assert draft_only["state"] == "pasted" and cloud.send_button.pressed == 1 and cloud.entry.value == "Synthetic draft only."

    # --- Refusals: nothing is loaded and nothing is submitted -------------------------------------------
    def nothing_sent(request_id, **changes):
        before = (list(pasted), cloud.send_button.pressed, cloud.entry.value, len(cloud.history.children))
        error = refused(lambda: d.send({"request_id": request_id, "text": TEXT, "context": context, "enter": True, **changes}))
        assert (list(pasted), cloud.send_button.pressed, cloud.entry.value, len(cloud.history.children)) == before
        assert getattr(error, "not_submitted", False) is True, "The draft can be sent again as it is"
        return error

    # An existing draft in the composer (the one just loaded) is never overwritten or submitted.
    assert "草稿" in str(nothing_sent("c" * 32))
    assert not d.status()["send_ready"]
    cloud.type("")
    # A changed target: the request was bound to another conversation.
    assert "已切换" in str(nothing_sent("d" * 32, context=d.conversation_context(PID, OTHER_CLOUD)))
    # Attachments are not supported for Cloud conversations.
    assert "文字" in str(nothing_sent("e" * 32, attachment_batch="f" * 32))
    # A running Cloud conversation: no queueing and no insertion while it runs.
    cloud.busy()
    busy = d.status()
    assert not busy["send_ready"] and busy["send_mode"] == "unavailable" and "运行" in busy["send_reason"]
    assert "运行" in str(nothing_sent("1" * 32))
    cloud.busy(False)
    # Pending input: a question card or a permission request waits for the user on Ubuntu.
    card = cloud.history.add(Node(attrs=["class:epitaxy-question-card"], children=[Node("push button", "Option one")]))
    waiting = d.status()
    assert waiting["awaiting_input"] and not waiting["send_ready"]
    nothing_sent("2" * 32)
    cloud.history.children.remove(card)
    approval = cloud.dock.add(Node(children=[Node("push button", "Allow once")]))
    assert d.status()["approval"] and not d.status()["send_ready"]
    nothing_sent("3" * 32)
    cloud.dock.children.remove(approval)
    # A native dialog over the window.
    with patch.object(d, "role_nodes", side_effect=lambda root, roles: [Node("dialog", "Synthetic dialog")] if "dialog" in roles
                      else [node for node in d.walk(root) if node.getRoleName() in roles]):
        assert d.status()["dialogs"] and not d.status()["send_ready"]
        nothing_sent("4" * 32)
    assert d.status()["send_ready"], "Refusals leave the conversation ready"

    # --- Unknown pages stay refused ------------------------------------------------------------------------
    for uri, why in ((CLOUD.replace("session_01SyntheticCloud0123456789", "settings"), "a page that is not a session"),
                     (CLOUD + "/files", "a page below a session"),
                     ("https://claude.ai/epitaxy/local_not-a-real-identifier", "a malformed local identifier")):
        unknown = Client(uri)
        with ExitStack() as inner:
            unknown.patches(inner, Path(directory))
            status = d.status()
            assert status["session_kind"] is None and not status["session_ready"] and not status["send_ready"], why
            error = refused(lambda: d.check_ready({"for_send": True}), "尚未就绪")
            assert getattr(error, "hint", "") == "session_setup", why
    # A session-shaped address is not enough: the conversation itself has to be open and recognisable.
    for change, why in ((lambda page: page.panel.children.remove(page.feed), "no message list"),
                        (lambda page: page.panel.add(Node("panel", "Chat messages", ["xml-roles:feed"])), "two message lists"),
                        (lambda page: page.history.children.clear(), "no message in the conversation"),
                        (lambda page: setattr(page.entry, "attrs", ["class:plain-textarea"]), "an unfamiliar composer")):
        shaped = Client()
        change(shaped)
        with ExitStack() as inner:
            shaped.patches(inner, Path(directory))
            status = d.status()
            assert status["session_kind"] is None and not status["send_ready"], why
            assert "云端会话尚未确认" in status["reason"], (why, status["reason"])
            refused(lambda: d.send({"request_id": "5" * 32, "text": TEXT, "context": status["context"], "enter": True}))
            assert shaped.send_button.pressed == 0 and shaped.entry.value == ""

    # --- The target is rechecked right before submission ---------------------------------------------------
    cloud.type("")
    presses = cloud.send_button.pressed

    def switch_after_loading(value, expected_context=None, **options):
        cloud.type(value.strip())
        cloud.uri = OTHER_CLOUD                 # the user opens another conversation while the text is being loaded
    with patch.object(d, "paste", side_effect=switch_after_loading):
        error = refused(lambda: d.send({"request_id": "6" * 32, "text": TEXT, "context": context, "enter": True}))
    assert cloud.send_button.pressed == presses and getattr(error, "not_submitted", False) is True
    assert ledger(directory, "6" * 32)["state"] in {"preparing", "pasted"}
    cloud.uri = CLOUD
    cloud.type("")

    def edited_before_submit(value, expected_context=None, **options):
        cloud.type(value.strip() + " plus words typed on Ubuntu")
    with patch.object(d, "paste", side_effect=edited_before_submit):
        refused(lambda: d.send({"request_id": "7" * 32, "text": TEXT, "context": context, "enter": True}))
    assert cloud.send_button.pressed == presses
    cloud.type("")
    # Queue mode is not used for Cloud: a Queue button is not a Send button.
    cloud.send_button.name = "Queue message"
    error = refused(lambda: d.send({"request_id": "8" * 32, "text": TEXT, "context": context, "enter": True}), "排队")
    assert cloud.send_button.pressed == presses and getattr(error, "not_submitted", False) is True
    cloud.send_button.name = "Send"
    cloud.type("")

    # --- An uncertain submission keeps its request ID and is settled by the receipt, never by sending again ---
    cloud.accept = False                         # Send is pressed, the composer clears, the message has not appeared yet
    rid, loads = "9" * 32, len(pasted)
    uncertain = refused(lambda: d.send({"request_id": rid, "text": TEXT, "context": context, "enter": True}), "未确认")
    assert not getattr(uncertain, "not_submitted", False), "It may have been sent"
    assert cloud.send_button.pressed == presses + 1
    record = ledger(directory, rid)
    assert record["state"] == "submitting" and record["delivery_mode"] == "cloud_text" and record["context"] == context
    assert record["running_submission"]["expected_text_sha256"] == hashlib.sha256(" ".join(TEXT.split()).encode()).hexdigest()
    # The same ID is refused instead of pressing Send again, and a status read does not resend either.
    refused(lambda: d.send({"request_id": rid, "text": TEXT, "context": context, "enter": True}), "不会自动重发")
    pending = d.delivery_status({"request_id": rid, "fingerprint": record["fingerprint"]})
    assert pending["state"] == "submitting" and not pending["completed"] and cloud.send_button.pressed == presses + 1
    # A different message appearing does not settle it.
    cloud.history.add(human("Some other synthetic message"))
    assert not d.delivery_status({"request_id": rid, "fingerprint": record["fingerprint"]})["completed"]
    cloud.history.children.pop()
    # A read from another conversation does not settle it either.
    cloud.uri = OTHER_CLOUD
    assert not d.delivery_status({"request_id": rid, "fingerprint": record["fingerprint"]})["completed"]
    cloud.uri = CLOUD
    # The message then shows up in the bound conversation: the same receipt becomes submitted, read-only.
    cloud.history.add(human(TEXT))
    settled = d.delivery_status({"request_id": rid, "fingerprint": record["fingerprint"]})
    assert settled["completed"] and settled["state"] == "submitted" and settled["context"] == context
    assert ledger(directory, rid)["submission_evidence"]["kind"] == "new_user_message"
    assert cloud.send_button.pressed == presses + 1 and len(pasted) == loads + 1, "One load and one press for this request"
    assert d.send({"request_id": rid, "text": TEXT, "context": context, "enter": True})["repeated"] is True
    cloud.accept = True

    # A wrong fingerprint reads nothing, as before.
    assert d.delivery_status({"request_id": rid, "fingerprint": "0" * 64}) == {
        "found": False, "matched": False, "request_id": rid, "completed": False}

    # --- Local Code conversations keep working as before ------------------------------------------------------
    local, local_pasted = Client(LOCAL), []
    with ExitStack() as inner:
        local.patches(inner, Path(directory), pasted=local_pasted)
        local_context = d.conversation_context(PID, LOCAL)
        status = d.status()
        assert status["session_kind"] == "local" and status["session_id"] == "/epitaxy/local_12345678-1234-1234-1234-123456789abc"
        assert status["send_ready"] and status["reason"] == "可以接收指令" and status["running_input_capable"] is True
        assert status["capabilities"]["native_attachments"] is True, "Local attachment support is untouched"
        local_sent = d.send({"request_id": "ab" * 16, "text": TEXT, "context": local_context, "enter": True})
        assert local_sent["state"] == "submitted" and "delivery_mode" not in local_sent and "running_submission" not in local_sent
        assert local_pasted == [TEXT] and local.send_button.pressed == 1
        # Local queue labels are still accepted for local sessions.
        local.type("")
        local.send_button.name = "Queue message"
        assert d.send({"request_id": "cd" * 16, "text": TEXT, "context": local_context, "enter": True})["state"] == "submitted"
        # A local conversation that is running still offers the running insert.
        local.send_button.name = "Send"
        local.busy()
        running = d.status()
        assert running["send_ready"] and running["send_mode"] == "running_insert"

    # A new local session page is still judged by its environment and folder, not by this change.
    fresh = Client("https://claude.ai/epitaxy", messages=[])
    with ExitStack() as inner:
        fresh.patches(inner, Path(directory))
        status = d.status()
        assert status["new_session"] and not status["session_ready"] and "运行环境" in status["reason"]

print("Cloud send checks passed: open Cloud conversation is a bound text target, one load and one press, receipt by the new "
      "message, repeat answered from the receipt, refusals for draft/changed target/attachments/running/queue/pending input/"
      "dialog/unknown or unconfirmed pages, recheck before submission, uncertain result settled by receipt without resending, "
      "local Code and new-session behaviour unchanged")
