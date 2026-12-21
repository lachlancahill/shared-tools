"""
Cost calculation.

This is the number the usage cap depends on, and the old implementation got it
wrong in two ways: it counted only the newest user message (ignoring history and
the system prompt entirely), and it used tiktoken for models with completely
different tokenizers. The new code takes the provider's own reported counts, so
these tests pin the arithmetic that turns those counts into dollars.
"""

import pytest

from chat_kit.llm.models import MODELS_BY_ID, Provider, get_model


def test_cost_uses_separate_prompt_and_completion_rates():
    model = get_model("anthropic/claude-opus-5-6")  # $4 / $20 per million

    cost = model.cost(prompt_tokens=1_000_000, completion_tokens=1_000_000)

    assert cost == 24.0


def test_cached_prompt_tokens_cost_the_read_multiplier():
    """
    A cache hit bills at the model's read multiplier (0.05x on Sonnet 5.5, 0.1x
    on most), and it is a *subset* of prompt_tokens.

    Charging cached tokens at full price overstated a cached conversation by up
    to 10x - which went unnoticed until the tool loop made cache reads the bulk
    of every prompt, because it resends the whole conversation each iteration.
    """
    model = MODELS_BY_ID["anthropic/claude-sonnet-5-5"]

    full = model.cost(10_000, 0)
    all_cached = model.cost(10_000, 0, cached_prompt_tokens=10_000)

    assert all_cached == pytest.approx(full * 0.05)


def test_cache_writes_cost_a_premium():
    """A cache write is 1.25x - cheaper than paying full price twice, dearer once."""
    model = MODELS_BY_ID["anthropic/claude-sonnet-5-5"]

    full = model.cost(10_000, 0)
    written = model.cost(10_000, 0, cache_write_tokens=10_000)

    assert written == pytest.approx(full * 1.25)


def test_uncached_remainder_is_still_charged_in_full():
    """The three classes partition prompt_tokens; the leftover pays full price."""
    model = MODELS_BY_ID["anthropic/claude-sonnet-5-5"]

    mixed = model.cost(1_000, 0, cached_prompt_tokens=600, cache_write_tokens=300)
    expected = model.cost(100, 0) + model.cost(600, 0) * 0.05 + model.cost(300, 0) * 1.25

    assert mixed == pytest.approx(expected)


def test_every_fact_is_the_catalogues():
    """
    Prices, cache multipliers, context windows and the measured flags come from
    llm-catalogue, where each was measured once with its provenance
    (research/0048). These tables used to live here, one per fact, and drifted:
    GLM-5.3 and Qwen3.8-27B were overcharged and OpenAI's prices were three months
    stale on the day the catalogue replaced them.

    So what is pinned here is the mapping, not the values: every spec says what
    its catalogue entry says, an unmeasured capability (None) arrives as False,
    and a model whose tools need the Responses API is served over it.
    """
    import llm_catalogue

    for model in MODELS_BY_ID.values():
        entry = llm_catalogue.get(model.id.replace("/", ":", 1))
        assert model.api_model_name == entry.api_model_name, model.id
        assert model.prompt_price_per_mtok == entry.prompt_price_per_mtok, model.id
        assert model.completion_price_per_mtok == entry.completion_price_per_mtok, model.id
        assert model.cache_read_multiplier == entry.cache_read_multiplier, model.id
        assert model.cache_write_multiplier == entry.cache_write_multiplier, model.id
        assert model.context_tokens == entry.context_tokens, model.id
        assert model.supports_temperature is bool(entry.supports_temperature), model.id
        assert model.supports_thinking is entry.supports_thinking, model.id
        assert model.supports_images is bool(entry.supports_images), model.id
        assert model.supports_tools is bool(entry.supports_tools), model.id
        assert model.uses_responses_api is entry.tools_need_responses_api, model.id
        assert set(model.supported_efforts) <= set(entry.effort_ladder), model.id


def test_openai_models_have_tools_over_the_responses_api():
    """
    On `/v1/chat/completions` OpenAI's tools and reasoning are mutually
    exclusive - a 400 (research/0018). On `/v1/responses` they are not, so every
    OpenAI model is served there and has tools (research/0057). An OpenAI model
    with tools on the old endpoint would fail every turn that offered them.
    """
    for model in MODELS_BY_ID.values():
        if model.provider is Provider.OPENAI:
            assert model.uses_responses_api, model.id
            assert model.supports_tools is True, model.id
    assert MODELS_BY_ID["anthropic/claude-opus-5-6"].supports_tools is True
    assert MODELS_BY_ID["deepinfra/XiaomiMiMo/MiMo-V2.6-Pro"].supports_tools is True


def test_unmeasured_model_defaults_to_full_price():
    """
    The safe default is no discount.

    A model added without its cache rates measured over-charges slightly rather
    than under-charging, because under-charging a spend cap spends real money
    before anyone notices.
    """
    from chat_kit.llm.models import ModelSpec

    bare = ModelSpec(
        id="x/y",
        display_name="Y",
        provider=Provider.DEEPINFRA,
        api_model_name="y",
        prompt_price_per_mtok=1.0,
        completion_price_per_mtok=2.0,
    )

    assert bare.cost(1_000, 0, cached_prompt_tokens=1_000) == pytest.approx(bare.cost(1_000, 0))


def test_cost_without_cache_figures_is_unchanged():
    """
    The cache arguments default to zero, so every existing caller - and any
    provider that reports no cache detail - gets exactly the old answer.
    """
    model = MODELS_BY_ID["anthropic/claude-sonnet-5-5"]

    assert model.cost(1_000, 500) == pytest.approx(
        1_000 * model.prompt_price_per_mtok / 1e6 + 500 * model.completion_price_per_mtok / 1e6
    )


def test_cost_scales_linearly_with_tokens():
    model = get_model("anthropic/claude-sonnet-5-5")  # $2 / $10 per million

    assert model.cost(500_000, 0) == 1.0
    assert model.cost(0, 200_000) == 2.0
    assert model.cost(0, 0) == 0.0


def test_cost_counts_prompt_tokens_not_just_the_last_message():
    """
    A long conversation costs more than a short one for the same reply.

    This is the regression the old implementation had: prompt tokens grow with
    history, and ignoring that under-counted spend by an order of magnitude on a
    long chat.
    """
    model = get_model("anthropic/claude-sonnet-5-5")

    short_chat = model.cost(prompt_tokens=500, completion_tokens=200)
    long_chat = model.cost(prompt_tokens=50_000, completion_tokens=200)

    assert long_chat > short_chat * 10


def test_unknown_model_falls_back_to_default():
    """A conversation stored with a since-retired model must stay usable."""
    model = get_model("some/model-that-no-longer-exists")

    assert model.id in MODELS_BY_ID


def test_reasoning_models_are_marked_as_rejecting_temperature():
    """
    Opus 5.6 and Sonnet 5.5 return a 400 if sent a temperature.

    The flag drives both the request builder and the UI, so if it were wrong
    every request to those models would fail.

    Indexed through MODELS_BY_ID rather than get_model(), deliberately:
    get_model falls back to the default for an unknown ID, so an assertion about
    a since-retired model would quietly be an assertion about the default instead.
    That is exactly how this test failed after Haiku 4.5 was removed - the error
    named Haiku but the object under test was Sonnet.
    """
    assert MODELS_BY_ID["anthropic/claude-opus-5-6"].supports_temperature is False
    assert MODELS_BY_ID["anthropic/claude-sonnet-5-5"].supports_temperature is False
    # A counterexample, so this cannot pass just by everything being False. The
    # DeepInfra models run no adaptive thinking and do accept a temperature.
    assert MODELS_BY_ID["deepinfra/zai-org/GLM-5.2"].supports_temperature is True


def test_every_model_has_sane_pricing_and_routing():
    for model in MODELS_BY_ID.values():
        assert model.prompt_price_per_mtok > 0, model.id
        assert model.completion_price_per_mtok > 0, model.id
        # Output is priced above input for every provider we use; a spec with
        # them swapped is a copy-paste error worth catching here.
        assert model.completion_price_per_mtok >= model.prompt_price_per_mtok, model.id
        assert isinstance(model.provider, Provider), model.id
        assert model.api_model_name, model.id


def test_at_least_one_available_model_supports_tools():
    """
    Tools are pointless if the picker offers nothing that can call them. This is
    the check that would have caught marking all four OpenAI models unsupported
    if they had been the only ones configured.
    """
    assert any(m.supports_tools for m in MODELS_BY_ID.values())


def test_default_and_title_models_exist():
    """
    A default pointing at a removed model would break every new conversation,
    and get_model() would recurse into a KeyError rather than falling back.
    """
    from tests.kit.conftest import TEST_CONFIG

    assert TEST_CONFIG.default_model_id in MODELS_BY_ID
    assert TEST_CONFIG.title_model_id in MODELS_BY_ID


def test_model_ids_are_unique():
    """Duplicate IDs would silently shadow one another in MODELS_BY_ID."""
    from chat_kit.llm.models import ALL_MODELS

    ids = [m.id for m in ALL_MODELS]
    assert len(ids) == len(set(ids))


def test_thinking_and_temperature_cannot_both_be_enabled():
    """
    Anthropic rejects that combination, so a spec setting both would break every
    request to that model. ModelSpec refuses to construct one.
    """
    import pytest

    from chat_kit.llm.models import ModelSpec, Provider

    with pytest.raises(ValueError, match="mutually exclusive"):
        ModelSpec(
            id="bad/model",
            display_name="Bad",
            provider=Provider.ANTHROPIC,
            api_model_name="bad",
            prompt_price_per_mtok=1.0,
            completion_price_per_mtok=2.0,
            supports_temperature=True,
            supports_thinking=True,
        )


def test_output_ceilings_match_what_providers_allow():
    """
    Measured on 2026-08-07, and per model for the same reason as the cache
    multipliers: providers set it per model.

    Anthropic's four all report `max_tokens: 128000` on the live Models API.
    DeepInfra accepted a 999,999-token request on every model it serves us, so
    64,000 is our choice rather than its ceiling - comfortably above the longest
    generation measured (8,192, which truncated) and far inside a 1M context.

    Since 2026-09-12 (research/0037, decision 4) 64,000 is also the repo-wide
    default for a model not measured lower, and the ceiling is no longer probed
    per model: DeepSeek-V4.1-Flash carries it although only 32,768 was sent to
    that id, and OpenAI's four - which could not be measured, the account has
    no credits so every request 402s first - moved from the old 32,000 default
    to it. A 400 on every request to one of them is what a wrong value looks
    like, and the ceiling is the field to check first.
    """
    expected = {
        "anthropic/claude-fable-5": 128_000,  # retired 2026-08-27
        "anthropic/claude-opus-5": 128_000,  # retired 2026-10-15
        "anthropic/claude-opus-5-5": 128_000,  # retired 2026-12-22
        "anthropic/claude-opus-5-6": 128_000,
        "anthropic/claude-opus-4-8": 128_000,  # retired 2026-08-27
        "anthropic/claude-sonnet-5": 128_000,  # retired 2026-10-15
        "anthropic/claude-sonnet-5-5": 128_000,
        "anthropic/claude-sonnet-4-6": 128_000,  # retired 2026-08-27
        "openai/gpt-5.6-sol": 64_000,  # retired 2026-10-27
        "openai/gpt-5.6-terra": 64_000,  # retired 2026-10-27
        # Inside the 128,000 output cap on both model pages (llm-catalogue 0009).
        "openai/gpt-6.1-sol": 64_000,
        "openai/gpt-6.1-terra": 64_000,
        # Inside the 128,000 cap on both model pages; a 64,000 request completed on
        # each, 2026-11-18 (llm-catalogue 0011, 0012).
        "openai/gpt-6.2-sol": 64_000,
        "openai/gpt-6.2-astra": 64_000,  # replaced by 6.3 Astra 2026-12-13
        # Accepted a 64,000 request, 2026-12-13 (llm-catalogue 0013).
        "openai/gpt-6.3-astra": 64_000,
        "openai/gpt-5.6-luna": 64_000,
        "openai/gpt-5.5": 64_000,  # retired 2026-11-15
        "deepinfra/zai-org/GLM-5.2": 64_000,
        "deepinfra/zai-org/GLM-5.3-Flash": 64_000,
        # Accepted a 64,000-token request on the 2026-08-29 probe.
        "deepinfra/zai-org/GLM-5.3": 64_000,
        "deepinfra/deepseek-ai/DeepSeek-V4-Pro": 64_000,  # retired 2026-08-22
        "deepinfra/deepseek-ai/DeepSeek-V4-Pro-0813": 64_000,
        "deepinfra/deepseek-ai/DeepSeek-V4-Flash": 64_000,  # retired 2026-08-22
        "deepinfra/deepseek-ai/DeepSeek-V4-Flash-0731": 64_000,  # retired 2026-09-11
        # 32,768 was sent and accepted (the clinic app 0169, 2026-09-11); 64,000 is the
        # repo rule, not a measurement on this id. Retired 2026-10-18.
        "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash": 64_000,
        # 64,000 sent on every call of llm-catalogue 0004's probe, 2026-10-18.
        "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1017": 64_000,  # replaced 2026-12-17
        # The house ceiling (0037); not in the suite until it set a Together key.
        "together/deepseek-ai/DeepSeek-V4.1-Flash-1017": 64_000,  # replaced 2026-12-17
        # 64,000 sent on every call of llm-catalogue 0014's probe, on both, 2026-12-17.
        "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash-1214": 64_000,
        "together/deepseek-ai/DeepSeek-V4.1-Flash-1214": 64_000,
        # What the clinic app sent it on every request from 2026-09 (its research 0120).
        "together/zai-org/GLM-5.3": 32_768,
        "deepinfra/moonshotai/Kimi-K3": 64_000,
        "deepinfra/Qwen/Qwen3.8-2.4T-A95B": 64_000,  # retired 2026-10-15
        "deepinfra/Qwen/Qwen3.8-27B": 64_000,
        # The house ceiling, inside DeepInfra's unpublished cap like the rest.
        "deepinfra/XiaomiMiMo/MiMo-V2.6-Pro": 64_000,
    }

    for model_id, ceiling in expected.items():
        if model_id in MODELS_BY_ID:
            assert MODELS_BY_ID[model_id].max_output_tokens == ceiling, model_id

    unmeasured = MODELS_BY_ID.keys() - expected.keys()
    assert not unmeasured, (
        f"no measured output ceiling recorded for {sorted(unmeasured)} - a value above "
        f"what the model allows is a 400 on every request to it, so check, do not guess"
    )
