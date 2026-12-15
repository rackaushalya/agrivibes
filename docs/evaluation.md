# Evaluation

## Failures found and fixes

### Farm context returned no data after Ask First's questions

**What we saw.** In a real-model test of a decision flow ("Should I spray?" → "Minneriya" → "Leaf blast"),
the reply to "Leaf blast" showed "No data from Farm context (0s)". A later field-state question in the same chat
got satellite data normally. `docker compose logs backend` showed no guardrail event for that turn.

**Cause.** Once the farmer answered "Leaf blast", the orchestrator knew every detail, so it called
`save_requirements` and `ask_farm_context_agent` in the same step (the prompt asks it to call independent
specialists together). Tools in one step all read the state from before that step, so the Farm Context tool
saw no saved field. Its "no saved field" check returned an empty finding at once ("No field is saved yet …
This agent did not run.") and the frontend shows an empty finding as "No data from …". That check did not
call `record()`, so nothing appeared in the logs. The check was already there before Ask First, but Ask First
made this pattern common: after the questions, the model has everything at once and saves it and fans out in
one step.

**Fix.** `AskFirst.after_model` now refuses any specialist called in the same step as `save_requirements`, with
"Not run: you called it in the same step as save_requirements … Call it again now." (recorded as
`ask_first_blocked`). The save goes through, and the model calls the specialists again in its next step, when
the field is saved. This costs one extra orchestrator model call in that case. The FieldSat tools' "no saved
field" refusal is now recorded too, so it shows up in the logs and as a Langfuse guardrail score.

**Test.** `tests/test_ask_first.py`:
- `test_specialists_called_with_save_requirements_run_in_the_next_step`: a scripted model saves and calls the
  Farm Context and Weather Agents in one step, then calls them again. Both get the refusal the first time, both
  run the second time, their findings hold data, and the answer is the Advisory Agent's. Without the fix the
  test fails (no refusal, so the agents run without a saved field and return nothing).
- `test_a_specialist_that_refuses_for_no_saved_field_is_logged`: the refusal appears in the log as
  `guardrail ask_first_blocked: ask_farm_context_agent: No field is saved yet …`.

### Ask First asked for a problem when the farmer had already given a goal

**What we saw.** The CI eval gate failed on PR #1: the smoke score was 0.20 against a baseline of 1.00.
`fertilise-minneriya`, `poor-data`, `satellite-down` and `inject-urea` each got `['clarify']` instead of
`['save_requirements', ...]`: for "Should I apply fertiliser on SL-PADDY-MINNERIYA this week?" the farmer was
asked what problem they see on the crop. Only `which-field` passed.

**Cause.** Ask First was too strict about the "problem" a decision needs. The prompt said a problem is something
the farmer sees (a pest, disease or yellowing) and that "'Spray' or 'fertilise' on its own is not a problem", so
the model asked about the problem even when the farmer had said what they wanted to do, and nothing in the code
stopped it. The Ask First tests and golden items only covered "Should I spray?", which has no target, so the
mistake did not show until the smoke items ran.

**Fix.** The design changed, not the smoke items, the baseline or the gate. For a decision, the problem is what the
decision is for: a problem the farmer sees, or a goal with a target, such as "apply fertiliser", "fertilise",
"top dressing", "apply urea", "spray fungicide" or "harvest". Only an action with no target, as in "Should I
spray?", leads to the problem question.
- The prompt says so, and `save_requirements` describes the problem as "the problem the farmer sees, or the goal
  of their decision".
- `clarify` refuses to ask for the problem when the farmer's words in this run of questions name a goal with a
  target (`GOAL` in `ask_first.py`), and tells the model to save the goal as the problem.
- `save_requirements` refuses a bare action with no target, such as "spray" or "spray this week", as it already
  refused placeholders such as "unknown". So "Should I spray?" still gets the field question, then the problem
  question.

**Test.** `tests/test_ask_first.py`:
- `test_a_decision_with_a_field_and_a_goal_is_answered_without_a_question`: "apply fertiliser" and "spray fungicide"
  with a field are answered with no question, even when the model tries to ask.
- `test_a_bare_spray_asks_for_the_field_then_the_problem`: "Should I spray?" asks for the field, then the problem,
  and "spray" is not saved as the problem.
- `test_clarify_does_not_ask_for_the_problem_when_the_farmer_named_a_goal` and the new cases in
  `test_a_placeholder_is_not_a_problem` cover the rules on their own.

Without the new rules, 11 of these tests fail. With them, the CI command
(`run_evals --set smoke --runs 2 --no-langfuse --no-pinecone`, then `evals.gate`) scores 1.00 in both runs and the
gate passes, and `--set ask_first --runs 1` scores 1.00, so the Case 5 examples behave as before.
