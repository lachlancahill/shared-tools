"""
The streaming chat endpoint, and the three small ones around a running turn.

`chat` resolves everything that needs the request context and hands a
`chat_kit.turn.Turn` over to be streamed as Server-Sent Events. The turn itself
- the model call and the tool loop - lives in `turn.py`; this module is the HTTP
side of it. See `turn.py` for why generation happens inside the request.
"""

import logging

from flask import Blueprint, Response, abort, jsonify, request, stream_with_context
from flask_login import current_user, login_required

from chat_kit import attachments, config, constants, images, naming, skills, tool_groups, uploads
from chat_kit.data import conversations, live, projects
from chat_kit.data.users import User
from chat_kit.llm import ChatMessage, get_model
from chat_kit.prompt import build_system_prompt
from chat_kit.skills import ATTACHMENTS
from chat_kit.tools import ToolContext, tools_for
from chat_kit.turn import Turn, fits_context, offered, sse

logger = logging.getLogger(__name__)

stream_bp = Blueprint("stream", __name__)

NEW_CONVERSATION_ID = "new"


def _error(message: str) -> Response:
    """A stream that is one error frame: a refusal before any work is done."""
    return Response(sse("error", {"message": message}), mimetype="text/event-stream")


@stream_bp.route("/api/chat", methods=["POST"])
@login_required
def chat() -> Response:
    """
    Send a message and stream the reply.

    Everything needing the request context is resolved here, before the turn
    starts, because the turn outlives the parts of the request that are safe to
    touch.
    """
    payload = request.get_json(silent=True) or {}
    user: User = current_user

    if user.is_over_cap:
        return _error("You have reached your usage limit.")

    message = (payload.get("message") or "").strip()
    # The conversation's workspace does not exist until the conversation does,
    # so the files are resolved here and committed after it is created.
    file_refs = uploads.references(payload.get("files") or [])
    # Long pastes, which the composer shows as files. The user's own words, sent
    # whole whether or not the code environment is on (research/0075, D19).
    pastes = [str(text) for text in payload.get("pastes") or [] if str(text).strip()]

    # Emptiness is decided on what the user actually supplied, before the
    # attachments are rendered. Rendering always produces text - an unreadable
    # file still contributes a note saying so - and checking afterwards is how
    # attaching a single PDF with no typed message used to end the request with
    # "Message is empty." and a blank assistant bubble. See research/0023.
    # An edit sent with no words keeps the original's attachments, checked below.
    if not message and not file_refs and not pastes and not payload.get("edit_message_id"):
        return _error("Message is empty.")
    size = sum(len(text.encode("utf-8")) for text in (message, *pastes))
    if size > constants.MAX_MESSAGE_BYTES:
        return _error(
            f"This message is {size / 1000:,.0f} KB, and the most one can hold is "
            f"{constants.MAX_MESSAGE_BYTES / 1000:,.0f} KB. Attach the text as a file instead."
        )

    model = get_model(payload.get("model_id") or "")
    temperature = float(payload.get("temperature") or constants.DEFAULT_TEMPERATURE)
    # The user's half of the system prompt. What is stored and remembered is this
    # half alone; the app's preamble is joined on at call time, so improving it
    # takes effect on every existing conversation - see chat_kit/prompt.py.
    system_prompt = (payload.get("system_prompt") or "").strip()
    # "" means "this model's own default"; stream_completion drops anything the
    # model does not accept rather than letting the provider 400. What the user
    # chose is remembered as chosen, Default included, so a model whose default
    # later changes opens on the new one.
    chosen_effort = (payload.get("effort") or "").strip()
    if chosen_effort not in model.supported_efforts:
        chosen_effort = ""
    effort = chosen_effort or model.default_effort
    # Which of the two fixed tool lists this conversation gets. Only ever the
    # model's own tools are affected; the toggle exists because the tool list
    # sits at the front of the cached prompt prefix, so a conversation that never
    # runs code should not pay for four tool definitions on every request.
    code_enabled = bool(payload.get("code_enabled") or config.current().code_always) and bool(
        constants.SANDBOX_BASE_URL
    )

    conversation_id = payload.get("conversation_id") or NEW_CONVERSATION_ID
    is_new = conversation_id == NEW_CONVERSATION_ID

    # Which project, if any. Only read for a new conversation: a conversation's
    # project is fixed when it is created (research/0052), so for an existing one
    # the stored value is the answer and the payload is ignored.
    project = None
    if is_new and payload.get("project_id"):
        project = projects.get_project(user.id, str(payload["project_id"]))
        if project is None or not constants.PROJECTS_AVAILABLE:
            return _error("Project not found.")
    elif not is_new:
        conversation = conversations.get_conversation(conversation_id, user.id)
        if conversation is None:
            return _error("Conversation not found.")
        if conversation.project_id:
            project = projects.get_project(user.id, conversation.project_id)
            if project is None:
                return _error("This conversation's project has been deleted.")

    if project is not None:
        # A project *is* a workspace, so its conversations always have the code
        # environment - and so need a model that can call tools. Refused here,
        # before anything is written, rather than answered by a model that can
        # see none of the project's files.
        if not model.supports_tools:
            return _error(
                f"{model.display_name} cannot use tools, which a project needs to reach its "
                "files. Pick another model."
            )
        code_enabled = True
        # One turn per project: its conversations share a workspace, and the
        # sandbox's sync assumes one writer at a time.
        current = None if is_new else conversation_id
        if live.busy_in_project(project.id, current or ""):
            return _error(
                "Another chat in this project is still working. Wait for it to finish, or "
                "stop it, before starting another."
            )

    # The skills a new chat starts with (shared-tools 0010): a page that opens a chat for
    # a purpose - a subject's framework, a debrief - names them, and they are loaded as if
    # the model had loaded them, so its first answer already follows them. Only skills
    # this chat could load itself.
    starting_skills: tuple[str, ...] = ()
    if is_new and payload.get("skills"):
        groups = tool_groups.enabled(project.tool_groups, user.username) if project else ()
        loadable = {skill.name for skill in skills.visible(groups, user.id)}
        asked = payload["skills"]
        if not isinstance(asked, list) or not all(name in loadable for name in asked):
            return _error("This chat was started with a skill that does not exist.")
        starting_skills = tuple(dict.fromkeys(asked))

    # Editing a message replaces it and everything after it (research/0054). All
    # of it is checked here, before anything is written; the cut itself waits
    # until the turn is certain to start, so a refusal below loses nothing.
    edited = None
    if payload.get("edit_message_id"):
        if is_new:
            return _error("Conversation not found.")
        # A running turn is still writing below the message being replaced, and
        # would carry on writing into the thread the edit just cut.
        if live.get(conversation.id) is not None:
            return _error("Wait for this answer to finish, or stop it, before editing.")
        # The edit keeps the original's attachments, so it takes no new ones.
        if file_refs or pastes:
            return _error("Files cannot be added to an edited message.")
        edited = conversations.get_message(conversation.id, str(payload["edit_message_id"]))
        # A migrated message can lack a time, and without one there is no place
        # in the thread to cut.
        if edited is None or edited["role"] != "user" or edited.get("created_at") is None:
            return _error("That message can no longer be edited.")
        if not message and not attachments.with_attachments_of(edited["content"], ""):
            return _error("Message is empty.")

    project_context = None
    if is_new and project is not None:
        # What this conversation is told about its project, frozen now. A read
        # that fails refuses the turn rather than carrying on without the notes:
        # a model told there is no PROJECT.md would start a new one over the old.
        try:
            project_context = projects.context_for(project)
        except Exception:
            logger.exception("Could not read the notes of project %s", project.id)
            return _error("Could not read this project's files just now. Try again.")

    if is_new:
        title_prompt = naming.opening_words(
            message or " ".join(pastes), [ref.name for ref in file_refs]
        )
        # A chat an app started with a name of its own (shared-tools 0018: the clinic
        # app's one-on-one pack, named by its person and period) keeps it; the namer
        # would summarise a question that starts the same way every time.
        title = " ".join(str(payload.get("title") or "").split())
        conversation = conversations.create_conversation(
            user_id=user.id,
            name=naming.initial_name(title or title_prompt),
            system_prompt=system_prompt,
            temperature=temperature,
            model_id=model.id,
            effort=effort,
            code_enabled=code_enabled,
            project_id=project.id if project else None,
            project_context=project_context,
            tool_groups=tool_groups.enabled(project.tool_groups, user.username) if project else (),
            title_prompt=None if title else title_prompt,
            skills=starting_skills,
        )
    else:
        conversations.update_conversation_settings(
            conversation,
            system_prompt=system_prompt,
            temperature=temperature,
            # A send from a stale picker must not undo someone else's model choice.
            effort=effort if model.id == get_model(conversation.model_id).id else None,
            code_enabled=code_enabled,
        )

    user.remember_settings(temperature, system_prompt, model.id, chosen_effort)
    if project is not None:
        projects.touch(user.id, project.id)

    # Resolved here rather than before the conversation is resolved, because
    # committing an upload and keeping the images need the conversation's
    # workspace - a new conversation does not have one until it is created.
    # Nothing in here raises: an attachment that could not be read, moved or
    # kept comes back as a note on the file (research/0023, 0038, 0069).
    files = uploads.take(
        file_refs,
        user_id=user.id,
        workspace_id=conversation.workspace_id,
        stage_files=code_enabled,
    )
    rendered = attachments.render(
        message,
        files,
        conversation_id=conversation.id,
        workspace_id=conversation.workspace_id,
        # Off for a conversation with no code environment: there would be
        # nothing able to open the file, and a preview of a file nobody can read
        # is worse than the text.
        stage_files=code_enabled,
        images_visible=model.supports_images,
        pastes=pastes,
    )
    message = rendered.content
    image_records = rendered.records()
    if edited is not None:
        message = attachments.with_attachments_of(edited["content"], message)
        image_records = edited.get("images", [])

    # Read history *before* the new message is written, so it isn't duplicated
    # (once as history, once as the live turn). The read stays here in request
    # scope; the *write* happens inside the turn - see Turn.run.
    #
    # Images ride along only for a model that can see them. The images are kept
    # regardless, and the note in the text says which way this went, so a model
    # without them is told rather than left to guess (research/0038).
    # A past turn's tool calls are replayed (research/0074, R2), under the names
    # this turn's request carries and no others.
    history = conversations.get_context_messages(
        conversation.id,
        include_images=model.supports_images,
        offered=offered(model, tools_for(code_enabled)),
        before=edited["created_at"] if edited is not None else None,
    )
    live_images: tuple = ()
    if model.supports_images and edited is not None:
        # The edited turn's pictures are already kept; read back like history.
        live_images = tuple(
            image
            for record in image_records
            if (image := images.load(conversation.id, record["name"])) is not None
        )
    elif model.supports_images:
        live_images = tuple(image.content() for image in rendered.images)
    history.append(ChatMessage(role="user", content=message, images=live_images))

    # The skills this conversation has loaded, plus the one the app loads on the
    # model's behalf: a message carrying a file gets the `attachments` skill,
    # because the app is the one wrapping the file and knows before the model
    # could - so the round trip a model-side load would cost is pure waste. It is
    # recorded exactly as a model-side load is, and persists the same way. See
    # research/0039.
    groups = tool_groups.enabled(conversation.tool_groups, user.username)
    loaded_skills = tool_groups.permitted_skills(list(conversation.skills), groups)
    if file_refs and ATTACHMENTS not in loaded_skills:
        conversations.add_skill(conversation.id, ATTACHMENTS)
        loaded_skills.append(ATTACHMENTS)

    # What the tools that write anything need to know about who is asking. Read
    # here, in request scope, because the turn outlives current_user.
    tool_context = ToolContext(
        user_id=user.id,
        username=user.username,
        conversation_id=conversation.id,
        workspace_id=conversation.workspace_id,
        skills=loaded_skills,
        images_visible=model.supports_images,
        tool_groups=groups,
        legal_messages=conversations.get_messages(
            conversation.id, before=edited["created_at"] if edited is not None else None
        )
        if tool_groups.NZ_LAW in groups
        else [],
    )
    # Fixed for the turn. A skill the model loads mid-turn arrives as a tool
    # result and is in the system prompt from the *next* turn; rebuilding this
    # now would invalidate the cached prefix mid-turn and say everything twice.
    full_system_prompt = build_system_prompt(
        system_prompt,
        code_enabled=code_enabled,
        skills=loaded_skills,
        project=conversation.project_context,
        tool_groups=groups,
        profile=user.profile,
        user_id=user.id,
    )

    # The whole conversation is sent (research/0046), so the one thing that
    # bounds it is the model's window. Asked here, before anything is written or
    # spent: past this point the answer is paid for, and a provider 400 halfway
    # through it is the failure this refusal exists to prevent. Another model's
    # window may be larger, which is why the message names this one.
    if not fits_context(model, full_system_prompt, history):
        logger.warning(
            "Conversation %s is too long for %s; refusing the turn", conversation.id, model.id
        )
        return _error(
            f"This conversation is too long for {model.display_name} to read. Start a new "
            "conversation, or switch to a model with a larger context window."
        )

    if edited is not None:
        conversations.delete_messages_from(conversation.id, edited["created_at"])

    turn = Turn(
        conversation=conversation,
        is_new=is_new,
        user_id=user.id,
        model=model,
        system_prompt=full_system_prompt,
        history=history,
        message=message,
        image_records=image_records,
        temperature=temperature,
        effort=effort,
        tools=tools_for(code_enabled),
        tool_context=tool_context,
        # Headroom against the spend cap, captured once. The loop compares its
        # own running cost against this rather than re-reading the user each
        # iteration. A cap of 0 means no cap.
        remaining_cap=user.usage_cap - user.estimated_cost if user.usage_cap else None,
    )

    return Response(
        stream_with_context(turn.run()),
        mimetype="text/event-stream",
        headers={
            # Tell any intermediary not to buffer, or the stream arrives as one
            # lump at the end and the whole point is lost.
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@stream_bp.route("/api/chat/<conversation_id>/queue", methods=["POST"])
@login_required
def queue(conversation_id: str):
    """
    Hand a message to the turn that is already streaming.

    The browser cannot change the body of a POST that is already in flight, and
    there is no process-local state to write to - a second Cloud Run instance is
    serving this request as often as not. So the follow-up goes to the one place
    both requests can see, and the running generator picks it up at its next
    loop boundary. See research/0029.

    Nothing here writes a message. The generator does that, after it has closed
    the assistant message the follow-up interrupted, because that is the only
    order in which the two end up the right way round in the transcript. If the
    stream dies before the follow-up is collected, the record simply expires
    unread: the browser puts those words back in the composer when a stream ends
    undelivered, and take_queued discards anything older than the stream reading
    it.

    Text only - an attachment would have to be staged before it could be queued,
    which is a lot of machinery for "one more thought while it works".
    """
    payload = request.get_json(silent=True) or {}
    message = (payload.get("message") or "").strip()
    if not message:
        return jsonify({"error": "Message is empty."}), 400

    # 404 rather than 403 for someone else's conversation, matching the rest of
    # the API: a prober learns nothing about which ids exist.
    if conversations.get_conversation(conversation_id, current_user.id) is None:
        abort(404)

    entry_id = conversations.queue_message(conversation_id, message)
    if entry_id is None:
        return jsonify({"error": "Too many messages are already queued."}), 429

    return jsonify({"queued": True, "id": entry_id})


@stream_bp.route("/api/chat/<conversation_id>/stop", methods=["POST"])
@login_required
def stop(conversation_id: str):
    """
    End the turn that is streaming in this conversation, at its next checkpoint.

    Closing the connection used to be the stop, and on Cloud Run it never was:
    the container is not told the browser went away, so the model finished the
    answer and billed it while the button claimed otherwise (research/0044). Now
    the running generator is told through Firestore, persists what it has, and
    ends its stream with a `done` frame like any other turn - so what the user
    sees after a stop is what was saved.

    The generator hears it at the model's next event, and a model can be silent
    for minutes while it reasons or a tool runs. The browser therefore waits a
    few seconds for the `done` frame and then lets the stream go; the turn still
    stops, and stores, when it next hears (debug/2026-10-28).

    `stopped` is False when there was no live turn to stop - it has just ended -
    and the browser closes its connection instead.
    """
    if conversations.get_conversation(conversation_id, current_user.id) is None:
        abort(404)
    return jsonify({"stopped": live.stop(conversation_id)})


@stream_bp.route("/api/chat/<conversation_id>/live")
@login_required
def live_turn(conversation_id: str):
    """
    The answer being written in this conversation right now, or null.

    For a browser that was not on the stream's connection: one that lost it and
    came back, reloaded the page, or opened the conversation somewhere else. It
    polls this while the turn runs and reloads the conversation when the answer
    becomes `null` - i.e. is stored. Polled rather than streamed because the
    turn is being written by another request, quite possibly on another
    instance, and Firestore is the only thing the two share (research/0044).
    """
    conversation = conversations.get_conversation(conversation_id, current_user.id)
    if conversation is None:
        abort(404)
    # A reload may have missed the independent naming request's response.
    return jsonify({"live": live.get(conversation_id), "name": conversation.name})
