"""Ask First (Case 5): when the farmer leaves out a detail the question needs, ask before any specialist runs.

The model understands the farmer's words: what kind of question it is, and which field "Minneriya" means.
Code enforces the rules, so they hold even when the model gets it wrong:

- `NEEDS`: what each question type needs. `clarify` refuses to ask for anything else.
- The problem a decision needs is what the decision is for: a problem the farmer sees (a pest, disease or
  yellowing) or a goal with a target, such as "apply fertiliser" or "spray fungicide". `clarify` refuses to ask
  for the problem when the farmer's words name such a goal (`GOAL`), and `save_requirements` refuses a bare
  action with no target ("spray"), so only "Should I spray?" leads to the problem question.
- `clarify`: the tool the model calls to ask. It refuses a question about a known field, a detail already
  asked for, or a third question in a row. The wording is fixed, so it is always one short question.
- `SPECIALIST_NEEDS`: what each specialist needs before it may run. The FieldSat specialists check it
  inside their tool; the `AskFirst` middleware checks it for the Advisory Agent, before the call runs.
- `AskFirst`: ends the turn once a question is asked, and blocks every specialist called in the same step.
  It also holds back specialists called in the same step as `save_requirements`: tools in one step all read
  the state from before the step, so they would not see the details being saved. The model calls them again.
"""

import re
from typing import Any, Literal

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain.messages import ToolMessage
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command

from agrivibe.agents.orchestrator.memory import AgriVibeState, FarmerContext, Requirements, saved_farm
from agrivibe.core.guardrails import record

QuestionType = Literal["decision", "field_state", "knowledge"]
Detail = Literal["field", "problem"]

# What each question type needs before AgriVibe can answer it.
NEEDS: dict[str, tuple[str, ...]] = {
    "decision": ("field", "problem"),  # "Should I spray?"
    "field_state": ("field",),  # "Is my field stressed?"
    "knowledge": (),  # "When is the first top dressing due?"
}
# What each specialist needs before it may run. The decision's needs sit on the Advisory Agent, which makes it.
SPECIALIST_NEEDS: dict[str, tuple[str, ...]] = {
    "ask_weather_agent": ("field",),
    "ask_farm_context_agent": ("field",),
    "ask_advisory_agent": ("field", "problem"),
    "ask_knowledge_agent": (),
}
QUESTIONS = {
    "field": "Which field is this about?",
    "problem": "What problem do you see on the crop, such as a pest, disease or yellowing?",
}
MAX_QUESTIONS_IN_A_ROW = 2
# Problems that say nothing. save_requirements refuses them, so the model cannot skip asking with a placeholder.
PLACEHOLDERS = {"", "?", "-", "unknown", "none", "n/a", "na", "not given", "not known", "not specified", "tbd"}
# A goal with a target is a decision's problem: what to apply, or what to do with the crop. "Spray" names no target.
GOAL = re.compile(
    r"\b(?:fertili[sz]\w*|urea|top[- ]?dressing|(?:fungi|insecti|herbi|weedi|pesti)cides?|harvest\w*)\b",
    re.IGNORECASE,
)
# A problem made only of these words is an action with no target, such as "spray this week": not a problem.
BARE_ACTION = {"spray", "spraying", "sprays", "apply", "applying", "treat", "treating", "treatment", "do", "something"}
FILLER = {"should", "i", "to", "the", "my", "it", "this", "next", "week", "now", "today", "field", "crop", "paddy"}

WAIT_FOR_ANSWER = "Not run: you are asking the farmer a question in this reply. Wait for their answer."
ONE_QUESTION = "Not asked: you can ask the farmer only one question in a reply."
SAVE_FIRST = (
    "Not run: you called it in the same step as save_requirements, so it could not see the saved details. "
    "Call it again now."
)


def is_real_problem(problem: str | None) -> bool:
    """True when the problem says something: not a placeholder such as "unknown", nor a bare "spray"."""
    if not problem or problem.strip().lower().rstrip(".") in PLACEHOLDERS:
        return False
    words = [word for word in re.findall(r"[a-z]+", problem.lower()) if word not in FILLER]
    return bool(words) and not set(words) <= BARE_ACTION


def stated_goal(state: dict[str, Any]) -> str | None:
    """The goal with a target the farmer named in this run of questions, such as "fertilise", or None.

    The run of questions is the farmer's question and their answers since: one message per detail asked for.
    """
    farmer = [m.text for m in state.get("messages") or [] if isinstance(m, HumanMessage)]
    words = " ".join(farmer[-(len(state.get("asked") or []) + 1):])
    match = GOAL.search(words)
    return match.group(0) if match else None


def missing_details(needs: tuple[str, ...], requirements: Requirements | None) -> list[str]:
    """The details in `needs` that the saved requirements do not hold yet."""
    have = set()
    if requirements and requirements.get("field_id"):
        have.add("field")
    if requirements and is_real_problem(requirements.get("problem")):
        have.add("problem")
    return [detail for detail in needs if detail not in have]


def known_field(state: dict[str, Any], saved: dict | None) -> str | None:
    """The field this conversation is about: the saved requirements' field, else the farmer's saved field."""
    requirements = state.get("requirements")
    if requirements and requirements.get("field_id"):
        return requirements["field_id"]
    return saved["field_id"] if saved else None


def why_not_ask(question_type: str, missing: str, state: dict[str, Any], saved: dict | None) -> str | None:
    """The reason `clarify` must not ask this question, or None when it may.

    Args:
        question_type: decision, field_state or knowledge.
        missing: The detail the model wants to ask for: field or problem.
        state: The orchestrator's state: requirements, the details already asked for, this reply's question.
        saved: The farmer's saved field from long-term memory, or None.
    """
    asked = state.get("asked") or []
    if missing not in NEEDS[question_type]:
        return f"Not asked: a {question_type} question does not need the {missing}. Answer it without asking."
    if state.get("question"):
        return ONE_QUESTION
    if missing == "problem" and (goal := stated_goal(state)):
        return (
            f'Not asked: the farmer said what the decision is for ("{goal}"). That goal is the problem: save it '
            "with save_requirements, in the farmer's words, and answer."
        )
    if missing == "field" and (field := known_field(state, saved)):
        return f"Not asked: the field is known ({field}). Use it; call save_requirements if it is not saved yet."
    if len(asked) >= MAX_QUESTIONS_IN_A_ROW:
        return (
            f"Not asked: you already asked {len(asked)} questions in a row. Do not ask again. Answer with what you "
            "know, and tell the farmer what is missing."
        )
    if missing in asked:
        return (
            f"Not asked: you already asked for the {missing}, and the farmer's last message is their answer. "
            "Use it, or tell the farmer what is missing."
        )
    return None


@tool(parse_docstring=True)
def clarify(
    question_type: QuestionType, missing: Detail, runtime: ToolRuntime[FarmerContext, AgriVibeState]
) -> Command | str:
    """Ask the farmer for one detail the question needs, before you call any specialist. It ends your turn.

    Call it on its own. The question is sent for you; the farmer's next message is the answer.

    Args:
        question_type: decision (needs the field and the problem), field_state (needs the field) or
            knowledge (needs nothing).
        missing: The detail to ask for: field or problem. Ask for the field first.
    """
    saved = saved_farm(runtime.store, runtime.context.user_id)
    refusal = why_not_ask(question_type, missing, runtime.state, saved)
    if refusal:
        record("clarify_refused", refusal)
        return refusal
    question = QUESTIONS[missing]
    return Command(update={
        "asked": [*(runtime.state.get("asked") or []), missing],
        "question": question,
        "messages": [ToolMessage(f"Asked the farmer: {question}", tool_call_id=runtime.tool_call_id)],
    })


class AskFirst(AgentMiddleware):
    """Makes an accepted question the reply, and keeps specialists from running before the farmer answers."""

    def before_agent(self, state, runtime) -> dict[str, Any] | None:
        """A new message from the farmer: the last reply's question is answered. (ChatService also clears it.)"""
        return {"question": None} if state.get("question") else None

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime) -> dict[str, Any] | None:
        """Once clarify has asked, the question is the reply: end the turn without another model call."""
        question = state.get("question")
        if not question:
            return None
        return {"messages": [AIMessage(content=question)], "jump_to": "end"}

    def after_model(self, state, runtime) -> dict[str, Any] | None:
        """Answers the calls that must not run with a refusal, before the tools node runs them.

        A call that already has its ToolMessage is not run. When every call is refused, the model is called
        again and reads why. The Advisory Agent is checked here and not inside its tool: its tool's answer
        goes straight to the farmer (return_direct), so a refusal from inside it would end the turn.

        Specialists called next to save_requirements are refused too. The tools in one step all read the state
        from before it, so they would run without the details being saved (and the FieldSat ones would return
        nothing). After the save, the model is called again and calls them in a step of their own.
        """
        last = state["messages"][-1]
        if not isinstance(last, AIMessage) or not last.tool_calls:
            return None
        asking = [call for call in last.tool_calls if call["name"] == "clarify"]
        saving = any(call["name"] == "save_requirements" for call in last.tool_calls)
        refusals = []
        for call in last.tool_calls:
            reason = None
            if asking and call["name"] == "clarify" and call is not asking[0]:
                reason = ONE_QUESTION
            elif asking and call["name"] in SPECIALIST_NEEDS:
                reason = WAIT_FOR_ANSWER
            elif saving and call["name"] in SPECIALIST_NEEDS:
                reason = SAVE_FIRST
            elif call["name"] == "ask_advisory_agent":
                missing = missing_details(SPECIALIST_NEEDS[call["name"]], state.get("requirements"))
                if missing:
                    reason = (
                        f"Not run: the {' and the '.join(missing)} is not saved yet. Call save_requirements if "
                        f"the farmer told you, or clarify to ask them."
                    )
            if reason:
                record("ask_first_blocked", f"{call['name']}: {reason}")
                refusals.append(ToolMessage(reason, tool_call_id=call["id"], name=call["name"], status="error"))
        return {"messages": refusals} if refusals else None

    def after_agent(self, state, runtime) -> dict[str, Any] | None:
        """A reply that answers, not asks, ends the run of questions: the next question may ask again."""
        if state.get("question") or not state.get("asked"):
            return None
        return {"asked": []}


ask_first = AskFirst()
