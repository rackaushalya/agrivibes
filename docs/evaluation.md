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
