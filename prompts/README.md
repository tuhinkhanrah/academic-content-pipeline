# Prompt templates

The canonical prompt files are grouped by CLI command:

| Command | Command prompts | Shared prompts and profiles |
| --- | --- | --- |
| `extract` | `commands/extract/` (extraction, instruction-page classification, retry) | `shared/core/`, `shared/grading/`, `exams/instructions/` |
| `generate-questions` | `commands/generate-questions/` (generation, type allocation) | `shared/core/`, `shared/assessment/`, `shared/grading/`, `exams/tutorial/` |
| `generate-paper` | `commands/generate-paper/` (generation, batch planning, reference analysis) | `shared/core/`, `shared/assessment/`, `shared/grading/`, `exams/instructions/`, `exams/syllabus/` |
| `generate-tutorial` | `commands/generate-tutorial/` (generation, review, fix, math repair) | `shared/core/`, `exams/tutorial/` |
| `syllabus proposal` | `commands/syllabus-proposal/` (test-only, primary-first exam chapter mapping) | None |
| `translate-artifacts` | `commands/translate-artifacts/` (translation, retry) | `shared/core/` |

These are inventories, not a second prompt selection mechanism: CLI options,
output formats and workflow phases determine which files are used. The remote
backend additionally uses `agent/runtime_fragments.md`. Fixing existing tutorial
HTML uses the review/fix phases without the generation phase.

The former `core/`, `extractor/`, `generator/`, `grading/`, `instructions/` and
`translator/` locations no longer exist as duplicate directories or symlinks.
The pipeline recognizes known old built-in paths in prompt options, templates,
and compatible checkpoint identities. External tools that open those paths
directly must use the canonical paths above.

Runtime fragment files use `<!-- prompt: name -->` and `<!-- end prompt -->`
as delimiters. Keep each pair and its name intact; the delimiters are not sent
to the model. Whitespace between delimiters is significant. Tutorial runtime
sections use `###` headings. Values such as `{{correct}}` are supplied by the
pipeline; preserve their names. Source text is inserted as data, not processed
as another template. Do not put credentials in any template.

The code computes counts and grading values and validates the resulting
artifacts. Coordinate changes to audit markers, JSON shapes, grading tags,
question types or upload behavior with their validators and tests.

Finish ongoing runs before editing prompts. Some checkpoint and reference
analysis caches track the content of relevant prompt files: new extraction and
paper-batch checkpoints reject changed fingerprints on resume, and reference
analysis reruns when its prompt changes. Whole-file hashes can also invalidate
work when an unused section changes. Older checkpoints and reference profiles
without fingerprints remain reusable with a warning; their original prompts
cannot be verified. New extraction checkpoints compare active rule-file
content rather than filenames; rules for other output formats do not affect
their identity. For older extraction checkpoints,
the pipeline reconstructs the historical rules hash; mismatches still block
resume. Batch source identities recognize the known path migration, and spec
file changes are accepted only when the old digest can be reconstructed.
Explicitly configured prompt files must exist.

Older extraction checkpoints cannot verify the historical content of rules or
prompts when no fingerprints were saved. Custom rule-path changes may prevent
their resume because their old paths cannot be recovered from a hash. Batch
specs and syllabuses still retain path-sensitive identities outside the known
built-in migration; arbitrary moves or edits may require the original paths.
Chapter chunk caches hash the assembled model request, including custom prompt
path labels, so moving a custom prompt can require regeneration. Built-in prompt
labels retain their historical spelling to preserve compatible request hashes.

These fingerprints are not a universal output cache or a guarantee that every
input is tracked. In particular, tutorial workflows can skip existing outputs
even after prompts change. Use a fresh output or a supported force option when
changes must apply to previously generated material.
