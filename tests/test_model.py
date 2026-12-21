"""The model layer, tested with no network: the one door (``ask``), the fake, record and replay.

The real Gemini adapter is checked here only through a stand-in for Google's SDK, for the parts
that are our code (reading usage, naming why it stopped). Whether Google still accepts our
schemas is a question only the real API can answer: see ``test_gemini_live.py``.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest
from factories import APPROVE, extraction, investigation, new_state, policy, prior_claims

from casefile.bounds import MIN_USEFUL_OUTPUT_TOKENS, Price
from casefile.contracts import (
    BudgetLimits,
    Extraction,
    HaltReason,
    Investigation,
    ReviewVerdict,
    RunStatus,
)
from casefile.env import load_env
from casefile.model import (
    DEFAULT_MODEL,
    PRICES,
    Finish,
    ModelReply,
    ModelRequest,
    RecordingClient,
    ReplayClient,
    ReplayMismatch,
    ScriptedClient,
    ScriptExhausted,
    UnknownModel,
    ask,
    price_for,
)
from casefile.model.gemini import GeminiClient, MissingApiKey

SYSTEM = "You extract claim fields."
PROMPT = "Documents: ..."


def ask_extraction(state, client, **kw):
    return ask(
        state,
        client,
        node="extractor",
        system=SYSTEM,
        prompt=kw.pop("prompt", PROMPT),
        output_type=Extraction,
        **kw,
    )


def tight(state, **limits):
    return state.evolve(limits=BudgetLimits(**limits))


# --- the happy path ----------------------------------------------------------------------


def test_a_valid_answer_comes_back_as_the_contract_and_is_billed():
    client = ScriptedClient([extraction()])
    answer = ask_extraction(new_state(), client)

    assert answer.value == extraction()
    assert answer.error is None
    used = answer.state.usage
    assert used.input_tokens == answer.reply.input_tokens > 0
    assert used.output_tokens == answer.reply.output_tokens > 0
    assert used.usd == pytest.approx(client.price.usd(used.input_tokens, used.output_tokens))
    assert answer.state.status is RunStatus.RUNNING


def test_the_request_carries_the_contracts_own_schema():
    client = ScriptedClient([extraction()])
    ask_extraction(new_state(), client)
    request, _ = client.requests[0]
    assert request.schema == Extraction.model_json_schema()
    assert (request.node, request.system, request.prompt) == ("extractor", SYSTEM, PROMPT)


# --- anything but a complete, valid answer stops the claim ----------------------------


@pytest.mark.parametrize(
    "text",
    [
        "not json at all",
        "{}",  # JSON, but required fields missing
        json.dumps({**extraction().model_dump(mode="json"), "notes": "extra field"}),
        json.dumps({**extraction().model_dump(mode="json"), "estimate_total_cents": -5}),
    ],
    ids=["not-json", "missing-fields", "extra-field", "negative-money"],
)
def test_an_answer_that_is_not_the_contract_halts_as_invalid_output(text):
    answer = ask_extraction(new_state(), ScriptedClient([text]))

    assert answer.value is None
    assert answer.state.status is RunStatus.HALTED
    assert answer.state.halt_reason is HaltReason.INVALID_OUTPUT
    assert "Extraction" in answer.error
    assert answer.reply.text == text  # kept, so the trace can show what the model wrote
    assert answer.state.usage.output_tokens > 0  # a bad answer is still paid for


def test_an_answer_cut_off_at_the_cap_halts_even_before_parsing():
    long = extraction(incident_summary="x" * 600)
    assert len(long.model_dump_json()) / 4 > MIN_USEFUL_OUTPUT_TOKENS  # longer than the cap
    client = ScriptedClient([long])

    answer = ask_extraction(new_state(), client, wanted_output_tokens=MIN_USEFUL_OUTPUT_TOKENS)

    assert answer.reply.finish is Finish.MAX_TOKENS
    assert answer.reply.output_tokens == MIN_USEFUL_OUTPUT_TOKENS
    assert answer.state.halt_reason is HaltReason.INVALID_OUTPUT
    assert "incomplete" in answer.error


def test_a_blocked_answer_halts_even_if_its_text_would_parse():
    reply = ModelReply(extraction().model_dump_json(), 100, 50, Finish.BLOCKED)
    answer = ask_extraction(new_state(), ScriptedClient([reply]))
    assert answer.value is None
    assert answer.state.halt_reason is HaltReason.INVALID_OUTPUT


# --- the budget is checked before the call ---------------------------------------------


def test_a_call_the_budget_cannot_cover_is_never_made():
    client = ScriptedClient([extraction()])
    state = tight(new_state(), max_usd=0.0001)

    answer = ask_extraction(state, client)

    assert client.requests == []  # the model was never asked
    assert answer.value is None
    assert answer.state.halt_reason is HaltReason.USD_BUDGET
    assert answer.error.startswith("refused")


def test_the_output_cap_given_to_the_model_shrinks_with_the_budget():
    roomy, scarce = ScriptedClient([extraction()]), ScriptedClient([extraction()])
    ask_extraction(new_state(), roomy)
    ask_extraction(tight(new_state(), max_usd=0.005), scarce)

    (_, roomy_cap), (_, scarce_cap) = roomy.requests[0], scarce.requests[0]
    assert roomy_cap == 2_048
    assert MIN_USEFUL_OUTPUT_TOKENS <= scarce_cap < roomy_cap


def test_the_fake_complains_when_asked_more_often_than_scripted():
    with pytest.raises(ScriptExhausted):
        ask_extraction(new_state(), ScriptedClient([]))


# --- prices ----------------------------------------------------------------------------


def test_every_model_we_can_use_has_a_price():
    assert DEFAULT_MODEL in PRICES
    for price in PRICES.values():
        assert price.input_per_mtok > 0 and price.output_per_mtok > 0


def test_a_model_without_a_price_is_refused_before_anything_else():
    with pytest.raises(UnknownModel):
        price_for("gemini-from-the-future")
    with pytest.raises(UnknownModel):  # even with a key, no price means no budget
        GeminiClient("gemini-from-the-future", api_key="unused")


def test_the_gemini_client_needs_a_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(MissingApiKey):
        GeminiClient()


# --- the request fingerprint -----------------------------------------------------------


def test_the_request_key_changes_with_anything_that_could_change_the_answer():
    base = ModelRequest("extractor", SYSTEM, PROMPT, Extraction.model_json_schema())
    variants = [
        ModelRequest("investigator", SYSTEM, PROMPT, base.schema),
        ModelRequest("extractor", SYSTEM + ".", PROMPT, base.schema),
        ModelRequest("extractor", SYSTEM, PROMPT + ".", base.schema),
        ModelRequest("extractor", SYSTEM, PROMPT, Investigation.model_json_schema()),
    ]
    keys = {base.key("m")} | {v.key("m") for v in variants} | {base.key("other-model")}
    assert len(keys) == len(variants) + 2
    assert base.key("m") == ModelRequest(**vars(base)).key("m")  # and only with those


# --- record once, replay exactly --------------------------------------------------------


def three_asks(state, client):
    """A small run: extract, investigate, review. Stops early if a step halts the claim."""
    a = ask_extraction(state, client)
    if a.value is None:
        return a.state
    b = ask(
        a.state.evolve(extraction=a.value),
        client,
        node="investigator",
        system="You investigate.",
        prompt=a.value.model_dump_json(),
        output_type=Investigation,
    )
    if b.value is None:
        return b.state
    investigated = b.state.evolve(
        policy=policy(), prior_claims=prior_claims(), investigation=b.value
    )
    c = ask(
        investigated,
        client,
        node="reviewer",
        system="You review.",
        prompt=b.value.model_dump_json(),
        output_type=ReviewVerdict,
    )
    return c.state.evolve(reviews=(*c.state.reviews, c.value)) if c.value else c.state


def test_a_recorded_run_replays_to_the_same_final_state(tmp_path):
    path = tmp_path / "run.jsonl"
    live = ScriptedClient([extraction(), investigation(), APPROVE])
    recorded = three_asks(new_state(), RecordingClient(live, path))

    replayer = ReplayClient(path)
    replayed = three_asks(new_state(), replayer)

    assert replayed == recorded  # same answers, same tokens, same dollars
    assert replayed.usage.usd > 0
    assert replayer.unused == 0
    assert replayer.price == live.price


def test_a_recording_is_plain_readable_json_lines(tmp_path):
    path = tmp_path / "run.jsonl"
    three_asks(new_state(), RecordingClient(ScriptedClient([extraction(), "nope"]), path))

    lines = [json.loads(s) for s in path.read_text().splitlines()]
    assert lines[0] == {"kind": "header", "format": 1, "model": "scripted", **vars(Price(1, 4))}
    assert [line["kind"] for line in lines[1:]] == ["count", "reply", "count", "reply"]
    assert lines[-1]["text"] == "nope"  # the bad answer that stopped the run is on record
    assert lines[-1]["finish"] == "stop"


def test_a_halted_run_replays_to_the_same_halt(tmp_path):
    path = tmp_path / "run.jsonl"
    recorded = three_asks(new_state(), RecordingClient(ScriptedClient([extraction(), "{}"]), path))
    assert recorded.halt_reason is HaltReason.INVALID_OUTPUT
    assert three_asks(new_state(), ReplayClient(path)) == recorded


def test_replay_refuses_a_run_that_asks_something_different(tmp_path):
    path = tmp_path / "run.jsonl"
    ask_extraction(new_state(), RecordingClient(ScriptedClient([extraction()]), path))
    with pytest.raises(ReplayMismatch, match="token count"):
        ask_extraction(new_state(), ReplayClient(path), prompt="a different packet")


def test_replay_refuses_a_run_with_a_different_budget_left(tmp_path):
    path = tmp_path / "run.jsonl"
    ask_extraction(new_state(), RecordingClient(ScriptedClient([extraction()]), path))
    with pytest.raises(ReplayMismatch, match="output cap"):
        ask_extraction(tight(new_state(), max_usd=0.005), ReplayClient(path))


def test_replay_refuses_to_answer_more_than_was_recorded(tmp_path):
    path = tmp_path / "run.jsonl"
    ask_extraction(new_state(), RecordingClient(ScriptedClient([extraction()]), path))
    replayer = ReplayClient(path)
    ask_extraction(new_state(), replayer)
    with pytest.raises(ReplayMismatch):
        ask_extraction(new_state(), replayer)


def test_replay_refuses_a_file_that_is_not_a_recording(tmp_path):
    path = tmp_path / "notes.jsonl"
    path.write_text('{"kind": "reply"}\n')
    with pytest.raises(ReplayMismatch):
        ReplayClient(path)


# --- the Gemini adapter's own logic, against a stand-in for the SDK --------------------


def fake_sdk_response(text, finish="STOP", prompt=120, out=40, thoughts=None, candidates=True):
    usage = SimpleNamespace(
        prompt_token_count=prompt, candidates_token_count=out, thoughts_token_count=thoughts
    )
    reason = SimpleNamespace(value=finish)
    return SimpleNamespace(
        text=text,
        usage_metadata=usage,
        candidates=[SimpleNamespace(finish_reason=reason)] if candidates else [],
    )


def gemini_with(response):
    client = GeminiClient(api_key="unused")  # building the SDK client makes no network call
    sent = {}

    def generate_content(*, model, contents, config):
        sent.update(model=model, contents=contents, config=config)
        return response

    client._client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    return client, sent


def request():
    return ModelRequest("extractor", SYSTEM, PROMPT, Extraction.model_json_schema())


def test_gemini_sends_the_schema_the_cap_and_temperature_zero():
    client, sent = gemini_with(fake_sdk_response("{}"))
    client.generate(request(), 777)
    config = sent["config"]
    assert config.response_json_schema == Extraction.model_json_schema()
    assert config.response_mime_type == "application/json"
    assert config.max_output_tokens == 777
    assert config.temperature == 0
    assert config.system_instruction == SYSTEM
    assert sent["contents"] == PROMPT


def test_gemini_bills_thinking_tokens_as_output():
    client, _ = gemini_with(fake_sdk_response("{}", prompt=100, out=40, thoughts=300))
    reply = client.generate(request(), 2_048)
    assert (reply.input_tokens, reply.output_tokens) == (100, 340)


@pytest.mark.parametrize(
    ("raw", "finish"),
    [
        ("STOP", Finish.STOP),
        ("MAX_TOKENS", Finish.MAX_TOKENS),
        ("SAFETY", Finish.BLOCKED),
        ("RECITATION", Finish.OTHER),
    ],
)
def test_gemini_stop_reasons_map_onto_ours(raw, finish):
    client, _ = gemini_with(fake_sdk_response("{}", finish=raw))
    assert client.generate(request(), 2_048).finish is finish


def test_a_prompt_gemini_blocks_outright_comes_back_blocked():
    client, _ = gemini_with(fake_sdk_response(None, candidates=False))
    reply = client.generate(request(), 2_048)
    assert (reply.text, reply.finish) == ("", Finish.BLOCKED)


# --- .env ------------------------------------------------------------------------------


def test_load_env_reads_keys_skips_comments_and_never_overrides(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("# a comment\n\nCASEFILE_A=one\nCASEFILE_B='two'\nCASEFILE_C=file\n")
    monkeypatch.delenv("CASEFILE_A", raising=False)
    monkeypatch.delenv("CASEFILE_B", raising=False)
    monkeypatch.setenv("CASEFILE_C", "shell")

    load_env(env)

    assert os.environ["CASEFILE_A"] == "one"
    assert os.environ["CASEFILE_B"] == "two"
    assert os.environ["CASEFILE_C"] == "shell"  # the real environment wins
    monkeypatch.delenv("CASEFILE_A")
    monkeypatch.delenv("CASEFILE_B")


def test_load_env_without_a_file_does_nothing(tmp_path):
    load_env(tmp_path / "missing.env")


# --- reasoning: room to think before answering ------------------------------------------


def test_a_node_allowed_to_reason_gets_room_for_it_and_no_other_node_does(tmp_path):
    client = ScriptedClient([extraction(), investigation(), APPROVE], reasoning={"reviewer": "low"})
    three_asks(new_state(), client)
    caps = {req.node: cap for req, cap in client.requests}
    assert caps == {"extractor": 2_048, "investigator": 2_048, "reviewer": 2_048 + 2_048}


def test_reasoning_room_is_reserved_in_the_budget_too():
    # A budget that covers a plain answer but not the reasoning room shrinks the cap instead
    # of overspending: the reservation is checked before the call, as for any output.
    small = new_state().evolve(limits=BudgetLimits(max_usd=0.02))
    plain = ScriptedClient([extraction()])
    thinking = ScriptedClient([extraction()], reasoning={"extractor": "high"})
    ask_extraction(small, plain)
    ask_extraction(small, thinking)
    assert plain.requests[0][1] == 2_048
    assert 2_048 < thinking.requests[0][1] < 2_048 + 8_192


def test_an_unknown_reasoning_level_is_refused():
    with pytest.raises(ValueError, match="unknown reasoning level"):
        ask_extraction(new_state(), ScriptedClient([extraction()], reasoning={"extractor": "max"}))
    with pytest.raises(ValueError, match="unknown reasoning level"):
        GeminiClient(api_key="unused", reasoning={"reviewer": "lots"})


def test_a_recording_remembers_the_reasoning_so_the_replay_asks_the_same(tmp_path):
    path = tmp_path / "run.jsonl"
    live = ScriptedClient([extraction(), investigation(), APPROVE], reasoning={"reviewer": "low"})
    recorded = three_asks(new_state(), RecordingClient(live, path))
    header = json.loads(path.read_text().splitlines()[0])
    assert header["reasoning"] == {"reviewer": "low"}

    replayer = ReplayClient(path)
    assert three_asks(new_state(), replayer) == recorded  # same caps, or replay would refuse
    assert replayer.reasoning == {"reviewer": "low"}


def test_a_recording_without_reasoning_keeps_its_old_header(tmp_path):
    path = tmp_path / "run.jsonl"
    three_asks(new_state(), RecordingClient(ScriptedClient([extraction(), "nope"]), path))
    assert "reasoning" not in json.loads(path.read_text().splitlines()[0])


def test_resuming_a_recording_with_a_different_reasoning_setting_is_refused(tmp_path):
    path = tmp_path / "run.jsonl"
    RecordingClient(ScriptedClient([], reasoning={"reviewer": "low"}), path)
    with pytest.raises(ReplayMismatch, match="reasoning"):
        RecordingClient(ScriptedClient([]), path, keep=0)


def test_gemini_reasons_only_on_the_nodes_it_was_told_to():
    client, sent = gemini_with(fake_sdk_response("{}"))
    client._reasoning = {"reviewer": "low"}
    client.generate(request(), 2_048)  # the extractor
    assert sent["config"].thinking_config is None
    client.generate(ModelRequest("reviewer", SYSTEM, PROMPT, {}), 4_096)
    assert sent["config"].thinking_config.thinking_level.value == "LOW"


def test_an_answer_cut_off_at_a_cap_the_budget_shrank_is_a_budget_halt():
    # The same too-long answer, but now the cap is small because the money ran low, not
    # because the caller asked for a small one. The halt names the dollar ceiling.
    long = "x" * 4_000  # about 1,000 tokens; the cut happens before any parsing
    tight = new_state().evolve(limits=BudgetLimits(max_usd=0.0015))  # room for about 370
    answer = ask_extraction(tight, ScriptedClient([long]))
    assert MIN_USEFUL_OUTPUT_TOKENS <= answer.reply.output_tokens < 2_048
    assert answer.reply.finish is Finish.MAX_TOKENS
    assert answer.state.halt_reason is HaltReason.USD_BUDGET
    assert answer.state.usage.usd <= 0.0015


def test_a_budget_halt_from_a_shrunk_cap_names_the_token_ceiling_when_that_binds():
    long = "x" * 4_000
    tight = new_state().evolve(limits=BudgetLimits(max_tokens=400))
    answer = ask_extraction(tight, ScriptedClient([long]))
    assert answer.reply.finish is Finish.MAX_TOKENS
    assert answer.state.halt_reason is HaltReason.TOKEN_BUDGET
