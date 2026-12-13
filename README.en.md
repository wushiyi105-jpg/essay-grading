# Essay Grading

Rule-based facts first, model commentary second — not a pure LLM wrapper. Built for a Chinese
language teaching group to grade one essay at a time and produce actionable revisions.

## Division of labour

- **Program owns the facts**: word count, paragraph count and lengths, opening/closing share,
  paragraph balance, over-long sentences, comma splices, repeated filler words, vague modifiers,
  typos from a fixed table, mixed Chinese/English punctuation, plus deterministic dimension
  scores (content / structure / language / convention), total score and band.
- **Model owns the judgement**: an 80-500 character summary, layered annotations
  (word / sentence / paragraph / whole text), local revisions, and 3-5 genuine highlights.

Formal artifact: **essay annotations with a revision sheet**. Any failed gate aborts the run;
nothing is stored and no fake success is produced.

## Sample facts

The synthetic sample is a 527-character grade-7 narrative (7 paragraphs, 16 sentences) with
4 planted typos, one 97-character sentence, one comma splice, one repeated filler word, mixed
punctuation in three paragraphs and one over-short paragraph:

| Item | Result |
| --- | --- |
| Rule hits | 11 (5 blocking: 4 typos + 1 long sentence; 6 reminders) |
| Dimensions | content 100 / structure 92 / language 82 / convention 59 |
| Total | 87.3 (良好 / good) |
| Gates | 18 checks across 7 families; 11 annotations, 5 revisions, 3 highlights |

The same input yields the same numbers and the same `EG-` review id on any machine.

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"

python -m essay_grading intake --input examples/essay-grading-case.json --out draft.json
LLM_BASE_URL=... LLM_MODEL=... python -m essay_grading run \
  --input examples/essay-grading-case.json --db build/essay-grading.sqlite3
uvicorn essay_grading.iface.web:app --reload
```

CLI: `intake / run / show / export / revise / confirm / history / doctor`.
Web: `GET /`, `POST /intake`, `POST /reviews`, `GET /reviews`, `GET /reviews/{id}`,
`GET /reviews/{id}/card`, `GET /reviews/{id}/sheet`, `POST /reviews/{id}/edits`,
`POST /reviews/{id}/confirm`, `GET /sample`, `GET /healthz`.

Missing model config, timeouts, non-2xx responses, empty content, malformed JSON and any failed
gate are explicit failures (CLI exit 3, Web 502/422).

## Limits

- Only issues the rule set can see: irony, off-topic content, fabricated material are out of scope;
- typos rely on a fixed table, no full-document language-model proofreading;
- scores are deterministic formulas, not human rater scores;
- no real student corpus or teacher scoring yet; no concurrency or multi-user isolation.

## Author

Anastasia Wells · GitHub @wuAnastasia Wells105-jpg · VictoriaParrett@outlook.com
