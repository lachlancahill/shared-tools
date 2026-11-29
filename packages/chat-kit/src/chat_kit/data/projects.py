"""
A user's projects: a folder that outlives the conversation (research/0052).

A project is three things. This document - its name and the user's instructions
for it. A workspace in the bucket, `workspaces/project-{id}/`, shared by every
conversation in the project, which is where everything the model keeps lives.
And the conversations themselves, each carrying `project_id`, set when it is
created and never changed.

One subcollection per user (`users/{id}/projects`), like the prompt library:
ownership is where the document lives rather than a field to remember to filter
on.

**Deleting a project deletes everything in it** - its conversations, their
messages and pictures, and the workspace - because a project's files are the
user's private data and "delete" has to mean it. The project document goes last,
so a delete that fails part way leaves something to retry from rather than files
nobody can reach.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from chat_kit import config, constants, workspace_files
from chat_kit.data import conversations
from chat_kit.data.firestore import get_db
from chat_kit.data.users import USERS

logger = logging.getLogger(__name__)

PROJECTS = "projects"


class ProjectLimitReached(Exception):
    """Raised when a user is already at MAX_PROJECTS."""


@dataclass(frozen=True)
class Project:
    id: str
    user_id: str
    name: str
    instructions: str = ""
    updated_at: datetime | None = None
    tool_groups: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Project":
        return cls(
            id=data["id"],
            user_id=data["user_id"],
            name=data.get("name", "Untitled project"),
            instructions=data.get("instructions", ""),
            updated_at=data.get("updated_at"),
            tool_groups=tuple(data.get("tool_groups") or ()),
        )

    @property
    def workspace_id(self) -> str:
        return workspace_files.project_workspace(self.id)

    def as_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "instructions": self.instructions,
            "tool_groups": list(self.tool_groups),
        }


def _collection(user_id: str):
    return get_db().collection(USERS).document(config.chat_owner(user_id)).collection(PROJECTS)


def list_projects(user_id: str) -> list[Project]:
    """This user's projects, most recently worked on first - the sidebar's order."""
    documents = [Project.from_dict(d.to_dict()) for d in _collection(user_id).stream()]
    epoch = datetime.min.replace(tzinfo=UTC)
    return sorted(documents, key=lambda p: p.updated_at or epoch, reverse=True)


def get_project(user_id: str, project_id: str) -> Project | None:
    """The project, or None unless it is this user's."""
    if not workspace_files.SAFE_ID.match(project_id or ""):
        return None
    doc = _collection(user_id).document(project_id).get()
    return Project.from_dict(doc.to_dict()) if doc.exists else None


def create_project(user_id: str, name: str) -> Project:
    """
    Start a project.

    Its workspace is not created here: a GCS prefix exists once something is in
    it, and the first upload or the first command puts something there.
    """
    if len(list_projects(user_id)) >= constants.MAX_PROJECTS:
        raise ProjectLimitReached(f"You can have at most {constants.MAX_PROJECTS} projects.")

    project_id = str(uuid4())
    now = datetime.now(UTC)
    data = {
        "id": project_id,
        "user_id": user_id,
        "name": name.strip()[: constants.MAX_PROJECT_NAME_CHARS] or "Untitled project",
        "instructions": "",
        "created_at": now,
        "updated_at": now,
    }
    _collection(user_id).document(project_id).set(data)
    logger.info("User %s created project %s", user_id, project_id)
    return Project.from_dict(data)


def update_project(
    user_id: str,
    project_id: str,
    *,
    name: str | None = None,
    instructions: str | None = None,
    tool_groups: tuple[str, ...] | None = None,
) -> Project | None:
    """Rename a project or rewrite its instructions. None if it is not this user's."""
    if get_project(user_id, project_id) is None:
        return None

    updates: dict[str, Any] = {"updated_at": datetime.now(UTC)}
    if name is not None:
        updates["name"] = name.strip()[: constants.MAX_PROJECT_NAME_CHARS] or "Untitled project"
    # "" is meaningful: clearing the instructions.
    if instructions is not None:
        updates["instructions"] = instructions.strip()[: constants.MAX_PROJECT_INSTRUCTIONS_CHARS]
    if tool_groups is not None:
        updates["tool_groups"] = list(tool_groups)

    _collection(user_id).document(project_id).update(updates)
    return get_project(user_id, project_id)


def touch(user_id: str, project_id: str) -> None:
    """Move a project to the top of the sidebar: a conversation in it just ran."""
    _collection(user_id).document(project_id).update({"updated_at": datetime.now(UTC)})


def context_for(project: Project) -> dict[str, Any]:
    """
    What a new conversation in this project is told about it, frozen at its start.

    The instructions and the model's own `PROJECT.md`, as they stand right now.
    Stored on the conversation and rendered from there for its whole life
    (prompt.project_layer), because reading the file live would change the
    system prompt whenever the model edited it - and a changed system prompt
    re-prefills the whole conversation at cache-write prices (research/0019).
    The model sees its own edits in its tool results; a new conversation gets the
    new file.
    """
    notes, truncated = workspace_files.read_text(
        project.workspace_id, constants.PROJECT_NOTES_FILE, constants.MAX_PROJECT_NOTES_CHARS
    )
    return {
        "name": project.name,
        "instructions": project.instructions,
        "notes": notes,
        "notes_truncated": truncated,
        "taken_at": datetime.now(UTC),
    }


def delete_project(user_id: str, project_id: str) -> bool:
    """
    Delete a project and everything in it. False if it is not this user's.

    Conversations first (each through `delete_conversation`, which also stops a
    turn still running in it and deletes its pictures), then the workspace, then
    the project. A storage failure is raised, not logged and passed over as it is
    for a single conversation: the project still exists then, and deleting it
    again finishes the job, where a "deleted" project with its files still in
    the bucket would be exactly the privacy failure this exists to prevent.
    """
    project = get_project(user_id, project_id)
    if project is None:
        return False

    in_project = conversations.list_conversations(user_id, project_id=project_id, limit=None)
    for conversation in in_project:
        conversations.delete_conversation(conversation.id, user_id)

    removed = workspace_files.delete_workspace(project.workspace_id)
    _collection(user_id).document(project_id).delete()
    logger.info(
        "User %s deleted project %s: %d conversation(s), %d file(s)",
        user_id,
        project_id,
        len(in_project),
        removed,
    )
    return True
