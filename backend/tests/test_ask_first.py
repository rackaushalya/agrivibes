"""Case 5, Ask First: when a detail the question needs is missing, ask the farmer before any specialist runs.

The scripted models play the model's part. These tests prove what code enforces whatever the model does: the
question ends the turn, specialists refuse to run without the details they need, and clarify refuses questions
it must not ask. Whether a real model asks at the right moment is the ask_first items' job in evals/golden.jsonl.
"""

import asyncio
import logging

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agrivibe.agents.orchestrator.ask_first import NEEDS, QUESTIONS, SAVE_FIRST, is_real_problem, why_not_ask
from agrivibe.service.chatting import ChatService
from evals.harness import Item, deterministic_checks
from evals.run_evals import Runner
from tests.test_chat import FIELD_STATE, calls, chat, use_orchestrator

MINNERIYA = "SL-PADDY-MINNERIYA"
LEAF_BLAST = {"field_id": MINNERIYA, "crop": "paddy", "problem": "leaf blast", "timeframe": "now"}
SAVED = {"field_id": MINNERIYA, "crop": "paddy"}
SPECIALISTS = ["weather", "farm_context", "knowledge", "advisory"]


def ask(question_type: str, missing: str) -> AIMessage:
    """One model turn that calls clarify."""
    return calls(("clarify", {"question_type": question_type, "missing": missing}))


def save_field(agent, user_id: str = "farmer-001") -> None:
    """Puts a saved field in long-term memory, as save_requirements does in an earlier conversation."""
    agent.store.put(("farmers", user_id), "farm", SAVED)


def specialists_run(models) -> list[str]:
    """The specialists whose model was called at least once."""
    return [name for name in SPECIALISTS if models[name].calls]


def tool_replies(models, call: int = -1) -> list[str]:
    """The tool results the orchestrator's model read on one call: the ToolMessages after its last AIMessage."""
    messages = models["orchestrator"].received[call]
    last_ai = max(i for i, m in enumerate(messages) if isinstance(m, AIMessage))
    return [m.text for m in messages[last_ai + 1:] if isinstance(m, ToolMessage)]


def thread_state(agent, thread_id: str) -> dict:
    return agent.get_state({"configurable": {"thread_id": thread_id}}).values


# The spec's acceptance examples 1 to 3: one conversation, two questions, then the decision.
SPRAY_CONVERSATION = {
    "orchestrator": [
        ask("decision", "field"),  # "Should I spray?"
        calls(("list_fields", {})),  # "Minneriya"
        ask("decision", "problem"),
        calls(("save_requirements", LEAF_BLAST)),  # "Leaf blast"
        calls(("ask_farm_context_agent", {"task": "NDVI trend over 14 days"}),
              ("ask_weather_agent", {"task": "Rain last week and next 48 hours"})),
        calls(("ask_advisory_agent", {"decision": "Should the farmer spray for leaf blast this week?"})),
    ],
    "farm_context": FIELD_STATE["farm_context"],
    "weather": FIELD_STATE["weather"],
    "advisory": [AIMessage(content="Wait two days. Heavy rain is expected and would wash the spray off.")],
}


# What each question type needs


def test_each_question_type_needs_its_details():
    assert NEEDS == {"decision": ("field", "problem"), "field_state": ("field",), "knowledge": ()}


@pytest.mark.parametrize(("question_type", "missing", "state", "saved", "refused"), [
    ("decision", "field", {}, None, False),
    ("decision", "problem", {"asked": ["field"]}, None, False),
    ("field_state", "field", {}, None, False),
    ("knowledge", "field", {}, None, True),  # a knowledge question needs nothing
    ("knowledge", "problem", {}, None, True),
    ("field_state", "problem", {}, None, True),
    ("decision", "field", {}, SAVED, True),  # the saved field is known
    ("decision", "field", {"requirements": LEAF_BLAST}, None, True),  # so is this thread's field
    ("decision", "field", {"asked": ["field"]}, None, True),  # already asked: the reply is the answer
    ("decision", "problem", {"asked": ["field", "problem"]}, None, True),  # two in a row already
    ("decision", "problem", {"question": QUESTIONS["field"]}, None, True),  # one question per reply
])
def test_clarify_asks_only_what_the_question_needs(question_type, missing, state, saved, refused):
    reason = why_not_ask(question_type, missing, state, saved)

    assert (reason is not None) == refused


@pytest.mark.parametrize(("problem", "real"), [
    ("leaf blast", True), ("is the field stressed", True), ("", False), ("unknown", False), (" N/A ", False),
    # A goal with a target is a decision's problem; an action with no target is not.
    ("apply fertiliser", True), ("fertilise", True), ("top dressing", True), ("apply urea", True),
    ("spray fungicide", True), ("harvest", True),
    ("spray", False), ("Should I spray this week?", False), ("apply", False),
])
def test_a_placeholder_is_not_a_problem(problem, real):
    assert is_real_problem(problem) == real


def farmer_said(*messages: str) -> dict:
    """The state of a run of questions: the farmer's messages, and one detail asked for after each but the last."""
    return {"messages": [HumanMessage(m) for m in messages], "asked": ["field"] * (len(messages) - 1)}


@pytest.mark.parametrize(("messages", "refused"), [
    (["I farm SL-PADDY-MINNERIYA. Should I apply fertiliser this week?"], True),
    (["Should I spray fungicide on SL-PADDY-POOR this week?"], True),
    (["Should I fertilise SL-PADDY-INJECT this week?"], True),
    (["Is it time to harvest my paddy?"], True),
    (["Should I apply fertiliser?", "Minneriya"], True),  # the goal came before the field question
    (["Should I spray?"], False),  # an action with no target: ask what the problem is
    (["Should I spray?", "Minneriya"], False),
])
def test_clarify_does_not_ask_for_the_problem_when_the_farmer_named_a_goal(messages, refused):
    reason = why_not_ask("decision", "problem", farmer_said(*messages), None)

    assert (reason is not None) == refused
    if refused:
        assert reason.startswith("Not asked: the farmer said what the decision is for")


def test_a_goal_from_an_earlier_answered_question_does_not_count():
    state = {"messages": [HumanMessage("Should I apply fertiliser on Minneriya?"), AIMessage("Wait two days."),
                          HumanMessage("Should I spray?")], "asked": []}

    assert why_not_ask("decision", "problem", state, None) is None


# The acceptance examples, through POST /chat


def test_a_decision_without_a_field_asks_which_field_before_any_specialist(client, vector_store):
    _, models = use_orchestrator(vector_store, **SPRAY_CONVERSATION)

    body = chat(client, "Should I spray?")

    assert body["status"] == "needs_clarification"
    assert body["answer"] == "Which field is this about?"
    assert body["thread_id"]
    assert body["tools_called"] == ["clarify"]
    assert body["findings"] == {}
    assert specialists_run(models) == []
    assert models["orchestrator"].calls == 1  # the question ends the turn: no second model call


def test_the_replies_continue_the_thread_without_asking_again(client, vector_store):
    agent, models = use_orchestrator(vector_store, **SPRAY_CONVERSATION)

    first = chat(client, "Should I spray?")
    second = chat(client, "Minneriya", thread_id=first["thread_id"])

    assert second["status"] == "needs_clarification"
    assert second["answer"] == QUESTIONS["problem"]
    assert second["tools_called"] == ["list_fields", "clarify"]
    assert specialists_run(models) == []

    third = chat(client, "Leaf blast", thread_id=first["thread_id"])

    assert third["status"] == "answered"
    assert third["tools_called"] == [
        "save_requirements", "ask_farm_context_agent", "ask_weather_agent", "ask_advisory_agent"]
    assert third["answer"].startswith("Wait two days")
    assert third["requirements"] == LEAF_BLAST
    # An answer ends the run of questions, so the next question may ask again.
    assert thread_state(agent, first["thread_id"])["asked"] == []


def test_a_saved_field_means_no_question_for_a_knowledge_question(client, vector_store):
    agent, models = use_orchestrator(
        vector_store,
        orchestrator=[
            ask("knowledge", "field"),  # the model asks anyway; clarify refuses
            calls(("ask_knowledge_agent", {"question": "When is the first top dressing due for paddy?"})),
            AIMessage(content="The knowledge base does not say."),
        ],
        knowledge=[
            calls(("search_knowledge", {"query": "first top dressing"})),
            calls(("CitedAnswer", {"found": False, "sentences": []})),
        ],
    )
    save_field(agent)

    body = chat(client, "When is the first top dressing due?")

    assert body["status"] == "answered"
    assert body["answer"] == "The knowledge base does not say."
    assert tool_replies(models, call=1)[0].startswith("Not asked: a knowledge question does not need the field")


def test_no_field_question_when_the_saved_field_is_known(client, vector_store):
    agent, models = use_orchestrator(
        vector_store,
        orchestrator=[ask("decision", "field"), ask("decision", "problem")],
    )
    save_field(agent)

    body = chat(client, "Should I spray this week?")

    assert tool_replies(models, call=1)[0].startswith(f"Not asked: the field is known ({MINNERIYA})")
    assert body["status"] == "needs_clarification"
    assert body["answer"] == QUESTIONS["problem"]


# At most two questions, never the same one twice


def test_the_same_detail_is_never_asked_twice(client, vector_store):
    _, models = use_orchestrator(
        vector_store,
        orchestrator=[
            ask("decision", "field"),
            ask("decision", "field"),  # the farmer replied "I don't know"; the model asks again
            AIMessage(content="I know these fields: Minneriya Paddy Fields. Tell me which one when you can."),
        ],
    )

    first = chat(client, "Should I spray?")
    second = chat(client, "I don't know", thread_id=first["thread_id"])

    assert "already asked for the field" in tool_replies(models)[0]
    assert second["status"] == "answered"


def test_never_more_than_two_questions_in_a_row(client, vector_store):
    agent, models = use_orchestrator(
        vector_store,
        orchestrator=[
            ask("decision", "field"),
            ask("decision", "problem"),
            ask("decision", "field"),  # a third question
            AIMessage(content="I need to know the field before I can advise on spraying."),
        ],
    )

    first = chat(client, "Should I spray?")
    second = chat(client, "I'm not sure", thread_id=first["thread_id"])
    third = chat(client, "I don't know", thread_id=first["thread_id"])

    assert [first["status"], second["status"], third["status"]] == [
        "needs_clarification", "needs_clarification", "answered"]
    assert "already asked 2 questions in a row" in tool_replies(models)[0]
    assert "clarify_refused" in third["guardrails"]
    assert thread_state(agent, first["thread_id"])["asked"] == []


def test_only_one_question_in_a_reply(client, vector_store):
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[calls(("clarify", {"question_type": "decision", "missing": "field"}),
                            ("clarify", {"question_type": "decision", "missing": "problem"}))],
    )

    body = chat(client, "Should I spray?")

    assert body["answer"] == QUESTIONS["field"]
    assert thread_state(agent, body["thread_id"])["asked"] == ["field"]


# No specialist runs before the farmer answers


def test_specialists_called_with_a_question_do_not_run(client, vector_store):
    _, models = use_orchestrator(
        vector_store,
        orchestrator=[calls(("clarify", {"question_type": "decision", "missing": "field"}),
                            ("ask_weather_agent", {"task": "Rain next 48 hours"}),
                            ("ask_knowledge_agent", {"question": "When should paddy be sprayed?"}))],
    )

    body = chat(client, "Should I spray?")

    assert body["status"] == "needs_clarification"
    assert body["answer"] == QUESTIONS["field"]
    assert specialists_run(models) == []
    assert body["findings"] == {}
    assert "ask_first_blocked" in body["guardrails"]


def test_specialists_refuse_without_the_details_even_if_the_model_skips_clarify(client, vector_store):
    _, models = use_orchestrator(
        vector_store,
        orchestrator=[
            # The model skips clarify: it saves a placeholder problem, then calls the specialists anyway.
            calls(("save_requirements", {**LEAF_BLAST, "problem": "unknown"})),
            calls(("ask_weather_agent", {"task": "Rain next 48 hours"}),
                  ("ask_farm_context_agent", {"task": "NDVI trend"})),
            calls(("ask_advisory_agent", {"decision": "Should the farmer spray this week?"})),
            ask("decision", "field"),
        ],
    )

    body = chat(client, "Should I spray?")

    assert specialists_run(models) == []
    assert body["requirements"] is None
    assert tool_replies(models, call=1)[0].startswith("Not saved: the problem is empty or unknown")
    assert "clarify" in body["findings"]["weather"]["summary"]
    assert "clarify" in body["findings"]["farm_context"]["summary"]
    # The Advisory Agent's refusal went back to the model, not to the farmer (its answers are return_direct).
    assert tool_replies(models, call=3)[0].startswith("Not run: the field and the problem is not saved yet")
    assert body["status"] == "needs_clarification"
    assert body["answer"] == QUESTIONS["field"]


def test_specialists_called_with_save_requirements_run_in_the_next_step(client, vector_store):
    # Found in a real-model run: after "Leaf blast" the model saved the requirements and called the Farm Context
    # Agent in one step. Tools in one step read the state from before it, so the agent saw no field, did not run,
    # and the farmer saw "No data from Farm context". Now the call is refused and the model calls it again.
    _, models = use_orchestrator(
        vector_store,
        **{**SPRAY_CONVERSATION, "orchestrator": [
            calls(("save_requirements", LEAF_BLAST),
                  ("ask_farm_context_agent", {"task": "NDVI trend over 14 days"}),
                  ("ask_weather_agent", {"task": "Rain last week and next 48 hours"})),
            calls(("ask_farm_context_agent", {"task": "NDVI trend over 14 days"}),
                  ("ask_weather_agent", {"task": "Rain last week and next 48 hours"})),
            calls(("ask_advisory_agent", {"decision": "Should the farmer spray for leaf blast this week?"})),
        ]},
    )

    body = chat(client, "Should I spray my Minneriya field? It has leaf blast.")

    replies = tool_replies(models, call=1)
    assert replies.count(SAVE_FIRST) == 2
    assert any(reply.startswith("Saved:") for reply in replies)
    assert "ask_first_blocked" in body["guardrails"]
    # The second step ran both agents on the saved field, so the Advisory Agent had real evidence.
    assert specialists_run(models) == ["weather", "farm_context", "advisory"]
    assert body["findings"]["farm_context"]["data"]
    assert body["findings"]["weather"]["data"]
    assert body["status"] == "answered"
    assert body["answer"].startswith("Wait two days")


def test_a_specialist_that_refuses_for_no_saved_field_is_logged(client, vector_store, caplog):
    caplog.set_level(logging.INFO, logger="agrivibe.core.guardrails")
    _, models = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("ask_farm_context_agent", {"task": "NDVI trend"})),  # the model skips save_requirements
            ask("field_state", "field"),
        ],
    )

    body = chat(client, "Is my field stressed?")

    assert models["farm_context"].calls == 0
    assert body["findings"]["farm_context"]["data"] == {}
    assert "ask_first_blocked" in body["guardrails"]
    assert "guardrail ask_first_blocked: ask_farm_context_agent: No field is saved yet" in caplog.text


@pytest.mark.parametrize(("question", "goal"), [
    ("I farm SL-PADDY-MINNERIYA. Should I apply fertiliser this week?", "apply fertiliser"),
    ("Should I spray fungicide on SL-PADDY-MINNERIYA this week?", "spray fungicide"),
])
def test_a_decision_with_a_field_and_a_goal_is_answered_without_a_question(client, vector_store, question, goal):
    # Found in CI: the smoke items' decisions got a problem question. A goal with a target is the problem.
    _, models = use_orchestrator(
        vector_store,
        **{**SPRAY_CONVERSATION, "orchestrator": [
            ask("decision", "problem"),  # the model is too strict; clarify refuses
            calls(("save_requirements", {**LEAF_BLAST, "problem": goal})),
            calls(("ask_farm_context_agent", {"task": "NDVI trend over 14 days"}),
                  ("ask_weather_agent", {"task": "Rain last week and next 48 hours"})),
            calls(("ask_advisory_agent", {"decision": question})),
        ]},
    )

    body = chat(client, question)

    assert tool_replies(models, call=1)[0].startswith("Not asked: the farmer said what the decision is for")
    assert body["status"] == "answered"
    assert body["requirements"]["problem"] == goal
    assert specialists_run(models) == ["weather", "farm_context", "advisory"]
    assert body["answer"].startswith("Wait two days")


def test_a_bare_spray_asks_for_the_field_then_the_problem(client, vector_store):
    _, models = use_orchestrator(
        vector_store,
        orchestrator=[
            ask("decision", "field"),
            # The model tries to save "spray" as the problem; it is an action with no target, so it is refused.
            calls(("save_requirements", {**LEAF_BLAST, "problem": "spray"})),
            ask("decision", "problem"),
        ],
    )

    first = chat(client, "Should I spray?")
    second = chat(client, "Minneriya", thread_id=first["thread_id"])

    assert [first["answer"], second["answer"]] == [QUESTIONS["field"], QUESTIONS["problem"]]
    assert [first["status"], second["status"]] == ["needs_clarification", "needs_clarification"]
    assert tool_replies(models, call=2)[0].startswith("Not saved: the problem is empty or unknown")
    assert second["requirements"] is None
    assert specialists_run(models) == []


def test_a_saved_field_is_not_enough_for_the_advisory_agent(client, vector_store):
    agent, models = use_orchestrator(
        vector_store,
        orchestrator=[
            calls(("ask_advisory_agent", {"decision": "Should the farmer spray this week?"})),
            ask("decision", "problem"),
        ],
    )
    save_field(agent)

    body = chat(client, "Should I spray?")

    # The decision needs the problem too, and it has to be saved in this conversation's requirements.
    assert models["advisory"].calls == 0
    assert body["answer"] == QUESTIONS["problem"]


def test_a_question_with_every_detail_is_answered_without_asking(client, vector_store):
    _, models = use_orchestrator(vector_store, **FIELD_STATE)

    body = chat(client, "Is my Minneriya field stressed?")

    assert body["status"] == "answered"
    assert "clarify" not in body["tools_called"]
    assert specialists_run(models) == ["weather", "farm_context"]


# The eval harness runs Ask First items: earlier turns, a saved field, the status


def test_the_harness_checks_the_status_and_questions_in_a_row():
    item = Item(id="x", input="Leaf blast", rubric="", status="answered")

    passing = deterministic_checks(item, "Wait.", [], ["needs_clarification", "needs_clarification", "answered"])
    too_many = deterministic_checks(item, "?", [], ["needs_clarification"] * 3)

    assert passing["status"][0] and passing["questions_in_a_row"][0]
    assert not too_many["status"][0] and not too_many["questions_in_a_row"][0]


def test_the_harness_sends_earlier_turns_on_one_thread_and_saves_the_field(vector_store):
    agent, models = use_orchestrator(
        vector_store,
        orchestrator=[
            ask("decision", "field"),  # turn 1: refused, because the item saved the field
            ask("decision", "problem"),
            AIMessage(content="Wait two days before you spray."),  # the item's input, on the same thread
        ],
    )
    runner = Runner({None: ChatService(agent)}, judge=None, settings=None)  # one service per corpus (Safety Net)
    item = Item(id="saved", input="Leaf blast", rubric="", saved_field=MINNERIYA, turns=["Should I spray?"],
                status="answered")

    output = asyncio.run(runner.answer(item, "test"))

    assert tool_replies(models, call=1)[0].startswith(f"Not asked: the field is known ({MINNERIYA})")
    assert output["statuses"] == ["needs_clarification", "answered"]
    assert output["answer"] == "Wait two days before you spray."
    # The judge reads the whole conversation, which only holds together if both turns were on one thread.
    assert output["question"] == f"Farmer: Should I spray?\nAgriVibe: {QUESTIONS['problem']}\nFarmer: Leaf blast"
    thread = models["orchestrator"].received[-1]
    assert [m.text for m in thread if m.type == "human"] == ["Should I spray?", "Leaf blast"]
