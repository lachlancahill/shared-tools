"""
Reasoning effort.

The effort vocabulary differs per provider and per model - Anthropic takes
`max`, OpenAI's 5.x models take `none`, Haiku 4.5 and the DeepInfra models take neither -
and a value the model does not accept is a 400 that fails the whole request.
These cover the guard that drops unsupported values and the two different
parameter spellings the clients use.
"""

from unittest.mock import patch

import pytest

from chat_kit.llm import stream_completion
from chat_kit.llm.models import MODELS_BY_ID, Provider


def spec(model_id):
    return MODELS_BY_ID[model_id]


# Position of `effort` in the client's positional signature
# (model, system_prompt, messages, temperature, effort, tools).
EFFORT_ARG = 4


def test_every_registered_effort_level_is_provider_appropriate():
    """
    Level vocabulary is per provider, and what one bans another accepts.

    Anthropic takes `max` and rejects `none`. OpenAI is per model since the 6.1
    line (research/0058): the 5.x models reject `max` (measured, 0007), 6.1 Sol
    takes `max` and rejects `none`, and 6.1 Terra takes both. DeepInfra is per
    model too - DeepSeek-V4-Pro-0813 is measured to use `max` (research/0031).
    For those, `_from_catalogue` holds each menu to the catalogue's measured
    ladder, so only the provider-wide rules are checked here.
    """
    for model in MODELS_BY_ID.values():
        if model.provider is Provider.ANTHROPIC:
            assert "none" not in model.supported_efforts, model.id
        if model.provider is Provider.OPENAI and model.id.startswith("openai/gpt-5"):
            assert "max" not in model.supported_efforts, model.id
        # `minimal` is rejected by every provider we probed.
        assert "minimal" not in model.supported_efforts, model.id


# DeepInfra models measured to have a real effort ladder, and therefore allowed
# to offer the control. Everything else on that provider accepts the parameter
# and ignores it, which is worse than rejecting it - see the note above
# ALL_MODELS - so the rule stays "none unless measured otherwise" and this set is
# the record of what was measured.
DEEPINFRA_MODELS_WITH_MEASURED_EFFORT = {
    # 2026-12-17, llm-catalogue 0014's 5-sample sweep: `none` produced 0
    # reasoning characters, and `max` sat above `high` on 25 of 25 pairs.
    "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1214",
    # 2026-08-22: sending no reasoning_effort produced 0 reasoning characters
    # every time, against ~20,000-43,000 at a thinking level. A 5-sample rerun
    # then separated `max` from `high` as well - see the test below.
    "deepinfra/deepseek-ai/DeepSeek-V4-Pro-0813",
    # 2026-08-28: thinking is on by default (unset behaved like `max`), and the
    # advertised ladder is `low`/`high`/`max`. See the test below.
    "deepinfra/zai-org/GLM-5.3-Flash",
    # 2026-08-29: unset measured ON (47k-71k reasoning chars) and `none` off,
    # but the ladder itself is inherited from Flash by decision (research/0034)
    # rather than separated by samples on this checkpoint. See the test below.
    "deepinfra/zai-org/GLM-5.3",
}


def test_deepinfra_models_declare_no_effort_unless_it_was_measured():
    """
    A DeepInfra model gets an effort control only on evidence.

    Those models accept every value of `reasoning_effort` - including ones OpenAI
    itself rejects - and mostly ignore all of them, so acceptance proves nothing
    and the default has to be no control at all. The exception above is the one
    model where the parameter was shown to change what the model does. Haiku 4.5
    was the other no-effort case until it was retired on 2026-07-19.
    """
    deepinfra = [m for m in MODELS_BY_ID.values() if m.provider is Provider.DEEPINFRA]
    # Guard against this passing vacuously if the DeepInfra models ever go away.
    assert deepinfra, "expected at least one registered DeepInfra model"
    for model in deepinfra:
        if model.id in DEEPINFRA_MODELS_WITH_MEASURED_EFFORT:
            assert model.supported_efforts, model.id
        else:
            assert model.supported_efforts == (), model.id


def test_a_model_whose_unset_effort_means_no_thinking_declares_a_default():
    """
    The blank "Default" position in the UI sends nothing.

    On almost every model that means "the provider's own default", which is the
    sensible middle. On DeepSeek V4 Pro it means *no reasoning at all* - so
    without a declared default, the position most users leave alone would
    silently be the weakest setting. Every V4.1 Flash checkpoint before 1214 was
    the same, and it was the app's default model (research/0050), which is why
    this guard exists; 1214 thinks with nothing sent (llm-catalogue 0014), so Pro
    is now the case it protects.
    """
    model = MODELS_BY_ID.get("deepinfra/deepseek-ai/DeepSeek-V4-Pro-0813")
    if model is None:
        pytest.skip("model not registered")

    assert model.default_effort == "high"
    assert model.default_effort in model.supported_efforts


def test_deepseek_v4_pro_0813_offers_the_step_that_measured():
    """
    `max` is a real level here, and two samples were too few to see it.

    The first pass put every thinking level inside one wide spread and `max` was
    left off as an alias of `high`. Five samples of each, alternating, told a
    different story: `max` ran 37,241-43,250 reasoning characters against
    `high`'s 19,924-37,857, so its slowest sample still out-thought `high`'s
    median. `low` and `medium` stay off the menu - those did measure inside
    `high`'s spread. The default stays at `high`: what it must not be is *off*,
    and it need not be the priciest setting on a model at $2.60 per Mtok out.
    """
    model = MODELS_BY_ID.get("deepinfra/deepseek-ai/DeepSeek-V4-Pro-0813")
    if model is None:
        pytest.skip("model not registered")

    assert model.supported_efforts == ("none", "high", "max")
    assert model.default_effort == "high"
    assert model.default_effort in model.supported_efforts


def test_glm_5_3_flash_offers_low_high_max_and_defaults_to_max():
    """
    Z.ai's advertised ladder is `low`/`high`/`max`, default `max`.

    Measured live 2026-08-28: sending no `reasoning_effort` behaves like `max` -
    on the hard probe question it produced ~24k reasoning characters - so the
    blank "Default" position is the top of the ladder, never the no-thinking
    setting. Unlike the dated DeepSeek checkpoints there is no `none` on the
    menu; `max` is the model's own default, so `default_effort` records what
    unset already means rather than rescuing it from *off*.
    """
    model = MODELS_BY_ID.get("deepinfra/zai-org/GLM-5.3-Flash")
    if model is None:
        pytest.skip("model not registered")

    assert model.supported_efforts == ("low", "high", "max")
    assert model.default_effort == "max"
    assert model.default_effort in model.supported_efforts


def test_glm_5_3_matches_the_flash_ladder():
    """
    Same ladder as GLM-5.3-Flash, for the reasons in research/0034.

    What was measured on this checkpoint: unset is ON - 47,008 and 71,239
    reasoning chars, so there is no silent-off trap - and `none` is off (0
    chars). What was not: the low/high/max separation, carried over from the
    Flash sibling rather than re-measured, because one `max` sample on this
    model runs past twenty minutes. If that inheritance turns out wrong, this
    is the test to update alongside the registry entry.

    The default is *not* the Flash sibling's `max`: since 2026-09-21 GLM 5.3
    is the app's default model and the blank position was deliberately moved
    to the cheap end of the ladder (research/0042). That is an app decision
    recorded on the spec, not a measurement - `low` screened at effectively
    no thinking.
    """
    model = MODELS_BY_ID.get("deepinfra/zai-org/GLM-5.3")
    if model is None:
        pytest.skip("model not registered")

    assert model.supported_efforts == ("low", "high", "max")
    assert model.default_effort == "low"
    assert model.default_effort in model.supported_efforts


@pytest.mark.parametrize(
    ("model_id", "effort"),
    [
        # `xhigh` is documented for this model elsewhere but is not on its
        # measured ladder. Dropping to "" would also be wrong here - "" is
        # thinking *off* on Pro - which is why the drop lands on `default_effort`
        # (`high`). This case used Sonnet 4.6 (no `xhigh`) until it was removed on
        # 2026-08-27, then the September Flash checkpoint with `max` until
        # research/0050, then 1017 until it was replaced (llm-catalogue 0014).
        ("deepinfra/deepseek-ai/DeepSeek-V4-Pro-0813", "xhigh"),
        # `none` is OpenAI's vocabulary, not Anthropic's.
        ("anthropic/claude-opus-5-6", "none"),
        # `max` is not on 5.6 Luna's ladder.
        ("openai/gpt-5.6-luna", "max"),
        # `none` is on Terra's 6.1 ladder but not Sol's - a 400 there.
        ("openai/gpt-6.1-sol", "none"),
        # The model has no effort control at all. Haiku 4.5 covered this too
        # until it was retired.
        ("deepinfra/zai-org/GLM-5.2", "high"),
        # `none` is OpenAI's vocabulary and is not on GLM-5.3-Flash's
        # `low`/`high`/`max` ladder, so a stored one must be dropped.
        ("deepinfra/zai-org/GLM-5.3-Flash", "none"),
        # Not a level on any provider.
        ("anthropic/claude-opus-5-6", "ludicrous"),
    ],
)
def test_unsupported_effort_is_dropped_not_sent(model_id, effort):
    """
    An unsupported value must reach the provider as the model's default, not as
    itself.

    A stored effort outlives the registry entry that allowed it - a model can
    lose a level, or a conversation can move to a model with a narrower set - so
    this cannot rely on the UI only ever offering valid values. "The model's
    default" is `default_effort`, which is "" on every model but the ones where
    "" would mean no thinking at all (research/0037 found this the first time a
    model with a default lost a level).
    """
    model = spec(model_id)
    if model.provider is Provider.ANTHROPIC:
        target = "chat_kit.llm.anthropic_client.stream_completion"
    elif model.uses_responses_api:
        target = "chat_kit.llm.openai_responses_client.stream_completion"
    else:
        target = "chat_kit.llm.openai_client.stream_completion"
    with patch(target) as client:
        stream_completion(model, "sys", [], 0.0, effort)

    assert client.call_args.args[EFFORT_ARG] == model.default_effort, (
        f"{effort} leaked through to {model_id}"
    )


def test_supported_effort_is_passed_through():
    model = spec("anthropic/claude-opus-5-6")
    with patch("chat_kit.llm.anthropic_client.stream_completion") as client:
        stream_completion(model, "sys", [], 0.0, "xhigh")

    assert client.call_args.args[EFFORT_ARG] == "xhigh"


def test_anthropic_nests_effort_under_output_config():
    """Anthropic takes `output_config.effort`; a top-level `effort` is rejected."""
    from chat_kit.llm import anthropic_client

    with patch.object(anthropic_client, "_client") as factory:
        list(
            anthropic_client.stream_completion(
                spec("anthropic/claude-opus-5-6"), "s", [], 0.0, "max"
            )
        )
        kwargs = factory.return_value.messages.stream.call_args.kwargs

    assert kwargs["output_config"] == {"effort": "max"}
    assert "effort" not in kwargs


def test_anthropic_survives_history_trimmed_inside_a_turn():
    """
    Without `drop_block` and its beta header, Opus 5.6 answers 400 once a long turn
    trims an old tool result in front of signed thinking (llm-catalogue 0015).
    """
    from chat_kit.llm import anthropic_client

    with patch.object(anthropic_client, "_client") as factory:
        list(
            anthropic_client.stream_completion(spec("anthropic/claude-opus-5-6"), "s", [], 0.0, "")
        )
        kwargs = factory.return_value.messages.stream.call_args.kwargs

    assert kwargs["thinking"]["block_binding"] == {"prefix_mismatch_behavior": "drop_block"}
    assert "thinking-binding-controls" in kwargs["extra_headers"]["anthropic-beta"]


def test_chat_completions_sends_flat_reasoning_effort():
    """Chat completions spells it `reasoning_effort` at the top level."""
    from chat_kit.llm import openai_client

    model = spec("deepinfra/zai-org/GLM-5.3-Flash")
    with patch.object(openai_client, "_client") as factory:
        list(openai_client.stream_completion(model, "s", [], 0.0, "high"))
        kwargs = factory.return_value.chat.completions.create.call_args.kwargs

    assert kwargs["reasoning_effort"] == "high"
    assert "output_config" not in kwargs


def test_the_responses_api_nests_effort_under_reasoning():
    """The Responses API takes `reasoning.effort`, beside the summary request."""
    from chat_kit.llm import openai_responses_client

    with patch.object(openai_responses_client, "_client") as factory:
        list(
            openai_responses_client.stream_completion(
                spec("openai/gpt-6.1-sol"), "s", [], 0.0, "xhigh"
            )
        )
        kwargs = factory.return_value.responses.create.call_args.kwargs

    assert kwargs["reasoning"] == {"summary": "auto", "effort": "xhigh"}
    assert "reasoning_effort" not in kwargs


def test_unset_effort_sends_no_parameter():
    """An unset effort must leave the provider on its own default."""
    from chat_kit.llm import anthropic_client, openai_client, openai_responses_client

    with patch.object(anthropic_client, "_client") as factory:
        list(
            anthropic_client.stream_completion(spec("anthropic/claude-opus-5-6"), "s", [], 0.0, "")
        )
        assert "output_config" not in factory.return_value.messages.stream.call_args.kwargs

    with patch.object(openai_client, "_client") as factory:
        list(
            openai_client.stream_completion(
                spec("deepinfra/zai-org/GLM-5.3-Flash"), "s", [], 0.0, ""
            )
        )
        assert (
            "reasoning_effort" not in factory.return_value.chat.completions.create.call_args.kwargs
        )

    with patch.object(openai_responses_client, "_client") as factory:
        list(
            openai_responses_client.stream_completion(spec("openai/gpt-6.1-sol"), "s", [], 0.0, "")
        )
        assert factory.return_value.responses.create.call_args.kwargs["reasoning"] == {
            "summary": "auto"
        }
