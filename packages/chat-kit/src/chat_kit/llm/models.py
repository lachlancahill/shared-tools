"""
Model registry: which models exist, who serves them, and what they cost.

Prices are per million tokens, matching how providers publish them, so the
numbers here can be checked against a pricing page without arithmetic.

The facts about each model come from the shared llm-catalogue package
(research/0048); this module adds the app's own choices on top. See
`_from_catalogue` for the split.
"""

from dataclasses import dataclass
from enum import StrEnum

import llm_catalogue

from chat_kit.constants import PROVIDER_API_KEYS


class Provider(StrEnum):
    """
    Which API a model is served by.

    ANTHROPIC uses the native Anthropic SDK; everything else speaks the
    OpenAI-compatible chat-completions protocol.
    """

    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    DEEPINFRA = "deepinfra"
    TOGETHER = "together"


# Base URLs for the OpenAI-compatible providers. OpenAI itself uses the SDK default.
OPENAI_COMPATIBLE_BASE_URLS = {
    Provider.OPENAI: None,
    Provider.DEEPINFRA: "https://api.deepinfra.com/v1/openai",
    Provider.TOGETHER: "https://api.together.xyz/v1",
}


@dataclass(frozen=True)
class ModelSpec:
    """
    Everything the app needs to know about one model.

    `api_model_name` is what we send to the provider; `id` is our own stable
    identifier, stored on conversations. Keeping them separate means we can
    rename or re-route a model without rewriting stored conversations.
    """

    id: str
    display_name: str
    provider: Provider
    api_model_name: str
    prompt_price_per_mtok: float
    completion_price_per_mtok: float
    # Whether the provider accepts a caller-chosen temperature. The newest
    # reasoning models from both Anthropic and OpenAI reject it with a 400, and
    # on Anthropic models that run adaptive thinking it may only ever be 1. The
    # UI hides the temperature control when this is False.
    supports_temperature: bool = True
    # Adaptive thinking, on Anthropic models that support it. Streamed to the UI
    # as a separate, collapsible block.
    supports_thinking: bool = False
    # Reasoning-effort levels this model accepts, weakest first, or empty for
    # models with no effort control. The vocabulary differs by provider -
    # Anthropic takes `max`, OpenAI takes `none` - and on DeepInfra it differs
    # per model, so the accepted values are listed per model rather than assumed
    # from a shared enum. Empty means the UI hides the control entirely. See the
    # note above ALL_MODELS for how these were measured; DeepInfra is empty
    # unless a real ladder was measured, which so far is the DeepSeek V4
    # checkpoints alone (V4.1-Flash and Pro-0813).
    supported_efforts: tuple[str, ...] = ()
    # What to send when the user has not chosen a level. "" means send nothing
    # and let the provider decide, which is right for every model whose own
    # default is a sensible middle - and wrong for one where sending nothing
    # turns reasoning off entirely. DeepSeek-V4.1-Flash and -V4-Pro-0813 are
    # that case: the blank "Default" position in the UI would otherwise silently
    # be the cheapest, dumbest setting rather than the provider's judgement.
    default_effort: str = ""
    # Whether the model can call the tools in chat_kit.tools. Measured, not
    # assumed: DeepInfra serves tool calling on only about 65 of its 77 models,
    # so it is not a property of the provider. Defaults to False so a model
    # added without being probed loses tools rather than failing every request.
    supports_tools: bool = False
    # Served over OpenAI's Responses API rather than chat completions: OpenAI's
    # reasoning models take tools alongside reasoning only there (research/0057).
    uses_responses_api: bool = False
    # Whether the model can be sent an image alongside a user message. Measured
    # on 2026-09-13 with a probe (now llm-catalogue's scripts/probe_images.py),
    # not read off a model card:
    # DeepInfra answers an image sent to a text-only model with a *405*, so a
    # wrong True fails every request that carries one, and a wrong False
    # silently reduces an image to its filename. Defaults to False, so a model
    # added without the probe loses images rather than requests. Where it is
    # False the route never loads the images and the dispatcher strips any it
    # is handed, and the user's message says so in the file's note
    # (research/0038).
    supports_images: bool = False
    # What a prompt-cache hit and a prompt-cache write cost, as a multiple of
    # this model's normal prompt price.
    #
    # These are per model because providers price them per model, not per
    # provider: DeepInfra charges 0.0769x on DeepSeek V4 Pro and 0.2x on V4
    # Flash. Both default to 1.0 - full price, no discount - so a model added
    # without its rates measured over-charges slightly rather than silently
    # under-charging the user's spend cap, which is the direction that spends
    # their money. See the note above ALL_MODELS for how each was verified.
    cache_read_multiplier: float = 1.0
    cache_write_multiplier: float = 1.0
    # The ceiling on one response, reasoning included.
    #
    # Per model because providers set it per model, and sending more than a model
    # allows is a 400 on every request to it - so this cannot be one shared
    # constant sized to the most generous model.
    #
    # It is a cap, not a reservation: the bill is for tokens actually generated,
    # so a high value costs nothing until a turn needs the room. The failure it
    # prevents is expensive, though - a reasoning model that spends the whole
    # budget thinking returns *no answer at all* and still charges for it. That
    # was measured, not imagined: DeepSeek-V4-Flash-0731 did exactly this on 2 of
    # 9 samples at an 8,192 ceiling (research/0021).
    #
    # 64,000 is the default, and the repo's ceiling for every model not measured
    # lower (research/0037, decision 4). It was 32,000 - what both clients used
    # before this was a field - until 2026-09-12; 0031 had already shown 32,768
    # producing no-answer turns on Pro-0813 at `max`, and the ceiling is not
    # worth a probe on each new model: every DeepInfra model ever asked accepted
    # 999,999, Anthropic publishes 128,000, and the cap only ever costs money
    # when a turn actually uses the room.
    max_output_tokens: int = 64_000
    # The most tokens one request to this model may carry - its context window.
    # A conversation is sent whole (research/0046), so this is what bounds how
    # long one can grow: a turn whose history would not fit is refused before
    # anything is spent, rather than failing at the provider partway through.
    #
    # Measured on 2026-09-29, not read off a model card: Anthropic's from the
    # Models API (`max_input_tokens`), DeepInfra's from `max_tokens` in
    # https://api.deepinfra.com/models/list, and OpenAI's - which publishes it
    # nowhere machine-readable - from the error an oversized request returns
    # ("exceed the configured limit of 922000 tokens"). The default is
    # deliberately small, so a model registered without measuring it refuses
    # long conversations early rather than 400ing on them.
    context_tokens: int = 128_000
    # This app's own words about the model in its picker, and whether it is one of
    # the few shown before "More models" (research/0075, D10).
    blurb: str = ""
    featured: bool = False

    def __post_init__(self) -> None:
        """
        Enforce that thinking and temperature are never both enabled.

        Anthropic rejects that combination outright ("`temperature` may only be
        set to 1 when thinking is enabled or in adaptive mode"), so a spec with
        both set would fail every single request to that model. Catching it here
        turns a runtime 400 for users into an import-time error for us.
        """
        if self.supports_thinking and self.supports_temperature:
            raise ValueError(
                f"{self.id}: supports_thinking and supports_temperature are mutually "
                f"exclusive - adaptive thinking pins temperature to 1."
            )
        # A default the model does not accept is a 400 on every request that does
        # not override it, which is the same class of outage the check above
        # exists for.
        if self.default_effort and self.default_effort not in self.supported_efforts:
            raise ValueError(
                f"{self.id}: default_effort {self.default_effort!r} is not in "
                f"supported_efforts {self.supported_efforts}."
            )

    def cost(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        cached_prompt_tokens: int = 0,
        cache_write_tokens: int = 0,
    ) -> float:
        """
        Dollar cost of one request, from the provider's own token counts.

        Cached and written prompt tokens are subsets of `prompt_tokens`, priced
        at this model's multipliers; the remainder is charged at the base rate.
        Both default to zero, so a caller that knows nothing about caching gets
        the plain full-price answer.

        Where the provider reports its own cost, that is used instead of this -
        see turn.py. This is the fallback.
        """
        full_price_tokens = prompt_tokens - cached_prompt_tokens - cache_write_tokens
        prompt_cost = (
            full_price_tokens
            + cached_prompt_tokens * self.cache_read_multiplier
            + cache_write_tokens * self.cache_write_multiplier
        ) * self.prompt_price_per_mtok

        return (prompt_cost + completion_tokens * self.completion_price_per_mtok) / 1_000_000


def _from_catalogue(
    key: str,
    display_name: str,
    efforts: tuple[str, ...],
    default_effort: str = "",
    max_output_tokens: int = 64_000,
    blurb: str = "",
    featured: bool = False,
) -> ModelSpec:
    """
    A ModelSpec whose published and measured fields come from llm_catalogue.

    Everything a provider publishes (prices, cache multipliers, context window)
    and everything measured about the model on its gateway (temperature, tools,
    images, thinking, the effort ladder) is the catalogue's, so it is measured
    once for every app and cannot drift here (research/0048). What is passed in
    is this app's own decisions: the name in the picker, which levels the menu
    offers, what the blank "Default" position sends, and the output ceiling.

    Two of those decisions are checked against the catalogue, because getting
    either wrong is a 400 on every request that uses it:
    - the menu must be a subset of the measured ladder (research/0007: a level
      the model only *accepts* is not one it supports);
    - the ceiling must not exceed the provider's own cap, where one is published.

    The id is `provider/api_model_name`, the same shape every stored conversation
    already uses, derived from the catalogue key `provider:api_model_name`.
    """
    entry = llm_catalogue.get(key)
    if not set(efforts) <= set(entry.effort_ladder):
        raise ValueError(
            f"{key}: menu {efforts} offers levels outside the measured ladder "
            f"{entry.effort_ladder}."
        )
    if entry.provider_max_output_tokens and max_output_tokens > entry.provider_max_output_tokens:
        raise ValueError(
            f"{key}: ceiling {max_output_tokens} exceeds the provider's "
            f"{entry.provider_max_output_tokens}."
        )
    return ModelSpec(
        id=f"{entry.gateway}/{entry.api_model_name}",
        display_name=display_name,
        provider=Provider(entry.gateway),
        api_model_name=entry.api_model_name,
        prompt_price_per_mtok=entry.prompt_price_per_mtok,
        completion_price_per_mtok=entry.completion_price_per_mtok,
        # The catalogue records an unmeasured capability as None; here it is
        # False, the safe direction (a lost feature, not a failed request).
        supports_temperature=bool(entry.supports_temperature),
        supports_thinking=entry.supports_thinking,
        supported_efforts=efforts,
        default_effort=default_effort,
        supports_tools=bool(entry.supports_tools),
        # OpenAI's models take tools alongside reasoning only on /v1/responses, so
        # the models the catalogue flags are served there (research/0057).
        uses_responses_api=entry.tools_need_responses_api,
        supports_images=bool(entry.supports_images),
        cache_read_multiplier=entry.cache_read_multiplier,
        cache_write_multiplier=entry.cache_write_multiplier,
        max_output_tokens=max_output_tokens,
        context_tokens=entry.context_tokens,
        blurb=blurb,
        featured=featured,
    )


# Ordered best-first; this is the order shown in the model picker.
#
# Since 2026-10-15 (research/0048) every fact about a model comes from the
# shared llm-catalogue package, pinned in uv.lock. The measurements this file
# used to carry in comments now live there, with their provenance, in
# `llm_catalogue/measured.py`. To take newer facts: `uv lock --upgrade-package
# llm-catalogue`, run the tests, deploy. To add a model: measure it in the
# catalogue first, then add a line here.
#
# What stays here is how each model is shown and driven - its name, which levels
# the menu offers, its blank position - the same in every app that offers it. Which
# models an app offers is the app's (AppConfig.model_ids). Each is explained where made:
ALL_MODELS: tuple[ModelSpec, ...] = (
    # --- Anthropic ---
    # Opus 5.6 replaced 5.5 on 2026-12-22 at the same price (llm-catalogue 0015).
    # Its blank "Default" position sends `low` (Lachlan, 2026-12-22): a heavier
    # level is chosen per chat, as on Astra. Unset would be `medium`. Sonnet 5.5's
    # unset is `high`, and it sends nothing. 128,000 is Anthropic's own cap, and
    # this app has always used all of it on Claude.
    _from_catalogue(
        "anthropic:claude-opus-5-6",
        "Claude Opus 5.6",
        efforts=("low", "medium", "high", "xhigh", "max"),
        default_effort="low",
        max_output_tokens=128_000,
        blurb="Hardest work and long drafts",
        featured=True,
    ),
    _from_catalogue(
        "anthropic:claude-sonnet-5-5",
        "Claude Sonnet 5.5",
        efforts=("low", "medium", "high", "xhigh", "max"),
        max_output_tokens=128_000,
        blurb="Everyday work",
        featured=True,
    ),
    # --- OpenAI ---
    # The full documented ladder: OpenAI bills reasoning per level. The 6.1 line
    # replaced 5.6 Sol and Terra on 2026-10-27 (research/0058). Sol has no
    # `none` (a 400) and Terra does (llm-catalogue 0009), so the two menus
    # differ. The blank position sends nothing, which is `medium` on both.
    #
    # 6.2 Astra and 6.2 Sol added 2026-11-18 (llm-catalogue 0011, 0012): the same
    # measured ladder as 6.1 Sol, so the same menu. Astra is the most capable and
    # costs 4x Sol. 6.1 Sol stays: it is not deprecated. 6.3 Astra replaced 6.2
    # Astra on 2026-12-13, at the same price and on the same ladder (llm-catalogue
    # 0013). Astra's blank position sends `low` (Lachlan, 2026-12-20): at 4x Sol's
    # price, a heavier level is a choice made per chat, not the default.
    _from_catalogue(
        "openai:gpt-6.3-astra",
        "GPT-6.3 Astra",
        efforts=("low", "medium", "high", "xhigh", "max"),
        default_effort="low",
        blurb="Careful reasoning over long documents",
        featured=True,
    ),
    _from_catalogue(
        "openai:gpt-6.2-sol",
        "GPT-6.2 Sol",
        efforts=("low", "medium", "high", "xhigh", "max"),
        blurb="Smart: the right pick for most work",
        featured=True,
    ),
    _from_catalogue(
        "openai:gpt-6.1-sol",
        "GPT-6.1 Sol",
        efforts=("low", "medium", "high", "xhigh", "max"),
        blurb="Steady all-rounder",
    ),
    _from_catalogue(
        "openai:gpt-6.1-terra",
        "GPT-6.1 Terra",
        efforts=("none", "low", "medium", "high", "xhigh", "max"),
        # Featured beside Sol (2026-12-01): half its price, offered in every app with
        # an OpenAI key.
        blurb="Capable, at half Sol's price",
        featured=True,
    ),
    _from_catalogue(
        "openai:gpt-5.6-luna",
        "GPT-5.6 Luna",
        efforts=("none", "low", "medium", "high"),
        blurb="Small and cheap",
    ),
    # --- DeepInfra ---
    # MiMo-V2.6-Pro, added 2026-10-15. Its only measured step is `none`, which
    # turns thinking off; the named levels sort as noise (the clinic app 0178). So no
    # menu: the blank position sends nothing, which is thinking on.
    _from_catalogue(
        "deepinfra:XiaomiMiMo/MiMo-V2.6-Pro",
        "MiMo V2.6 Pro",
        efforts=(),
        blurb="Open weights, always thinks",
    ),
    # No ladder measured on either; both think with nothing sent.
    _from_catalogue(
        "deepinfra:moonshotai/Kimi-K3",
        "Kimi K3",
        efforts=(),
        blurb="Open weights, long answers",
    ),
    _from_catalogue(
        "deepinfra:Qwen/Qwen3.8-27B",
        "Qwen3.8 27B",
        efforts=(),
        blurb="Small open weights",
    ),
    # The app's default model from 2026-09-21 (research/0042) to 2026-10-18
    # (research/0050). `low`: the blank position is the cheap end of the ladder
    # by choice. Unset itself is on and heavy, and is never what is sent. `none`
    # is measured off but left off the menu, as on Flash below.
    _from_catalogue(
        "deepinfra:zai-org/GLM-5.3",
        "GLM 5.3",
        efforts=("low", "high", "max"),
        default_effort="low",
        blurb="Strong open weights, text only",
    ),
    _from_catalogue(
        "deepinfra:zai-org/GLM-5.2",
        "GLM 5.2",
        efforts=(),
        blurb="The previous GLM",
    ),
    # Unset lands below max, so the blank position pins the advertised top
    # (research/0034). `none` is off and not offered: the model's own default
    # is thinking, so there is no silent-off trap to escape.
    _from_catalogue(
        "deepinfra:zai-org/GLM-5.3-Flash",
        "GLM 5.3 Flash",
        efforts=("low", "high", "max"),
        default_effort="max",
        blurb="Cheap, and sees images",
    ),
    # Sending no effort turns thinking off on Pro, so the blank position must send
    # a level (research/0021, 0031). `high`, not the top: it costs 30x Flash per
    # token.
    _from_catalogue(
        "deepinfra:deepseek-ai/DeepSeek-V4-Pro-0813",
        "DeepSeek V4 Pro (0813)",
        efforts=("none", "high", "max"),
        default_effort="high",
        blurb="Larger DeepSeek, slower",
    ),
    # The app's default model: the December checkpoint since 2026-12-17, which
    # replaced the October one (llm-catalogue 0014), as that replaced September's
    # (research/0050). Its whole measured ladder is on the menu. Unlike earlier
    # checkpoints, sending nothing thinks here, at about twice `high`; the blank
    # position still sends `high`, so it costs what it did and thinks like the
    # Together entry. The checkpoint is in the name, as on Pro, so the menu says
    # which one it calls.
    _from_catalogue(
        "deepinfra:deepseek-ai/DeepSeek-V4.1-Flash-1214",
        "DeepSeek V4.1 Flash (1214)",
        efforts=("none", "high", "max"),
        default_effort="high",
        blurb="Fast and very cheap",
        featured=True,
    ),
    # --- Together ---
    # The same checkpoint on Together, offered since 2026-10-20 (research/0051) as
    # the way round DeepInfra's dropped streams (llm-catalogue 0005). Measured on
    # its own gateway (llm-catalogue 0014), and its ladder differs from its twin's:
    # neither `low` nor `max` separates from `high`, so the menu is `none`/`high`.
    # The blank position sends `high`, so the two entries think alike when a
    # conversation switches between them. Together reports no cost, so
    # `ModelSpec.cost` prices every turn.
    _from_catalogue(
        "together:deepseek-ai/DeepSeek-V4.1-Flash-1214",
        "DeepSeek V4.1 Flash (1214, Together)",
        efforts=("none", "high"),
        default_effort="high",
        blurb="The same model, another provider",
    ),
    # GLM 5.3 on Together, which the clinic app offered from 2026-09-02 and made its
    # default for a time as three times faster than DeepInfra on its own questions
    # (its research 0156, 0175). Every effort string is accepted and none separates,
    # so no ladder is offered; sending nothing leaves thinking on here. The ceiling is
    # the one that app sent on every request from 2026-09 (its 0120), not a guess at more.
    _from_catalogue(
        "together:zai-org/GLM-5.3",
        "GLM 5.3 (Together)",
        efforts=(),
        max_output_tokens=32_768,
        blurb="Strong open weights, another provider",
    ),
)

# What this app offers, filled by `use` from its AppConfig (research/0007, D8). The
# list above is every model the kit knows how to call and how to show; an app picks
# which of them it offers, in what order, and its default. Only models whose provider
# has a key configured are kept, so the UI can never offer a model we would fail to
# call. Both are mutated in place so that every `from ... import` of them sees the app's.
AVAILABLE_MODELS: list[ModelSpec] = []
MODELS_BY_ID: dict[str, ModelSpec] = {}
# The model a conversation starts on, and what an unknown ID falls back to; and the
# cheap one that names chats. Set by `use`.
_chosen = {"default": "", "title": ""}


def use(config) -> None:
    """Offer the models an AppConfig names. Every id must be one the kit knows."""
    known = {m.id: m for m in ALL_MODELS}
    unknown = [
        i
        for i in (*config.model_ids, config.default_model_id, config.title_model_id)
        if i not in known
    ]
    if unknown:
        raise ValueError(f"Unknown model ids in the app's config: {unknown}")
    AVAILABLE_MODELS[:] = [
        known[i] for i in config.model_ids if PROVIDER_API_KEYS.get(known[i].provider.value)
    ]
    MODELS_BY_ID.clear()
    MODELS_BY_ID.update({m.id: m for m in AVAILABLE_MODELS})
    _chosen["default"] = config.default_model_id
    _chosen["title"] = config.title_model_id


def default_model_id() -> str:
    return _chosen["default"]


def title_model_id() -> str:
    return _chosen["title"]


# Retired IDs that have a direct successor, so a stored conversation (or a
# user's last-used model) moves to it rather than to the default. Falling back
# to the default would silently switch a Claude conversation to DeepSeek - a
# different provider and a different model (research/0048). Only a true
# successor belongs here; anything else retired falls back to the default as
# before.
RETIRED_MODEL_SUCCESSORS = {
    "anthropic/claude-opus-5": "anthropic/claude-opus-5-6",
    "anthropic/claude-opus-5-5": "anthropic/claude-opus-5-6",
    "anthropic/claude-sonnet-5": "anthropic/claude-sonnet-5-5",
    # Newer checkpoints of the same model (research/0050, llm-catalogue 0014). A
    # stored effort the new ladder lacks (`low` on DeepInfra, `max` on Together)
    # drops to the blank position, `high`, in `llm.stream`.
    "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash": "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1214",
    "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1017": (
        "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1214"
    ),
    "together/deepseek-ai/DeepSeek-V4.1-Flash-1017": (
        "together/deepseek-ai/DeepSeek-V4.1-Flash-1214"
    ),
    # The next generation of the same tier (research/0058). A stored `none` on
    # Sol is dropped to the blank position by `llm.stream`, since 6.1 Sol has none.
    "openai/gpt-5.6-sol": "openai/gpt-6.1-sol",
    "openai/gpt-5.6-terra": "openai/gpt-6.1-terra",
    # Retired 2026-11-15 as obsolete (research/0072); it was also the one OpenAI
    # model Lachlan's ChatGPT plan would not serve. Sol is the current flagship.
    "openai/gpt-5.5": "openai/gpt-6.1-sol",
    # The same price and ladder, replaced 2026-12-13 (llm-catalogue 0013).
    "openai/gpt-6.2-astra": "openai/gpt-6.3-astra",
}


def get_model(model_id: str) -> ModelSpec:
    """
    Look up a model, following a retired ID to its successor, and falling back
    to the default if the ID is still unknown.

    Conversations store a model ID that may later be retired from the registry;
    falling back keeps those conversations usable instead of 500ing.
    """
    model = MODELS_BY_ID.get(RETIRED_MODEL_SUCCESSORS.get(model_id, model_id))
    if model is not None:
        return model
    return MODELS_BY_ID[default_model_id()]
