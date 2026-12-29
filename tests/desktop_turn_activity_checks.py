"""Current-turn reading while tools run: activity rows between replies, late speaker markers,
and rows that cannot be attributed. Synthetic native nodes only."""
from pathlib import Path
from unittest.mock import patch
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desktop_remote as d


class Node:
    serial = 0

    def __init__(self, role="section", name="", attrs=(), children=(), forbidden=False, secret=False):
        Node.serial += 1
        self.path = "/org/a11y/atspi/accessible/synthetic_" + str(Node.serial)
        self.role, self._name, self.attrs, self.children = role, name, list(attrs), list(children)
        self.forbidden, self.secret, self.names = forbidden, secret, 0

    def touch(self):
        if self.forbidden:
            raise AssertionError("A row outside the current turn was traversed")

    def getRoleName(self):
        self.touch()
        return self.role

    def getAttributes(self):
        self.touch()
        return self.attrs

    @property
    def name(self):
        self.touch()
        self.names += 1
        if self.secret:
            raise AssertionError("Text that is not Claude's reply was read: " + self._name)
        return self._name

    @property
    def childCount(self):
        self.touch()
        return len(self.children)

    def getChildAtIndex(self, index):
        self.touch()
        return self.children[index]


def paragraph(value):
    return Node("paragraph", attrs=["tag:p"], children=[Node("static", value)])


def row(value):
    return Node(attrs=["class:group/message-row"], children=[paragraph(value)])


def private(value):
    return Node("static", value, secret=True)


def human(label="You said: synthetic task", *, attachments=0):
    """A prompt as Code shows it; with attachments their tiles come before the speaker heading and the bubble."""
    shelf = [Node(attrs=["class:epitaxy-attachment-shelf"], children=[
        Node(attrs=["class:group/tile"], children=[Node(children=[Node(children=[Node("image", "synthetic.png", secret=True)])]),
                                                   Node("push button", "Remove")])
        for _ in range(attachments)])] if attachments else []
    return Node("article", children=[*shelf, Node(children=[Node(children=[Node(children=[Node(children=[Node(children=[
        Node("heading", label, ["class:sr-only"]),
        Node(attrs=["class:group/bubble"], children=[private("The user's own words")])])])])])])])


def tool_status(output="synthetic tool output"):
    """A tool call as its own article: a progress status, the command and its output."""
    return Node("article", children=[Node(children=[
        Node(attrs=["class:group/status"], children=[private("Running command")]),
        Node("toggle button", "Ran command"),
        Node(attrs=["tag:pre"], children=[private(output)])])])


def tool_labelled(label="Claude used Bash"):
    return Node("article", children=[Node("heading", label, ["class:sr-only"]), Node("toggle button", "Ran 3 commands"),
                                      Node(attrs=["class:group/status"], children=[private("3 steps")])])


def tool_row():
    return Node(attrs=["class:group/message-row"], children=[Node(attrs=["class:group/status"], children=[private("Used a tool")])])


def unattributed():
    """An article with no speaker marker at all: it could be activity, or a prompt that is still mounting."""
    return Node("article", children=[Node(children=[Node("toggle button", "Details")])])


def page_with(children, *, running=True):
    history = Node(children=children)
    feed = Node("panel", "Chat messages", ["xml-roles:feed"], [Node("paragraph", attrs=["class:sr-only"]), history])
    controls = [Node("push button", "Stop")] if running else [Node("push button", "Send")]
    return Node("document web", children=[feed, *controls]), history


def leaf(message):
    return message.children[0].children[0]


with tempfile.TemporaryDirectory(prefix="bridge-turn-activity-") as directory, \
     patch.object(d, "ROOT", Path(directory)), patch.object(d, "confirm_page_context") as confirm:
    cursors = Path(directory) / "reply-cursors"
    context = "a" * 64

    # --- The reported case: a running turn, replies interleaved with tool and command activity -------
    older_prompt, older_reply = human("You said: an earlier task"), row("Reply of an earlier turn")
    for node in (older_prompt, older_reply):
        node.forbidden = True
    prompt = human(attachments=6)          # speaker markers lie far beyond the old 32-node, depth-5 search
    first, second, third = row("First reply."), row("Second reply."), row("Third reply, still being wri")
    page, history = page_with([older_prompt, older_reply, prompt, first, tool_status(), tool_row(), second,
                               tool_labelled(), tool_labelled("Claude is thinking"), third])
    assert d.turn_article_speaker(prompt)[0] == "user"
    assert d.turn_article_speaker(tool_status())[0] == d.turn_article_speaker(tool_labelled())[0] == "activity"
    assert d.reply_in_progress(page)
    running = d.current_turn_reply(page, context)
    assert running["read_status"] == "ready" and running["scope"] == "current_turn", running
    assert running["text"] == "First reply.\n\nSecond reply.\n\nThird reply, still being wri"
    assert running["message_count"] == 3 and not running["partial"] and not running.get("preserved")
    assert len(running["turn_id"]) == 64
    # While Claude keeps writing, the tail grows, more activity arrives, and the turn stays the same turn.
    leaf(third)._name = "Third reply, still being written."
    history.children.append(tool_status("more synthetic output"))
    growing = d.current_turn_reply(page, context)
    assert growing["text"].endswith("Third reply, still being written.") and growing["turn_id"] == running["turn_id"]
    fourth = row("Fourth reply.")
    history.children.extend([fourth, tool_labelled()])
    grown = d.current_turn_reply(page, context)
    assert grown["message_count"] == 4 and grown["text"].endswith("Fourth reply.") and grown["turn_id"] == running["turn_id"]
    assert "earlier turn" not in grown["text"] and "synthetic tool output" not in (cursors / (context + ".json")).read_text()

    # Claude's side under a heading this version does not know: text is read, a row without text is activity.
    labelled = Node("article", children=[Node("heading", "Claude continued", ["class:sr-only"]), paragraph("Reply under a new label.")])
    labelled_page, _ = page_with([human(), row("Before."), labelled, tool_labelled("Claude ran a command")])
    assert d.current_turn_reply(labelled_page, "b" * 64)["text"] == "Before.\n\nReply under a new label."

    # A reply article whose row sits deep inside it, after its own activity, is still a reply.
    deep = Node("article", children=[*[Node(children=[Node("image")]) for _ in range(40)],
                                      Node(children=[Node(children=[Node(children=[Node(children=[Node(children=[Node(children=[
                                          row("Deep reply.")])])])])])])])
    deep_page, _ = page_with([human(), deep])
    assert d.current_turn_reply(deep_page, "c" * 64)["text"] == "Deep reply."

    # --- The human boundary is never weakened ---------------------------------------------------------
    # A prompt stays the boundary even with a status badge on it (for example while it is queued).
    queued = Node("article", children=[Node(attrs=["class:group/status"], children=[private("Queued")]),
                                        Node("heading", "You said: a newer task", ["class:sr-only"]),
                                        Node(attrs=["class:group/bubble"], children=[private("Newer words")])])
    old_reply = row("Old turn reply")
    old_reply.forbidden = True
    boundary_page, _ = page_with([human(), old_reply, queued, row("New turn reply")])
    boundary = d.current_turn_reply(boundary_page, "d" * 64)
    assert boundary["text"] == "New turn reply" and boundary["message_count"] == 1
    # A status marker counts only when the whole article was searched: a bubble may lie beyond the budget.
    bulky = Node("article", children=[Node(attrs=["class:group/status"]), *[Node(children=[Node("image")]) for _ in range(12)],
                                       Node(attrs=["class:group/bubble"], children=[private("Late bubble")])])
    with patch.object(d, "TURN_ARTICLE_NODES", 12):
        assert d.turn_article_speaker(bulky)[0] is None
    assert d.turn_article_speaker(bulky)[0] == "user"
    # Neither a missing speaker nor a "You …" heading is ever taken for Claude's side.
    assert d.turn_article_speaker(unattributed())[0] is None
    assert d.turn_article_speaker(Node("article", children=[paragraph("No speaker marker")]))[0] is None
    assert d.turn_article_speaker(Node("article", children=[Node("heading", "You asked: x", ["class:sr-only"]),
                                                             Node(attrs=["class:group/status"])]))[0] == "user"
    # The shared budget bounds one snapshot however many articles it meets.
    spent = [3]
    assert d.turn_article_speaker(tool_labelled(), spent)[0] == "activity" and spent[0] < 0
    assert d.turn_article_speaker(tool_status(), spent)[0] is None

    # --- A row that really is ambiguous ---------------------------------------------------------------
    turn_context = "e" * 64
    ask, one, two = human(), row("Verified one."), row("Verified two.")
    ambiguous_page, ambiguous_history = page_with([ask, one, two])
    verified = d.current_turn_reply(ambiguous_page, turn_context)
    assert verified["text"] == "Verified one.\n\nVerified two." and not verified.get("preserved")
    cache = cursors / (turn_context + ".json")
    saved = cache.read_bytes()
    unknown, later = unattributed(), row("Written after the unattributed row")
    ambiguous_history.children.extend([unknown, later])
    for node in (leaf(one), leaf(two), leaf(later)):
        node.secret = True      # Nothing is read again, and nothing after the unattributed row is read at all.
    confirm.reset_mock()
    kept = d.current_turn_reply(ambiguous_page, turn_context)
    assert kept["read_status"] == "ready" and kept["text"] == verified["text"] and kept["turn_id"] == verified["turn_id"]
    assert kept["preserved"] is True and kept["partial"] is True and kept["message_count"] == 2
    assert "归属尚未确认" in kept["read_reason"] and "已保留" in kept["read_reason"]
    assert "Written after" not in kept["text"] and cache.read_bytes() == saved, "The cursor is not advanced past an unattributed row"
    assert confirm.call_count == 1, "The session is confirmed before a kept reply is returned"
    # The same holds when the unattributed row sits among the verified ones (it was attributable when they were read).
    ambiguous_history.children.remove(unknown)
    ambiguous_history.children.insert(2, unknown)
    assert d.current_turn_reply(ambiguous_page, turn_context)["text"] == verified["text"]
    ambiguous_history.children.remove(unknown)
    ambiguous_history.children.insert(3, unknown)
    # A session change is still refused: nothing is returned for a page whose identity is not confirmed.
    with patch.object(d, "confirm_page_context", side_effect=d.DesktopError("Context changed")):
        refused = d.current_turn_reply(ambiguous_page, turn_context)
    assert refused["read_status"] == "unavailable" and refused["text"] == ""
    # A verified row that vanished means the kept reply no longer matches what is on screen.
    ambiguous_history.children.remove(one)
    assert d.current_turn_reply(ambiguous_page, turn_context)["read_status"] == "unavailable"
    ambiguous_history.children.insert(1, one)

    # Once the row can be attributed as activity, reading resumes where it stopped: the last verified row is
    # refreshed once (it may have grown) and the rows after it are added.
    leaf(later).secret = leaf(two).secret = False
    unknown.children.insert(0, Node("heading", "Claude used a tool", ["class:sr-only"]))
    resumed = d.current_turn_reply(ambiguous_page, turn_context)
    assert resumed["text"] == "Verified one.\n\nVerified two.\n\nWritten after the unattributed row"
    assert not resumed.get("preserved") and resumed["turn_id"] == verified["turn_id"]

    # If it turns out to be a new prompt instead, the reply is the new turn alone.
    leaf(later).secret = False
    unknown.children[0] = Node("heading", "You said: next task", ["class:sr-only"])
    for node in (one, two):
        node.forbidden = True
    next_turn = d.current_turn_reply(ambiguous_page, turn_context)
    assert next_turn["text"] == "Written after the unattributed row" and next_turn["turn_id"] != verified["turn_id"]
    assert "Verified" not in cache.read_text()

    # With nothing verified for this turn there is nothing to keep: no text, and a status that says what was met.
    fresh_page, _ = page_with([human(), row("Unverified so far."), unattributed(), row("Newest.")])
    nothing = d.current_turn_reply(fresh_page, "f" * 64)
    assert nothing["read_status"] == "unavailable" and nothing["text"] == "" and not nothing.get("preserved")
    assert "归属尚未确认" in nothing["read_reason"] and "toggle button" in nothing["read_reason"]
    assert "Details" not in nothing["read_reason"], "The status describes the row's shape, never its words"
    assert not (cursors / ("f" * 64 + ".json")).exists()

    # --- Older turns and other sessions never reach the reply -------------------------------------------
    # An unattributed row between two turns: the newer rows are not joined to the older turn's reply.
    first_prompt, first_reply = human("You said: turn one"), row("Turn one reply")
    two_turns, two_history = page_with([first_prompt, first_reply])
    session = "1" * 64
    turn_one = d.current_turn_reply(two_turns, session)
    assert turn_one["text"] == "Turn one reply"
    mounting = Node("article", children=[Node(children=[Node("push button", "Edit")])])      # the next prompt, bubble not mounted yet
    newer = row("Turn two reply")
    two_history.children.extend([mounting, newer])
    between = d.current_turn_reply(two_turns, session)
    assert between["text"] == "Turn one reply" and between["turn_id"] == turn_one["turn_id"] and between["preserved"] is True
    assert "Turn two reply" not in between["text"], "Rows after a possible boundary are never added to the kept turn"
    # Without a verified reply for that turn, an older reply is not shown as the current one.
    unseen, _ = page_with([human("You said: turn one"), row("Turn one reply"), Node("article", children=[paragraph("Bare article")]),
                           row("Turn two reply")])
    hidden = d.current_turn_reply(unseen, "2" * 64)
    assert hidden["read_status"] == "unavailable" and hidden["text"] == "" and hidden["turn_id"] == ""
    # The prompt then mounts: only the new turn is returned.
    mounting.children.insert(0, Node(attrs=["class:group/bubble"], children=[private("Turn two words")]))
    first_reply.forbidden = first_prompt.forbidden = True
    turn_two = d.current_turn_reply(two_turns, session)
    assert turn_two["text"] == "Turn two reply" and turn_two["turn_id"] != turn_one["turn_id"] and not turn_two.get("preserved")

    # Another session with the same visible rows has its own cursor: a kept reply never crosses sessions.
    mine, mine_history = page_with([human(), row("Session A reply")])
    assert d.current_turn_reply(mine, "3" * 64)["text"] == "Session A reply"
    mine_history.children.append(unattributed())
    assert d.current_turn_reply(mine, "3" * 64)["preserved"] is True
    other_session = d.current_turn_reply(mine, "4" * 64)
    assert other_session["read_status"] == "unavailable" and other_session["text"] == ""
    assert not (cursors / ("4" * 64 + ".json")).exists()
    # Nor does a cursor of the same session but another turn (another feed or boundary) count.
    twin, twin_history = page_with([human(), row("Session A reply"), unattributed()])
    foreign = d.current_turn_reply(twin, "3" * 64)
    assert foreign["read_status"] == "unavailable" and foreign["text"] == ""

    # An unattributed row with no confirmed prompt before it ties nothing to a turn: no fallback to an older reply.
    loose, _ = page_with([row("Tail of some turn"), unattributed()])
    assert d.current_turn_reply(loose, "5" * 64)["read_status"] == "unavailable"

print("Current turn activity checks passed: running turn with tool/command activity between replies, late and deep speaker "
      "markers, Claude-side labels, boundary kept with status badges and budgets, unattributed row keeps the verified reply "
      "with a status, resumes or resets once attributed, nothing verified shows nothing, older turns and other sessions never leak")
