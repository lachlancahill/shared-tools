"""Project tool-group permissions, checked again on every server-side use."""

from chat_kit import config, constants

NZ_LAW = config.NZ_LAW
PHOTO_OCR = config.PHOTO_OCR
GROUPS = (NZ_LAW, PHOTO_OCR)

# What the project page shows for each group: its label and what the user is agreeing to.
DETAILS = {
    NZ_LAW: (
        "New Zealand law",
        "Cases, legislation and court rules, with citation checks. Checks do not establish "
        "legal correctness. The corpus is a snapshot, not a live citator.",
    ),
    PHOTO_OCR: (
        "Read photos and scanned PDF pages",
        "Lets chats read words in uploaded photos and scanned PDF pages. Each page read is "
        "sent to DeepInfra on a model marked zero retention, and costs about US$0.001. "
        "Readings can contain plausible wrong words, so check names, numbers and citations.",
    ),
}


def available(username: str) -> tuple[str, ...]:
    """Groups this account may enable: those the app offers (both are off unless its
    AppConfig lists them), less any limited to other accounts. Never infer access from
    a loaded skill."""
    limits = constants.TOOL_GROUP_USERS
    return tuple(
        name
        for name in GROUPS
        if config.offers(name) and (name not in limits or username in limits[name])
    )


def enabled(groups: tuple[str, ...], username: str) -> tuple[str, ...]:
    """
    The frozen groups still permitted for this account, in registry order, and the
    groups this app has on in every conversation (`AppConfig.always_on`, 0011 D2).
    """
    wanted = set(groups) | set(config.current().always_on)
    return tuple(name for name in available(username) if name in wanted)


def validate(value: object, username: str) -> tuple[str, ...]:
    """Validate an untrusted project setting; refuse unknown or forbidden groups."""
    if not isinstance(value, list) or any(not isinstance(name, str) for name in value):
        raise ValueError("tool_groups must be a list of group names.")
    if any(name not in available(username) for name in value):
        raise ValueError("A requested tool group is not available to this account.")
    return enabled(tuple(value), username)


def permitted_skills(skills: list[str], groups: tuple[str, ...]) -> list[str]:
    """A conversation's loaded skills, minus any group's skill it may no longer use."""
    return [name for name in skills if name not in GROUPS or name in groups]
