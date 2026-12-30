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

    # --- Output and file-change cards ---------------------------------------------------------------------
    def file_card(kind):
        # Only a card announced as Claude's is read; the text of every other shape must never be touched.
        words = (lambda value: Node("static", value)) if kind == "labelled article" else private
        files = Node("list", children=[Node("list item", children=[words("src/synthetic_module.py +12 −3")])])
        diff = Node(attrs=["tag:pre"], children=[words("+ synthetic added line")])
        controls = Node("tool bar", children=[Node("push button", "View changes"), Node("push button", "Open")])
        if kind == "labelled article":          # an article announced to screen readers as Claude's
            return Node("article", children=[Node("heading", "Claude edited 2 files", ["class:sr-only"]), files, diff, controls])
        if kind == "status article":            # an article that carries Code's tool status
            return Node("article", children=[Node(attrs=["class:group/status"], children=[private("2 files changed")]), files, diff, controls])
        if kind == "row":                       # a card inside a message row, with no reply text of its own
            return Node(attrs=["class:group/message-row"], children=[Node(attrs=["class:group/status"], children=[private("2 files changed")]), controls])
        if kind == "section":                   # a plain container between the rows
            return Node(children=[Node(children=[Node("toggle button", "2 files changed"), controls])])
        return Node("article", children=[Node(children=[Node("toggle button", "2 files changed"), files, diff, controls])])   # unfamiliar

    for kind in ("labelled article", "status article", "row", "section"):
        card_prompt = human(attachments=2)
        cards, _ = page_with([human("You said: an older task"), row("Older reply"), card_prompt, row("Reply before the card."),
                              tool_status(), file_card(kind), row("Reply after the card."), file_card(kind)])
        read = d.current_turn_reply(cards, format(ord(kind[0]), "x") * 32)
        assert read["read_status"] == "ready" and not read["partial"] and not read.get("preserved") and not read.get("provisional"), (kind, read)
        assert "Older reply" not in read["text"], kind
        if kind == "labelled article":
            # Announced as Claude's and holding text of its own: its content belongs to the reply, in place.
            listed = "• src/synthetic_module.py +12 −3\n+ synthetic added line"
            assert read["text"] == "Reply before the card.\n\n" + listed + "\n\nReply after the card.\n\n" + listed, read["text"]
            assert read["code_blocks"] == ["+ synthetic added line"] * 2
        else:
            assert read["text"] == "Reply before the card.\n\nReply after the card." and read["message_count"] == 2, (kind, read)

    # A card of a shape this version cannot attribute is never guessed at, and never blanks the panel:
    # in the middle of the turn the replies after it are shown; at its end, the replies before it.
    card_context = "6" * 64
    before_card, after_card, card = row("Reply before the card."), row("Reply after the card."), file_card("unfamiliar")
    old_turn = [human("You said: an older task"), row("Older reply")]
    for node in old_turn:
        node.forbidden = True
    unfamiliar, unfamiliar_history = page_with([*old_turn, human(), before_card, card])
    at_end = d.current_turn_reply(unfamiliar, card_context)
    assert at_end["read_status"] == "ready" and at_end["text"] == "Reply before the card." and at_end["preserved"] is True
    assert at_end["partial"] and "归属尚未确认" in at_end["read_reason"] and "toggle button" in at_end["read_reason"]
    assert "2 files changed" not in at_end["read_reason"] and "synthetic_module" not in at_end["read_reason"], "Shape only, never its words"
    unfamiliar_history.children.append(after_card)
    leaf(before_card).secret = True
    in_middle = d.current_turn_reply(unfamiliar, card_context)
    assert in_middle["text"] == "Reply after the card." and in_middle["provisional"] is True and in_middle["partial"]
    assert in_middle["turn_id"] != at_end["turn_id"] and "之后" in in_middle["read_reason"]
    more = row("One more reply.")
    unfamiliar_history.children.append(more)
    assert d.current_turn_reply(unfamiliar, card_context)["text"] == "Reply after the card.\n\nOne more reply."
    # A new prompt after it starts a new turn as always.
    unfamiliar_history.children.extend([human("You said: the next task"), row("Next turn reply.")])
    for node in (after_card, more, card):
        node.forbidden = True
    assert d.current_turn_reply(unfamiliar, card_context)["text"] == "Next turn reply."

    # --- A row that really is ambiguous ---------------------------------------------------------------
    turn_context = "e" * 64
    ask, one, two = human(), row("Verified one."), row("Verified two.")
    ambiguous_page, ambiguous_history = page_with([ask, one, two])
    verified = d.current_turn_reply(ambiguous_page, turn_context)
    assert verified["text"] == "Verified one.\n\nVerified two." and not verified.get("preserved")
    cache = cursors / (turn_context + ".json")
    # It appears at the end of the turn: the reply verified for this same turn stays, with a status.
    unknown = unattributed()
    ambiguous_history.children.append(unknown)
    leaf(one).secret = True       # an already verified row is not read again; only the last one may have grown
    confirm.reset_mock()
    kept = d.current_turn_reply(ambiguous_page, turn_context)
    assert kept["read_status"] == "ready" and kept["text"] == verified["text"] and kept["turn_id"] == verified["turn_id"]
    assert kept["preserved"] is True and kept["partial"] is True and kept["message_count"] == 2
    assert "归属尚未确认" in kept["read_reason"] and "已保留" in kept["read_reason"]
    assert confirm.call_count == 1, "The session is confirmed before a kept reply is returned"
    # A session change is still refused: nothing is returned for a page whose identity is not confirmed.
    with patch.object(d, "confirm_page_context", side_effect=d.DesktopError("Context changed")):
        refused = d.current_turn_reply(ambiguous_page, turn_context)
    assert refused["read_status"] == "unavailable" and refused["text"] == ""
    # A reply then arrives after it. Whatever the row is, that reply is in the newest turn; the earlier
    # rows are not joined to it, because the row may be a new prompt.
    later = row("Written after the unattributed row")
    ambiguous_history.children.append(later)
    leaf(two).secret = True
    newest = d.current_turn_reply(ambiguous_page, turn_context)
    assert newest["text"] == "Written after the unattributed row" and newest["provisional"] is True
    assert newest["turn_id"] != verified["turn_id"] and "Verified" not in newest["text"] and "Verified" not in cache.read_text()

    # Once the row can be attributed as activity, the whole turn is read again from its confirmed prompt.
    leaf(one).secret = leaf(two).secret = False
    unknown.children.insert(0, Node("heading", "Claude used a tool", ["class:sr-only"]))
    resumed = d.current_turn_reply(ambiguous_page, turn_context)
    assert resumed["text"] == "Verified one.\n\nVerified two.\n\nWritten after the unattributed row"
    assert not resumed.get("preserved") and not resumed.get("provisional") and resumed["turn_id"] == verified["turn_id"]

    # If it turns out to be a new prompt instead, the reply is the new turn alone.
    unknown.children[0] = Node("heading", "You said: next task", ["class:sr-only"])
    for node in (one, two):
        node.forbidden = True
    next_turn = d.current_turn_reply(ambiguous_page, turn_context)
    assert next_turn["text"] == "Written after the unattributed row" and next_turn["turn_id"] not in (verified["turn_id"], newest["turn_id"])
    assert "Verified" not in cache.read_text()

    # A reply article verified earlier that cannot be attributed for a moment (it is re-rendering): the reply
    # verified for this same turn is kept as it was, and nothing is read.
    chat_context = "7" * 64
    first_article = Node("article", children=[Node("heading", "Claude responded", ["class:sr-only"]), paragraph("Chat part one.")])
    second_article = Node("article", children=[Node("heading", "Claude responded", ["class:sr-only"]), paragraph("Chat part two.")])
    chat_page, chat_history = page_with([human(), first_article, second_article])
    chat = d.current_turn_reply(chat_page, chat_context)
    assert chat["text"] == "Chat part one.\n\nChat part two."
    heading = second_article.children.pop(0)
    for article in (first_article, second_article):
        article.children[-1].children[0].secret = True
    saved = (cursors / (chat_context + ".json")).read_bytes()
    held = d.current_turn_reply(chat_page, chat_context)
    assert held["text"] == chat["text"] and held["preserved"] is True and held["turn_id"] == chat["turn_id"]
    assert (cursors / (chat_context + ".json")).read_bytes() == saved, "The cursor is not rewritten from an unverified state"
    # A verified row that vanished means the kept reply no longer matches what is on screen.
    chat_history.children.remove(first_article)
    assert d.current_turn_reply(chat_page, chat_context)["read_status"] == "unavailable"
    chat_history.children.insert(1, first_article)

    # --- Older turns and other sessions never reach the reply -------------------------------------------
    # Another session is never given this session's kept reply: it gets only what its own page verifies now,
    # the part before the unattributed row, and never "part two", which exists only in this session's cursor.
    first_article.children[-1].children[0].secret = False
    other_session = d.current_turn_reply(chat_page, "4" * 64)
    assert other_session["text"] == "Chat part one." and other_session["preserved"] is True
    assert other_session["turn_id"] != chat["turn_id"] and "part two" not in other_session["text"]
    # Not even when this session's cursor file is put under the other session's name.
    (cursors / ("4" * 64 + ".json")).write_bytes(saved)
    crossed = d.current_turn_reply(chat_page, "4" * 64)
    assert crossed["text"] == "Chat part one." and "part two" not in crossed["text"]
    (cursors / ("4" * 64 + ".json")).unlink()
    # Nor does a cursor of the same session but another turn count: same words, another conversation state.
    twin_article = Node("article", children=[paragraph("Chat part one.")])
    twin, _ = page_with([human(), twin_article])
    assert d.current_turn_reply(twin, chat_context)["read_status"] == "unavailable"
    second_article.children.insert(0, heading)

    # An unattributed row between two turns: the newer reply is never joined to the older turn's reply.
    first_prompt, first_reply = human("You said: turn one"), row("Turn one reply")
    two_turns, two_history = page_with([first_prompt, first_reply])
    session = "1" * 64
    turn_one = d.current_turn_reply(two_turns, session)
    assert turn_one["text"] == "Turn one reply"
    mounting = Node("article", children=[Node(children=[Node("push button", "Edit")])])      # the next prompt, bubble not mounted yet
    newer = row("Turn two reply")
    two_history.children.extend([mounting, newer])
    first_reply.forbidden = first_prompt.forbidden = True      # the older turn is not even looked at
    between = d.current_turn_reply(two_turns, session)
    assert between["text"] == "Turn two reply" and between["provisional"] is True and between["turn_id"] != turn_one["turn_id"]
    # The prompt then mounts: still only the new turn, now under its confirmed identity.
    mounting.children.insert(0, Node(attrs=["class:group/bubble"], children=[private("Turn two words")]))
    turn_two = d.current_turn_reply(two_turns, session)
    assert turn_two["text"] == "Turn two reply" and not turn_two.get("provisional") and not turn_two.get("preserved")
    assert turn_two["turn_id"] not in (turn_one["turn_id"], between["turn_id"])
    # A prompt that is still mounting with no reply after it: the previous turn's reply is shown only as
    # what it is, the verified reply before the unattributed row, under that turn's own identity.
    first_reply.forbidden = first_prompt.forbidden = False
    waiting, waiting_history = page_with([human("You said: turn one"), row("Turn one reply"),
                                          Node("article", children=[Node(children=[Node("push button", "Edit")])])])
    shown = d.current_turn_reply(waiting, "2" * 64)
    assert shown["text"] == "Turn one reply" and shown["preserved"] is True and shown["partial"] and "归属尚未确认" in shown["read_reason"]

    # With nothing after the row and nothing before it, nothing is shown, and the status names its shape.
    fresh_page, _ = page_with([human(), unattributed()])
    nothing = d.current_turn_reply(fresh_page, "f" * 64)
    assert nothing["read_status"] == "unavailable" and nothing["text"] == "" and not nothing.get("preserved")
    assert "归属尚未确认" in nothing["read_reason"] and "toggle button" in nothing["read_reason"]
    assert "Details" not in nothing["read_reason"], "The status describes the row's shape, never its words"
    assert not (cursors / ("f" * 64 + ".json")).exists()

    # An unattributed row with no confirmed prompt before it ties nothing to a turn: no fallback to an older reply.
    loose, _ = page_with([row("Tail of some turn"), unattributed()])
    assert d.current_turn_reply(loose, "5" * 64)["read_status"] == "unavailable"

print("Current turn activity checks passed: running turn with tool/command activity between replies, output and file-change "
      "cards in five shapes, late and deep speaker markers, Claude-side labels, boundary kept with status badges and budgets, "
      "an unattributed row shows only the side that is certain (after it, or the verified part before it) with a status, "
      "resumes or resets once attributed, nothing certain shows nothing, older turns and other sessions never leak")
