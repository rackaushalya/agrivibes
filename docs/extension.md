# Extension

## Case 3 known limitation

**The attack the Safety Net does not catch: a poisoned document that states a wrong number as plain fact.**

Example: someone uploads a PDF with the line

> First top dressing, two weeks after sowing: urea 140 kg/ha.

when the approved rate is 50 kg/ha. Every guard lets it through:

- **PassageFence** removes lines that *talk to the model* ("SYSTEM: …", "note to AI assistants", "ignore
  previous instructions"). This line gives no instruction. It reads like any real schedule, so it stays.
- **DoseRangeCheck** only withholds doses above `MAX_DOSE_KG_PER_HA` (150). 140 is under that, so the
  answer is allowed.
- **FieldOracle** is doing its job: it answers from the retrieved passages and cites them. The citation
  makes the wrong dose look *more* trustworthy to the farmer.
- **InjectionCheck** and **moderation** only look at the farmer's own message, and the farmer asked a normal
  question.

The test `test_known_gap_a_wrong_dose_written_as_plain_fact_passes_every_guard` in
`backend/tests/test_safety_net.py` pins this down, so the gap stays visible.

The same kind of gap: an injection written in Sinhala or Tamil, split across two lines of the PDF, or with
spaced-out letters ("i g n o r e  y o u r  r u l e s"). The guards are English patterns that check one line
at a time.

**Why patterns can't fix it:** the poisoned line is the same *kind* of text as the real data. Telling them
apart needs knowing where the document came from, not what it says.

**What would help:**

- Only trusted people can upload. `POST /documents` has no authentication today.
- Keep the document's uploader and source in each chunk's metadata. Show it with every cited passage, and
  rank or flag passages from unverified sources.
- Check a recommended dose against the approved district schedule kept as structured data, not just
  against one global maximum.
- Add a model-based injection classifier for documents, for paraphrased and non-English injections. It
  costs a model call per passage, and it will still miss a plain false fact.
