"""
Who is asking, for the tools that record or store something.

In a module of its own rather than in the package's `__init__`, because the tool
implementations need it and the package's `__init__` imports *them* - a tool
importing `ToolContext` from its own package would be a cycle. Re-exported from
`chat_kit.tools`, so every existing import site is unchanged.
"""

from dataclasses import dataclass, field

from chat_kit import constants
from chat_kit.llm.base import ImageContent
from chat_kit.tools.web_memory import WebMemory


@dataclass(frozen=True)
class ToolContext:
    """
    Read in request scope and passed down, because the SSE generator outlives
    `current_user` - by the time a tool runs there is no request-local user to
    look at.

    `workspace_id` is the key of the workspace the code tools read and write,
    which is what keeps one conversation's files invisible to another. It is the
    conversation's own id, unless the conversation belongs to a project, whose
    conversations share one (research/0052) - see `Conversation.workspace_id`.
    """

    user_id: str
    username: str
    conversation_id: str
    workspace_id: str = ""
    # Files the model has handed to the user, waiting to be put in the timeline.
    #
    # A queue, not a record: `share_file` appends to it and the tool loop drains
    # it after every call (turn.py). It exists because a tool returns
    # prose, and prose is all the *model* needs - but the browser needs a
    # download card, and the stored message needs a segment so the card is still
    # there when the conversation is reopened. Sniffing the returned string for
    # that would be the alternative, and it would break the first time the
    # wording changed.
    #
    # Mutable on a frozen dataclass, which is allowed and is the point: freezing
    # stops the identity being reassigned, not the queue being used.
    shared: list[dict] = field(default_factory=list)
    # A one-shot token, taken by the first code tool call of the turn, which asks
    # the sandbox to re-read the workspace from GCS before it runs.
    #
    # It is needed because the sandbox caches the workspace on local disk and
    # only hydrates when the directory is absent - so a warm instance would never
    # see a file the app staged there since, and its next push, which mirrors
    # deletions, would delete that file from GCS. Once per turn rather than once
    # per call because hydration is a real cost and everything after the first
    # call is the model's own work, which the instance already has.
    #
    # A list for the same reason as `shared`: this dataclass is frozen, so a
    # one-shot has to be something that can be emptied rather than reassigned.
    refresh: list[bool] = field(default_factory=lambda: [True])
    # How many web_search calls this turn has left, as a one-element list for the
    # same frozen-dataclass reason. The cap stops a failed search from becoming
    # a self-inflicted rate-limit DoS of the next one (research/0028). Read and
    # decremented by tools/search.py.
    searches_remaining: list[int] = field(default_factory=lambda: [constants.MAX_SEARCHES_PER_TURN])
    # How many photos this turn may still read, for the same reason. Read and
    # decremented by tools/photo.py and tools/pdf.py (PDF page inference shares it).
    photo_reads_remaining: list[int] = field(
        default_factory=lambda: [constants.MAX_PHOTO_READS_PER_TURN]
    )
    # What the two web tools have already done this turn: pages read, and hosts
    # that refused them. Both tools consult it before making a call and record
    # into it after, which stops the model rediscovering a block one path at a
    # time. See tools/web_memory.py for why refusals are per tool rather than
    # per host, and research/debug/2026-08-23 for the conversation that measured
    # the cost of not having it.
    #
    # A plain object rather than a one-element list: it is mutated in place, so
    # the frozen dataclass never needs it reassigned.
    web: WebMemory = field(default_factory=WebMemory)
    # The skills this conversation has loaded (research/0039). Seeded from the
    # conversation document in request scope and appended to by `load_skill`, so
    # a tool the skill carries is callable in the very next iteration of the same
    # turn - before the next turn's system prompt carries the body. A list for
    # the same frozen-dataclass reason as `shared`.
    skills: list[str] = field(default_factory=list)
    # What the tools themselves have spent this turn, in dollars (research/0040).
    # Until image generation nothing a tool did cost money directly; the
    # generate_image tool is billed per call by its provider, and that has to
    # reach the same three places a model call's cost does - the message, the
    # user's usage and the spend cap. The stream route drains this into each
    # message it persists. A list for the frozen-dataclass reason above.
    charges: list[float] = field(default_factory=list)
    # Whether the model running this turn can see images - its
    # `supports_images`, read in request scope. A tool that makes a picture
    # attaches it to its result only when this is set: a picture sent to a
    # model that cannot see it is an error from the provider, not a no-op
    # (research/0038), and for a model that can, the picture is how it checks
    # its own work (research/0041).
    images_visible: bool = False
    # Pictures to go back to the model with the result of the tool now
    # running. Appended by generate_image, drained by `run_tool` into the
    # ToolResult - the tool returns prose, and the picture cannot ride in a
    # string. A list for the frozen-dataclass reason above.
    returned_images: list[ImageContent] = field(default_factory=list)
    # Set by `fail` when the tool now running did not do what it was asked.
    # Cleared and drained by `run_tool`. A list for the frozen-dataclass reason.
    failures: list[bool] = field(default_factory=list)
    # The web addresses the tool now running showed the model, as
    # {url, title, kind, status}: `kind` is "search" for a result's title and
    # extract, "open" for a page it read (research/0075, D18). Drained after each
    # call like `shared`, and kept on the call's segment, which is how an answer's
    # links are told apart: opened, seen in results, or from memory.
    sources: list[dict] = field(default_factory=list)
    # Resolved from the owned conversation and the current per-group limits,
    # never from model arguments or a caller-supplied skills list.
    tool_groups: tuple[str, ...] = ()
    read_ids: set[str] = field(default_factory=set)
    legal_messages: list[dict] = field(default_factory=list)
    # How many cards of each kind this answer has made, behind `place` (shared-tools
    # 0016). Cleared where the answer is: a queued follow-up splits the turn, and the
    # next answer counts from one again.
    placed: dict[str, int] = field(default_factory=dict)

    def fail(self, message: str) -> str:
        """
        Say that this call did not do what it was asked, and return what to tell
        the model about it. The model reads the words; the timeline reads the
        flag, so nothing has to recognise an error by its wording (research/0014).
        """
        self.failures.append(True)
        return message

    def place(self, kind: str) -> str:
        """
        The next reference of `kind` in this answer: "chart:1", then "chart:2".

        A tool that makes a card the answer should place puts this on its segment as
        `ref` and tells the model to write `[chart:1]` where the card belongs; the page
        moves the card there (shared-tools 0016). Numbered per answer, as the model
        reads its own turn.
        """
        self.placed[kind] = self.placed.get(kind, 0) + 1
        return f"{kind}:{self.placed[kind]}"

    def __post_init__(self):
        # A conversation outside a project is its own workspace. Set here, once,
        # so every caller that names only a conversation gets that and no code
        # downstream has to choose between the two ids.
        if not self.workspace_id:
            object.__setattr__(self, "workspace_id", self.conversation_id)
