# Academic Content Pipeline Command Reference

Run every command below from the `academic-content-pipeline` repository directory.
Examples use Bash syntax.

```bash
cd /path/to/academic-content-pipeline
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
```

Alternatively, install the dependencies from the requirements file:

```bash
python -m pip install -r requirements.txt
```

Set the API credentials used by the selected pipeline operations:

```bash
export GEMINI_API_KEY="..."
export MISTRAL_API_KEY="..."
export GCS_BUCKET_NAME="..."  # Needed for remote mode unless --bucket-name is supplied.
export MISTRAL_OCR_MODEL="mistral-ocr-latest"  # Optional OCR model override.
```

The unified package command is:

```bash
python -m academic_content_pipeline.unified_pipeline <mode-or-task> [task] [options]
```

The package also installs the shorter entry point:

```bash
academic-content-pipeline <mode-or-task> [task] [options]
```

## Shared chapter sources and offline index

`generate-tutorial`, `generate-questions`, and their path-mirrored runners now
accept chapter-syllabus YAML as well as existing PDF/Markdown sources. YAML is
validated and normalized to Markdown internally; generation, output names,
question types/marks, and existing checkpoint handling remain in the same
pipeline. Unrelated YAML paper/spec templates are not chapter inputs.
See the [source schema](../competitive-exams-chapters/README.md). Replace and
review the explicitly marked dummy syllabi before generating real exam content.
Title-only chapter sources have `placeholder: true` and an empty `topics` list;
these must be completed and reviewed before generating tutorials or questions.
AI generation still requires the credentials above.

The separate index command is **offline** and needs no API credentials:

```bash
PYTHONPATH=src python -m academic_content_pipeline.chapter_index \
  --source-root ../competitive-exams-chapters \
  --output-root ../competitive-exams-chapters-moodle \
  --language english \
  --language english,bengali \
  --language english,hindi \
  --output ../competitive-exams-chapters-moodle/chapter-index.review.json
```

Use `--exam`, `--class-level`, or `--subject` for a bounded inventory. Output must
be a new file, outside the source repository; compare a new snapshot with the
previous one rather than overwriting reviewed metadata. Roots are explicit and
must be separate, existing, non-nested directories.

The version-1 `chapter-index` JSON contains stable scoped chapter identities,
titles, ordering, source-relative references/checksums, and each requested
language variant's tutorial/question assets, actual/target counts, missing
planned files and readiness issues. For NEET PDFs, titles come only from the
existing one-to-one mapped `markdown/<code>.md`, never from the NCERT code or a
new OCR call. The first top-level heading after a standalone chapter/unit-number
label is the title candidate; later OCR-promoted example/summary headings are
not competing titles. Missing headings and inferred title accuracy need review. The numeric
NCERT filename suffix supplies a sorting weight (e.g. 101 before 201), not a
claim about printed chapter numbering. YAML supplies explicit titles and may
supply an order; a missing order is reported unless a subject manifest provides it.
When a subject has a `chapter-order.yaml`, the index requires every chapter ID
exactly once and uses that sequence instead of individual YAML order values or
inferred filename weights. It
records the order file's relative path and SHA-256; rebuild the index and
proposals after editing the ordering.

New successful tutorial/question generation writes `<artifact>.source.json`
provenance sidecars. HTML-engine PDF generation records both the saved HTML and
PDF. The index checks source/content hashes, planned/completed question files,
saved XML checksums/category markers and actual question counts. Legacy assets
without sidecars remain visible but explicitly source-unverified: indexing does
not fabricate historical provenance or regenerate them. Indexing currently
requires the split question-type manifest (`*_question_types.json`); non-split
outputs are reported as missing that inventory, not silently declared complete.
Requested question counts are informational; completed, verified XML may
contain a different actual count.
Standalone translation and HTML re-render commands do not backfill sidecars.

This is structural/integrity preflight, not validation of syllabus completeness,
HTML image/formula rendering, Moodle question semantics, or negative marking.
The [course proposal generator](https://github.com/tuhinkhanrah/bosonance-moodle-cli/blob/main/scripts/course-template-generator/README.md)
consumes this index; it does not duplicate PDF/YAML discovery.

For new Moodle XML, the default [tagging instructions](prompts/shared/core/naming_and_tags_rules.md)
use kebab-case tag keys and values, such as `standard:neet-ug` and
`typology:calculation-mcq`. The typology values correspond to the canonical
question-type catalog; Moodle's XML question type is a separate field. AI
classification needs review, particularly when a type is ambiguous. Updating
the prompt does not rewrite existing XML or tags already imported into Moodle.
Generated statement-based questions use exact counts from two through six.
Older `statement-based-multi` files and checkpoints are not automatically
reclassified; review their questions before assigning an exact count. Preserve
historical questions with more than six statements without truncating them.
Do not resume an older in-progress extraction using the new tagging rules
without reviewing its saved batches; use a fresh extraction to avoid mixing
tag conventions.

### NCERT Exemplar crosswalk

The reviewed
[source crosswalk](../competitive-exams-chapters/ncert-exemplar-crosswalk.yaml)
maps all 81 PDFs currently under `neet-ug/ncert` to the Exemplar chapter
identities in `question-papers-vault/ncert-exemplar-question-bank`.
It records 81 matched chapter associations, including the Class 11 and Class 12
p-block NEET supplements, and 16 explicitly unmapped Exemplar chapters.
The source set may supplement newer textbooks with old NCERT material required
by NEET. Regenerate the resolved map and index to include the Class 12 mapping.

Resolve and verify it offline:

```bash
PYTHONPATH=src python -m academic_content_pipeline.exemplar_crosswalk \
  --crosswalk ../competitive-exams-chapters/ncert-exemplar-crosswalk.yaml \
  --chapter-root ../competitive-exams-chapters \
  --exemplar-root ../question-papers-vault/ncert-exemplar-question-bank \
  --output ../competitive-exams-chapters-moodle/ncert-exemplar-map.review.json
```

This command requires the existing `pdftotext` executable (Poppler). It reads
embedded PDF text locally, not OCR or AI. It validates scoped identities,
same-class/subject associations, unique assignments and complete accounting of
all chapter/Exemplar source files. Source paths and SHA-256 hashes are derived
automatically. Missing title evidence downgrades an association to review-required;
title text alone never overrides a stored edition review decision.
The output is deterministic, contains no machine-specific absolute paths and
must be a new file outside both source repositories.

The supplied associations were individually reviewed; this resolver checks
their integrity/evidence rather than automatically guessing mappings. Typography,
line wrapping, punctuation and inserted unit numbers are normalized for title
evidence. Explicit aliases cover Measurement/Measurements, System/Systems and
Principle/Principles. The d-/f-block Exemplar title was also visually checked:
its existing OCR Markdown incorrectly names alpha/beta blocks, so the PDF is
the authority; no generated artifact was rewritten.

The resulting map records chapter association, not question-level syllabus
approval. It deliberately does not compare question counts or redefine grades.
Review-required associations must not be automatically used for apply.
Source-set/language boundaries and the Class 11 mock rule remain unchanged
(Exemplar quizzes are chapter-level, not full-length mocks).

### Include Exemplar quiz inventories in the chapter index

```bash
PYTHONPATH=src python -m academic_content_pipeline.chapter_index \
  --source-root ../competitive-exams-chapters \
  --output-root ../competitive-exams-chapters-moodle \
  --exemplar-map ../competitive-exams-chapters-moodle/ncert-exemplar-map.review.json \
  --exemplar-source-root ../question-papers-vault/ncert-exemplar-question-bank \
  --exemplar-output-root ../question-papers-vault-moodle/ncert-exemplar-question-bank \
  --language english --language english,bengali --language english,hindi \
  --output ../competitive-exams-chapters-moodle/chapter-index-exemplar.review.json
```

Provide all three Exemplar arguments together; all four source/artifact roots
must be separate existing non-nested directories. Without them, previous
chapter-only indexing remains unchanged. Write a new snapshot, never overwrite.

For each NEET chapter/language, `variants[].exemplar` contains mapped source
identities/PDF hashes, final XML hashes/actual counts, extraction checkpoint
references/hashes, per-file readiness and issues. Matching checks include
chapter-map source hashes, Exemplar source hashes, completed extraction status,
language/exam/category identity, final XML checksums and structure. Missing,
stale, unmapped or review-required material remains explicit; it does not
silently become a deployable quiz. Different counts across languages are allowed.

When the approved map's chapter path/hash matches the current PDF, its reviewed
title becomes the index's display title (`title_origin:
reviewed-exemplar-crosswalk`). This resolves OCR heading/cover-page ambiguity
without changing source IDs, running OCR/AI, or editing generated tutorials.

An earlier integration snapshot covered 80 `ncert` chapters but is not
included in the current checkout. Build a fresh index using the reviewed map
to include the Class 12 p-block mapping and check language-specific readiness.
`ncert-old` is not automatically assigned the `ncert` crosswalk; it remains
explicitly unmapped until separately mapped. No Exemplar source/XML files are
copied or rewritten, and generated question types/grades remain authoritative.
The course generator consumes these inventories as separate chapter quizzes.

## Test-only syllabus proposal CLI

`scripts/run_syllabus_proposal.py` creates a review-only chapter-mapping
proposal from the selected target-year source records and the existing chapter
inventory. It reads the canonical vault/chapter files but never writes to
either repository. OCR artifacts are shared under `_cache/ocr/<pdf-sha256>/`;
year-specific source references and proposals are grouped under
`<output-root>/<target-year>/`. Every proposal is marked as a draft and is not
a canonical `chapter-syllabus`.

The workflow is:

1. Select the exam syllabus as primary and the applicable board sources as
   supporting inputs from the target YAML, filtered by subject.
2. Read supplied OCR Markdown or download the recorded PDFs, verify recorded
   hashes, and OCR PDFs with Mistral.
3. If `--chapter-root` is supplied, read existing chapter IDs/topics as
   candidates for comparison and structural recommendations. Without it, draft
   a coherent chapter structure from the syllabus sources, splitting broad
   official units when the primary syllabus supports distinct substantial
   chapters rather than mechanically making one chapter per unit.
4. Ask Gemini to cover primary requirements, using board sources only for
   organization/cross-checking, validate every cited quote against its source
   text, and report evidence-backed split/create/retitle suggestions.
5. Save the prompt and raw Gemini response in the target year's hidden `.tmp/`
   run directory. Write a validated, unapproved proposal and provenance under
   `proposals/<exam>/<subject>/<run-id>/`. Structural suggestions are for human
   consideration and are never applied by the runner.

Run from the `academic-content-pipeline` repository:

```bash
python scripts/run_syllabus_proposal.py \
  --vault-root ../academic-syllabus-vault \
  --target ../academic-syllabus-vault/targets/2028.yaml \
  --exam jee-main \
  --subject physics \
  --chapter-root ../competitive-exams-chapters \
  --output-root ../academic-syllabus-vault-test-output
```

| Option | Purpose | Default |
|---|---|---|
| `--vault-root PATH` | Vault root containing source records and the target manifest. | Required |
| `--target PATH` | Target-year YAML file inside the vault. | Required |
| `--exam EXAM` | Exam key: `neet-ug`, `jee-advanced`, `jee-main`, or `wbjee`. The exam source is primary; supporting sources follow the documented board mapping. | Required |
| `--subject SUBJECT` | Subject key: `physics`, `chemistry`, `biology`, or `mathematics`. Selects matching listed source records. | Required |
| `--chapter-root PATH` | Optional existing chapter repository root. When supplied, its chapter IDs/topics are read-only candidates for mapping and split recommendations. Omit to propose chapter groupings from syllabus sources alone. | None |
| `--chapter-granularity {minimum,balanced,maximum}` | Prefer broader, conventional, or the finest meaningful chapter boundaries; syllabus coverage and detail remain unchanged. | Existing guidance |
| `--output-root PATH` | Organized output root for shared OCR caches and year-specific proposal runs. Must not overlap the vault or chapter repository, and must be outside Git worktrees. | Required |
| `--source-markdown SOURCE_ID=PATH` | Use supplied Markdown for a selected source instead of downloading and OCRing its PDF. The Markdown is cached by content hash. | None |
| `--prepare-only` | Prepare source materials and save the prompt and run manifest without calling Gemini. Downloads/OCRs only when there is no Markdown override or reusable OCR cache. | False |
| `--refresh-ocr` | Ignore reusable local OCR and force fresh PDF OCR. Mistral still skips upload when the PDF's SHA-256 is already stored remotely. Supplied `--source-markdown` overrides take precedence. | False |
| `--model-name NAME` | Gemini model used to generate the proposal. Requires `GEMINI_API_KEY` unless `--prepare-only` is set. | `gemini-flash-latest` |
| `--ocr-model NAME` | Mistral OCR model used for source PDFs without Markdown overrides or reusable OCR. Requires `MISTRAL_API_KEY` when OCR is needed. | `MISTRAL_OCR_MODEL`, otherwise `mistral-ocr-latest` |

Reference sources may be used for testing even when the target has no approved
sources. The run manifest records their reference-only status and source
hashes. The proposal is always unapproved and requires human verification;
see [the test workflow](docs/syllabus-proposal-testing.md) for staging details.
Matching OCR Markdown, PDFs, and images are reused from the shared hash-keyed
cache. New PDF files use the first source ID as their filename; old caches
containing `source.pdf` remain usable without being renamed. Existing flat `test-*` runs are checked and imported into that cache
when their hashes and provenance match. Mistral also checks for an existing
remote file by its PDF hash before uploading. The run manifest records cache
paths and reuse per source.
The static system instructions live in
[`prompts/commands/syllabus-proposal/system.md`](prompts/commands/syllabus-proposal/system.md).
Each run saves `prompt.md`, `system-prompt.md`, and `ai-response.raw.txt` under
`<target-year>/.tmp/<run-id>/`. The raw response is saved before validation and
retained if validation fails. A failed validation triggers one additional Gemini
request with validation feedback; the retry prompt and response are saved
separately, and the manifest records each attempt and its result. If the retry
also fails, the run remains `validation-failed`.
Progress is logged to stderr, including source reuse, OCR, AI attempts, validation
retries, and output paths; the final run path is printed to stdout.

## Communication modes

The mode determines how the pipeline sends requests to an AI provider.

| Mode | Purpose |
|---|---|
| `context` | Rolling multi-turn chat context; `--memory-span` controls retained turns. |
| `agent` | Managed agent session; `--agent-name` selects the agent. |
| `remote` | Remote sandbox execution with GCS staging; requires `GCS_BUCKET_NAME` or `--bucket-name`. |
| `batch` | Gemini Batch API requests. |

Use mode-first syntax:

```bash
python -m academic_content_pipeline.unified_pipeline agent extract --input-file input/paper.pdf
```

Or task-first syntax:

```bash
python -m academic_content_pipeline.unified_pipeline extract --mode agent --input-file input/paper.pdf
```

Mode-first syntax supports `context`, `agent`, `remote`, and `batch`. Task-first syntax is available for `extract`, `generate-questions`, `generate-paper`, `generate-tutorial`, and `translate-artifacts`.

### Opt-in prompt-only resume and cache reuse

The resumable commands and path-mirrored wrappers accept `--allow-prompt-changes`.
It is disabled by default. When enabled with `--resume` (or when a command
reuses an intermediate cache), saved results may be reused across a prompt
fingerprint change only when the command can independently verify that every
other recorded request input is unchanged. Source PDFs/chapter text, grading
contracts and answer keys, batch plans, adaptive allocations, target language,
and output-integrity checks remain strict. Cache entries without enough
component provenance are regenerated rather than trusted.

Completed outputs and saved AI responses are not rewritten to claim they used
the current prompt. Checkpoints and cache metadata retain the original prompt
fingerprints and append timestamped old/new prompt mappings; new responses
record their own prompt fingerprints. A resumed run can therefore explicitly
contain results produced under more than one prompt version. This option does
not bypass offline regrading guards or permit source, scoring, or plan changes.

## Unified CLI commands

### `extract`

Extract questions from one PDF or a directory of PDFs with Mistral OCR.

```bash
python -m academic_content_pipeline.unified_pipeline agent extract \
  --source-root ../question-papers-vault \
  --input-dir ../question-papers-vault/previous-year-question-bank/neet-ug \
  --output-dir ../question-papers-vault-moodle/previous-year-question-bank/neet-ug
```

Specify exactly one input source: `--input-file` or `--input-dir`.

For an exam-specific output repository, keep the same source root and preserve
the `previous-year-question-bank/<exam>` path inside the output root. For
example, use `--input-dir ../question-papers-vault/previous-year-question-bank/jee-main`
with `--output-dir ../jee-main-question-papers-moodle/previous-year-question-bank/jee-main`.
Repository names do not change the Moodle category or paper identity. Existing
NEET outputs can remain in their current repository until a separate migration.

| Option | Purpose | Default |
|---|---|---|
| `--input-file PATH` | Extract one PDF. | None |
| `--input-dir PATH` | Extract every PDF discovered below a directory. | None |
| `--page-range START END` | Limit extraction to an inclusive 1-based page range. | All pages |
| `--replace-pages START END` | Re-extract and replace saved batches covering this range; requires a checkpoint. | Disabled |
| `--no-instruction-page` | Do not treat a front instruction page as an instruction page. | False |
| `--instruction-page INDEX` | Set the 1-based front instruction page index. | `1` |
| `--instruction-page-model-name NAME` | Gemini model used to classify the instruction page; defaults to `--model-name`. | `--model-name` |
| `--resume` | Resume from validated per-batch checkpoints. | False |
| `--allow-prompt-changes` | Opt in to proven prompt-only checkpoint reuse; records mixed-response provenance. | False |
| `--verify-online` | Verify extracted answers online. | False |
| `--grading-profile PATH` | Apply PDF-specific structured scoring, with either a reviewed key or explicitly unreviewed answers. Requires `--input-file`. | None |
| `--use-grading-profile` | Generate/reuse a Markdown marking profile and propose unreviewed XML grading from its scoped rules. | False |
| `--grading-profile-model NAME` | Independent model used only to analyze the full OCR for marking schemes. | `gemini-3.5-flash-lite` |
| `--force-grading-profile` | Regenerate marking-scheme Markdown; requires `--use-grading-profile`. | False |
| `--default-scheme TEXT` | Fallback if the whole paper contains no scheme. | `correct +1, incorrect 0, unanswered 0` |
| `--repair-invalid-xml` | Attempt AI syntax repair for malformed extraction responses. | False |

Invalid extraction XML automatically triggers a fresh extraction of only the
affected page batch, up to three validation attempts per batch per run. Retries
include the original page input, images, and validation error; they do not
require `--repair-invalid-xml`. Failed responses are retained under the batch
checkpoint's `.failed` directory. If all attempts fail, extraction stops while
preserving completed batches for `--resume`. These validation attempts are
separate from API-error `--retry-limit`.

#### Reviewed historical-paper grading

Scoring and section boundaries change between papers. Prepare a separate
profile from the particular paper's instructions and verified answer key;
never copy current mock-paper rules into a historical paper without checking.
For example:

```yaml
source-sha256: "REPLACE_WITH_LOWERCASE_SHA256_OF_THE_PDF"
sections:
  category-1:
    mode: single-choice
    correct: 1
    incorrect: -0.25
    unanswered: 0
  category-3:
    mode: proportional-multiple-choice
    correct: 2
    incorrect: 0
    unanswered: 0
    partial: true
  numerical:
    mode: numerical
    correct: 4
    incorrect: -1
    unanswered: 0
  conditional:
    mode: conditional-multiple-choice
    correct: 4
    incorrect: -1
    unanswered: 0
    partial: true
    partial-per-correct: 1
  exact:
    mode: exact-multiple-choice
    correct: 4
    incorrect: -2
    unanswered: 0
  bonus:
    mode: bonus-all
    correct: 4
    incorrect: 4
    unanswered: 4
questions:
  "1":
    section: category-1
    correct-options: [2]
  "2":
    section: category-3
    correct-options: [1, 3]
  "3":
    section: numerical
    answers:
      - value: "3.14"
        tolerance: "0.01"
  "4":
    section: conditional
    correct-options: [2, 4]
  "5":
    section: exact
    accepted-sets: [[1], [1, 3]]
  "6":
    section: bonus
```

Obtain the digest with `sha256sum paper.pdf`. Each reviewed question key must
be a quoted, unique source identity; use subject-qualified keys such as
`physics:5` and `chemistry:5` when numbering restarts. The extractor emits the
matching Moodle tag `source-question:physics:5`; Moodle's `idnumber` is not
required. Existing checkpoints with only `idnumber` remain supported if their
grading-contract version matches. List correct option positions starting at 1 in
source order. For numerical questions provide the reviewed values and
tolerances; extracted values must match. This example is illustrative, not a
historical paper's key. Include exactly the questions in the requested page
range; missing, duplicate or unassigned IDs fail validation. A profile is
bound to the PDF digest and its contents and extraction prompt files are bound
to the checkpoint. A changed profile or prompt requires a fresh extraction. Review transcription, option order,
explanations and numerical tolerances before importing: grading validation
does not verify OCR or the supplied key.

The pipeline assigns `grading-policy:policy-N` tags from the section names in
sorted order, sends the exact tag-to-section mapping and scoring rules to AI,
and verifies the selected tag against the reviewed question's section. Policy
numbers are local to the profile, not globally stable; adding or renaming a
section may change them. Unknown, conflicting or duplicate tags fail
validation. Old `idnumber`-based responses without a policy tag retain
backward-compatible routing; new tag-based responses require the policy tag.

If reviewed answers are not available, use a policy-only profile instead:

```yaml
source-sha256: "REPLACE_WITH_LOWERCASE_SHA256_OF_THE_PDF"
answer-key: unreviewed
sections:
  mathematics-section-2:
    mode: conditional-multiple-choice
    correct: 4
    incorrect: -1
    unanswered: 0
    partial: true
    partial-per-correct: 1
```

In this mode AI emits a policy tag and proposed answer fractions or numerical
values. The pipeline applies the mapped scoring and question type, but keeps
every question tagged `review:required`. Neither policy assignments nor answer
keys are verified, and ambiguous or unsupported cases fail instead of being
silently approximated. No source identity or `idnumber` is needed for routing;
the profile is still bound to the source PDF hash. Review the marking scheme,
section assignments, transcription, and answers before graded use. Alternatively,
`--use-grading-profile` can propose unreviewed routing from the generated Markdown,
without a structured profile; see the Markdown workflow below.

The profile supports native single-choice, numerical without deductions, and
proportional multiple-choice with zero if any wrong option is selected.
Negative numerical answers use `bsnegativenum`; conditional multiple-response
and exact-set multiple-response answers use `bsconditional` (version 0.2.0 or
newer for exact-set scoring). Install the corresponding Moodle question-type
plugins from the `bosonance-moodle-plugins` repository (`qtype/`)
before importing those XML types. They target Moodle 5.3.1 and are alpha;
test on an isolated site before production use. Qbank preview/import requires
`local_bosonanceqbank` 1.3.8 or newer, or 1.3.10 or newer for exact-set
scoring. Native Moodle import does not protect against an older plugin silently
ignoring the `exactonly` field; check the installed version first. The conditional type supports the
specific rule expressed by `partial-per-correct`: full marks for all correct
and no wrong selections, that many marks per selected correct option for a
proper subset, and `incorrect` if any wrong option is selected. Other
conditional rules are rejected.
Exact-set scoring gives the configured incorrect mark for any nonempty
selection other than the complete correct set. For multiple alternative exact
sets, use `accepted-sets` instead of `correct-options`, with each set sorted
in ascending 1-based source option order. This requires `bsconditional` 0.3.0
or newer and `local_bosonanceqbank` 1.3.11 or newer for its version guard.
Each listed set earns full marks; all other nonempty selections earn the
incorrect mark. Alternative sets with partial-credit rules remain unsupported.
For a source-verified award of equal positive marks for every response,
including blank, use `bonus-all` with explicitly equal `correct`, `incorrect`
and `unanswered` marks. The question entry contains only its section. Numerical
and single- or multi-choice inputs become `bsbonusnum` and `bsbonuschoice`,
respectively; install the corresponding plugin and `local_bosonanceqbank`
1.3.11 or newer. These types award marks only when a quiz attempt is finished,
not to users who never start one. Explain the bonus in general feedback.
Moodle fractions have finite precision and
XML import accepts only its standard answer fractions; unsupported ratios are
rejected and some representable thirds are approximate. Use deferred feedback
and keep each quiz slot mark equal to its question's `defaultgrade`. Changing
the slot mark later can rescale existing attempts. Cross-course restore from a
separate question bank with embedded files has not been validated; test the
intended backup and restore workflow separately. Without a reviewed
machine-readable profile, extraction remains available but every final XML
question receives `review:required`: both grading and answer keys are unverified.
The generated Markdown profile and its AI-derived grading proposals are not a
reviewed contract.

NCERT Exemplar extraction currently emits native multi-response and matching
questions, which do not enforce all-or-nothing grading. The separately
installed `bsexactmulti` and `bsexactmatch` plugins implement only +4/-1
all-or-nothing; the Exemplar source does not establish that deduction. The
extractor does not automatically produce or convert to these types. Use them
only after independently reviewing the quiz policy and conversion; no
automatic exact-matching conversion is currently provided.

### `generate-questions`

Generate practice questions from chapter PDF, Markdown, or chapter-syllabus YAML.

```bash
python -m academic_content_pipeline.unified_pipeline agent generate-questions \
  --input-dir ../chapters/jee_main/mathematics \
  --source-root ../chapters/jee_main \
  --top-category "Chapterwise Question Bank" \
  --spec src/academic_content_pipeline/resources/spec_templates/jee_main/mathematics_chapter_bank.template.yaml \
  --output-dir output/jee_main/mathematics
```

Specify exactly one source: `--input-file` or `--input-dir`.

| Option | Purpose | Default |
|---|---|---|
| `--input-file PATH` | Generate from one PDF, Markdown or chapter-syllabus YAML source. | None |
| `--input-dir PATH` | Generate from PDF/Markdown/chapter-syllabus YAML sources below a directory. | None |
| `--spec PATH` | Optional YAML paper or chapter spec used for formal structure and question allocation. | None |
| `--page-range START END` | Limit chapter PDF processing to an inclusive 1-based page range. | All pages |
| `--num-questions COUNT` | Target number of questions synthesized per source. | `5` |
| `--num-papers COUNT` | Split generated XML questions across this many paper files. | `1` |
| `--separate-by-question-type` | Write exact or adaptively planned question types as separate Moodle XML files. Requires `--spec`, Moodle XML output, and `--num-papers 1`. | False |
| `--difficulty-mix MIX` | Override the difficulty ratios from the spec. | Spec value, or generic fallback `easy:0.2,medium:0.5,hard:0.3` |
| `--exam-duration-minutes MINUTES` | Exam duration for PDF output. | None |
| `--translate-to LANGUAGES` | After generation, create English-master bilingual artifacts for comma-separated non-English languages. | None |
| `--repair-invalid-xml` | Attempt AI syntax repair for malformed generation responses. | False |
| `--allow-prompt-changes` | Opt in to prompt-only master/chunk cache reuse when source, scoring, and plan identities still match. | False |

### `generate-paper` / `generate-papers`

Generate one paper blueprint repeatedly or generate complete test sets from a batch spec.

```bash
python -m academic_content_pipeline.unified_pipeline agent generate-paper \
  --source-root src/academic_content_pipeline/resources/spec_templates \
  --top-category "Practice Papers" \
  --spec src/academic_content_pipeline/resources/spec_templates/neet_ug/batch.template.yaml \
  --output-dir output/neet-ug
```

| Option | Purpose | Default |
|---|---|---|
| `--spec PATH` | YAML/JSON paper or batch spec. | None |
| `--category-year YYYY` | Use an exam/year/language Moodle category; requires XML output. | None |
| `--num-tests COUNT` | Desired total number of test sets. | Spec default or None |
| `--resume` | Resume a compatible batch checkpoint; creates a new run when no checkpoint exists. | False |
| `--allow-prompt-changes` | Opt in to prompt-only checkpoint/reference-profile reuse; records old/new prompt provenance. | False |
| `--max-paper-attempts COUNT` | Maximum new generation attempts for each unfinished paper per invocation. | `3` |
| `--repair-invalid-xml` | Attempt AI syntax repair for malformed paper responses. | False |
| `--difficulty-mix MIX` | Override the difficulty ratios from the spec. | Spec value, or generic fallback `easy:0.2,medium:0.5,hard:0.3` |
| `--exam-duration-minutes MINUTES` | Exam duration for PDF output. | None |
| `--reference-paper [PAPER_ID=]PATH` | Add a PDF or OCR Markdown reference; repeat for paper-specific batch references. Mutually exclusive with `--sample-pdf` and `--no-reference-paper`. | None |
| `--sample-pdf PATH` | Deprecated alias for `--reference-paper`. | None |
| `--no-reference-paper` | Ignore reference defaults declared in batch templates. Mutually exclusive with reference options. | False |
| `--reference-analysis-mode batched\|full` | Analyze references in fixed batches or as one full request. | `batched` |
| `--reference-analysis-model-name NAME` | Stateless Gemini model for reference analysis and chapter planning; defaults to `--model-name`. | `--model-name` |

`--reference-paper` may be unkeyed for every paper or keyed as `paper1=path/to/file.pdf`. Keyed references cannot be combined with unkeyed references. `--num-tests` is the desired total test-set count; increasing it while resuming appends test sets. `--force` cannot be combined with `--resume`.

For XML extraction, question generation and paper generation, `--repair-invalid-xml`
is opt-in. It sends the malformed response and parser error to the configured AI
backend for one syntax-only repair per invalid response before the existing retry
or failure path. Normal validation still applies; already parseable questions and
the number of question tags must be preserved. Original and repair responses are
retained in a `.failed` directory. Extraction repairs only the affected page
batch; paper batches repair only the affected generation group. The flag may be
enabled when resuming an existing checkpoint. It is not supported for PDF output.
AI repair adds calls and token costs and cannot guarantee content is unchanged;
review questions and answers before import. This is separate from offline
checkpoint maintenance.

Checkpointed batch-paper generation requires `--output-format xml`. Supported `uniqueness_scope` values are `all_papers`, `paper_type`, `test_set`, and `none`.
When using the path-mirrored paper-generation runner, template IDs such as `neet_ug`, `jee_main`, and `jee_advanced` are written under the canonical output folders `neet-ug`, `jee-main`, and `jee-advanced`. Nested spec folders remain unchanged.

### `generate-tutorial`

Generate or re-render an exam-oriented tutorial.

Tutorial generation uses a shared teaching contract plus a versioned profile for
WBJEE, JEE Main, JEE Advanced or NEET UG. Other standards use general guidance.
Profiles describe teaching depth and easy/medium/hard practice relative to each
exam, not an authoritative current-year exam
specification; verify the target year's official syllabus and bulletin. A
chapter YAML is an outline, not an independently verified factual reference;
`placeholder: true` sources are explicitly warned about and require review.
Title-only YAML sources cannot generate tutorials.

HTML tutorials keep format, originality, math and print rules in the system
prompt; the request supplies source content and runtime metadata. Shared teaching
requirements, exam-specific profiles and numbered YAML audit markers are appended
once. Translation-equivalence guidance is included only for multilingual requests.
Changes to these source templates apply to newly assembled requests, not existing
prompt snapshots or generated outputs.

The teaching contract requests more detailed concept explanations, coverage of
every syllabus item, at least six worked examples and fifteen practice questions
per language, scaling up for chapter breadth.
Longer outputs can increase model usage and may exceed a model's response limit;
review failures and truncated drafts rather than treating them as complete.
For YAML-based HTML tutorials, generation checks marked concept and question
coverage for each item, example/question counts, nonempty answers and solutions,
and matching block IDs and coverage across requested languages. Invalid output
fails before rendering; the prompt snapshot and rejected response are retained
under the chapter's `.tmp` directory for diagnosis.
Generated HTML from any source also rejects translated script inside MathJax
expressions; keep multilingual labels in HTML outside math delimiters. The error
lists the offending expressions and their approximate source lines; the saved
response can be inspected without repeating the generation request.
Before failing, the HTML generator makes one formatting-only repair request:
it preserves the document structure and scientific content while moving
translated labels outside MathJax. It retains the original draft and repaired
response for diagnosis.
To temporarily bypass only this translated-text MathJax check and its automatic
repair, use `--skip-html-mathjax-validation` with either the unified tutorial
command or the mirrored tutorial runner. Other existing HTML and syllabus checks
are unchanged.
The generation and review prompts still prohibit translated text in math, and
AI review or correction may still report it as a blocking finding. Output can
contain unrenderable translated math; inspect and correct it before publication.
The bypass is opt-in and does not affect already-running processes.
The checks map each YAML subtopic as written; separate compound concepts into
reviewed subtopics for more granular checks. Compound subtopics still require
manual concept-by-concept coverage review.
These structural checks do **not** establish factual correctness, meaningful
coverage, translation equivalence or print quality. Independently review the
syllabus and the tutorial's facts, calculations, answers, translations,
diagrams, and browser/PDF rendering before publication. TeX and PDF/Markdown
source tutorials receive the teaching guidance but not the YAML HTML coverage audit.

Use `--review-tutorial` for a separate AI review of the generated draft against
the source and exam profile, including correctness, level, meaningful coverage and translation. This
adds one model request per tutorial. The draft, review prompt, raw response and
JSON findings (including draft and source hashes) are retained under
`.tmp/.reviews`. Findings are reported as warnings and the draft is still
rendered; investigate and correct them before publication. A review failure or
invalid review response stops generation. An empty findings list is not proof
of correctness or human approval. The review does not modify the tutorial.
It uses the configured backend in a fresh request, not an independently
verified reference source.

For automated correction, use `--fix-tutorial` with `agent` mode and the HTML
engine. It requests code execution for applicable calculations, generates a
draft, reviews it in a new review-and-fix agent session, and, if `"blocking"`
findings are reported, keeps that same agent session and cached context across
up to three correction rounds—applying localized search/replace HTML edits and
running a targeted verification review after each round. `"advisory"` findings
are recorded in the JSON report without blocking completion once `"blocking"`
findings reach zero. Corrected HTML is validated before each review. Identical
blocking findings in consecutive reviews stop the process early; remaining
blocking findings after three corrections or invalid responses stop generation
before rendering. The original draft, review prompts, responses, reports, raw
edit payloads and corrected responses remain under `.tmp/.reviews`. This option
implies `--review-tutorial` and adds up to seven requests after generation.

The managed Antigravity agent already reasons and supports code execution; the
documented agent configuration does not expose a thinking-level switch. This
option explicitly supplies the code-execution tool, rather than enabling web
search tools. The log reports visible tool calls and results, and warns if a
call and result are not both visible. Tool availability does not guarantee that each
calculation was checked, and a clean AI review is not proof of factual accuracy,
source approval or correct code. Review and corrections can increase cost and
latency. These options affect new generations, not existing tutorials or
already-running processes.

Existing tutorials are skipped by the mirrored runner based on their filenames,
even when the syllabus or prompts have changed. Source sidecars and the offline
index track source hashes, not prompt/profile versions or expert approval. Review
existing artifacts and use `--force` only when intentionally replacing them.

To review and correct an existing HTML tutorial without regenerating it:

```bash
python -m academic_content_pipeline.unified_pipeline agent generate-tutorial \
  --input-file ../chapters/kinematics.yaml \
  --fix-existing-html output/tutorials/kinematics/kinematics_jee_advanced_english.html \
  --standards jee_advanced --languages english
```

The source must correspond to the tutorial and the languages and standard must
match it. The original HTML is saved under its `.tmp/.reviews` directory. Only a
corrected draft that passes structural checks and has zero remaining `"blocking"`
findings in its verification review replaces the HTML; an initial review with
zero `"blocking"` findings leaves it untouched. Unchanged blocking findings,
blocking findings remaining after three corrections, invalid output, or a
source/HTML change detected during review stops replacement. When a corrected
draft still has blocking findings, a `.resume.json` checkpoint is saved alongside
its review report and draft, and its path is logged. Resume it with the same
arguments plus `--resume-tutorial-review PATH`. Existing checkpoints in the
legacy `.tmp/reviews` directory can also be resumed using their saved paths.
The source file, original HTML,
review settings, source text, source images, report and draft must still match;
a resumed run starts a new three-correction budget. Checkpoints made before this
feature cannot be resumed because they lack the required original-file identity.
Local diagrams linked from the HTML are not checked for changes.
The source sidecar is not rewritten: a missing or mismatched
sidecar produces a warning. A PDF beside a corrected HTML becomes stale and
must be re-rendered separately. Do not review or generate the same output
concurrently. Existing diagrams linked to local files are not separately
attached to the review request.

```bash
python -m academic_content_pipeline.unified_pipeline agent generate-tutorial \
  --input-file ../chapters/kinematics.md \
  --output-dir output/tutorials \
  --generate-pdf --fix-tutorial \
  --pdf-engine html
```

| Option | Purpose | Default |
|---|---|---|
| `--input-file PATH` | Use one PDF, Markdown or chapter-syllabus YAML source. | None |
| `--input-dir PATH` | Process chapter PDF/Markdown/YAML, or HTML with `--render-pdf`. | None |
| `--page-range START END` | Limit chapter PDF processing to an inclusive 1-based page range. | All pages |
| `--title TEXT` | Set the tutorial title. | None |
| `--generate-pdf` | Render the generated tutorial to PDF. | False |
| `--review-tutorial` | Run an additional AI review of the generated draft. | False |
| `--fix-tutorial` | Agent HTML generation: review and correct up to three times; implies `--review-tutorial`. | False |
| `--skip-html-mathjax-validation` | Skip the translated-text MathJax check and automatic repair. | False |
| `--fix-existing-html PATH` | Review and correct existing HTML against the chapter `--input-file`, without regeneration. | None |
| `--resume-tutorial-review PATH` | Resume existing-HTML correction from a saved `.resume.json` checkpoint. | None |
| `--allow-prompt-changes` | Opt in to prompt-only saved-review reuse; original review findings retain their prompt fingerprint. | False |
| `--render-pdf` | Render existing HTML input to PDF beside the HTML; do not run AI generation. | False |

`--render-pdf` requires `--pdf-engine html`, exactly one HTML input source, and cannot be combined with `--generate-pdf`, `--review-tutorial`, `--fix-tutorial`, or `--fix-existing-html`. Existing-HTML correction requires `agent` mode and cannot be combined with `--generate-pdf`.

### `translate-artifacts`

Translate reviewed English Moodle XML, HTML, or TeX artifacts without regenerating source content.

```bash
python -m academic_content_pipeline.unified_pipeline agent translate-artifacts \
  --input-dir ./reviewed-english \
  --output-dir ./translated \
  --translate-to bengali,hindi
```

Specify exactly one input: `--input-file` or `--input-dir`. The output directory must not be the input directory or one of its descendants.

| Option | Purpose | Default |
|---|---|---|
| `--input-file PATH` | Translate one `.xml`, `.html`, or `.tex` artifact. | None |
| `--input-dir PATH` | Discover supported artifacts below a directory. | None |
| `--translate-to LANGUAGES` | Required comma-separated non-English target languages. | None |
| `--xml-chunk-size COUNT` | Questions sent to one AI request while translating Moodle XML. | `5` |
| `--allow-prompt-changes` | Opt in to prompt-only translation-chunk cache reuse when the source XML and target still match. | False |

### `generate-templates`

Generate managed paper, batch, and subject chapter-bank templates from the exam manifest.

```bash
python -m academic_content_pipeline.unified_pipeline generate-templates --force
```

| Option | Purpose | Default |
|---|---|---|
| `--manifest PATH` | Exam manifest that declares papers and instruction files. | Built-in exam manifest |
| `--output-dir PATH` | Directory receiving generated templates. | Built-in spec-template directory |
| `--force` | Replace existing generated files. | False |

Generation refuses to overwrite existing files without `--force`.

### `validate-templates`

Validate the manifest, paper structure, scoring, references, batch specs, and chapter-bank weights.

```bash
python -m academic_content_pipeline.unified_pipeline validate-templates
```

| Option | Purpose | Default |
|---|---|---|
| `--manifest PATH` | Exam manifest to validate. | Built-in exam manifest |
| `--template-dir PATH` | Directory containing paper, batch, and chapter-bank templates. | Built-in spec-template directory |

## Common unified CLI options

These options are available to task subcommands.

| Option | Purpose | Default |
|---|---|---|
| `--languages LANGUAGES` | Comma-separated target languages. | `english` |
| `--standards STANDARD` | Exam standard, for example `neet_ug` or `jee_main`. | `general` |
| `--tags TAGS` | Comma-separated global tags, for example `year:2026,source:allen`. | Empty |
| `--output-dir PATH` | Directory for generated outputs. | `./output` |
| `--output-format xml\|pdf` | Select Moodle XML or PDF output. | `xml` |
| `--pdf-engine html\|tex` | Select HTML/Chrome or XeLaTeX PDF rendering. | `html` |
| `--log-file PATH` | Write pipeline logs to this file. | None |
| `--verbose` | Enable verbose debug logging. | False |
| `--prompt PATH` | Override the main prompt or exam profile Markdown file. | Task-specific built-in prompt |
| `--instruction-file PATH` | Use an exam instruction Markdown file. | None |
| `--xml-rules PATH` | Moodle XML generation rules. | `prompts/shared/core/moodle_xml_rules.md` |
| `--xml-extraction-rules PATH` | Moodle XML extraction rules. | `prompts/shared/core/moodle_xml_extraction_rules.md` |
| `--tags-rules PATH` | Naming and tag rules. | `prompts/shared/core/naming_and_tags_rules.md` |
| `--templates PATH` | Moodle XML templates. | `prompts/shared/core/moodle_xml_templates.md` |
| `--pdf-rules PATH` | Explicit PDF rules override. | None |
| `--pdf-rules-html PATH` | HTML PDF rules. | `prompts/shared/core/pdf_html_rules.md` |
| `--pdf-rules-tex PATH` | TeX PDF rules. | `prompts/shared/core/pdf_tex_rules.md` |
| `--reasoning-rules PATH` | Step-by-step reasoning and solution rules. | `prompts/shared/core/reasoning_rules.md` |
| `--question-types PATH` | Question-type catalog YAML in `question-types` format. | Built-in catalog |
| `--model-name NAME` | Gemini model name. | `gemini-flash-latest` |
| `--ocr-model NAME`, `--model NAME` | Mistral OCR model name. | `MISTRAL_OCR_MODEL` or `mistral-ocr-latest` |
| `--agent-name NAME` | Managed agent identifier. | `antigravity-preview-09-2026` |
| `--memory-span COUNT` | Retained turns in `context` mode. | `3` |
| `--rate-limit-delay SECONDS` | Delay between page OCR requests. | `6.0` |
| `--retry-limit COUNT` | Maximum retry attempts per page/request after API or quota errors. | `5` |
| `--batch-size COUNT` | Maximum pages per extraction request; `0` submits the whole document in one batch. | `5` |
| `--force` | Force regeneration of existing or cached outputs. | False |
| `--disable-ocr-cache` | Disable local OCR caching and force a fresh OCR run. | False |
| `--bucket-name NAME` | GCS bucket for remote staging. | `GCS_BUCKET_NAME` or None |
| `--watermark-text TEXT` | Add text over generated PDF pages. | Empty |
| `--header-text TEXT` | Add repeating text to the header of HTML-rendered PDFs. | Empty |
| `--footer-text TEXT` | Add repeating text to the footer of HTML-rendered PDFs. | Empty |

Moodle XML tasks also use:

Final Moodle XML artifacts are locally formatted with two-space indentation after
post-processing and category insertion, before saving. Question boundaries and
grading settings appear on separate lines; text/HTML, CDATA, embedded file payloads,
mixed content, and `xml:space="preserve"` subtrees retain their contents.
Existing saved artifacts are not automatically reformatted.

| Option | Purpose | Default |
|---|---|---|
| `--top-category TEXT` | Optional additional top-level Moodle question-bank category. | None |
| `--source-root PATH` | Source root used to derive source-relative Moodle category paths. Required for Moodle XML extraction/generation/paper tasks. | None |

For Moodle XML, categories follow:
`$module$/top/[<top-category>/]<source-relative-path-without-extension>/<lowercase-language-combination>`.
Keep `--source-root` fixed at the vault root when selecting a nested input or `--subtree`; otherwise the relative category path changes. Omitting `--top-category` does not remove existing XML categories or migrate checkpoints. Resume requires the saved category to match: use the original option for an unmigrated checkpoint or migrate it first.

## Path-mirrored scripts

Mirrored scripts preserve source paths below `--source-root` or `--spec-root` and apply inferred metadata.

### Extraction

```bash
python scripts/run_path_mirrored_extraction.py \
  --source-root ../question-papers-vault \
  --subtree ncert-exemplar-question-bank \
  --output-root ../question-papers-vault-moodle \
  --languages english,bengali,hindi \
  --resume
```

This uses the reorganized vault path as the output layout. Existing XMLs without
checkpoints cannot be resumed; checkpoints must match the requested category and
other resume settings.

#### Select specific PDFs

Pass `--selection-manifest PATH` to process only the PDFs listed in a reviewed
YAML manifest. Paths are relative to the manifest's directory; each entry must
include its PDF's SHA-256. All files must also be inside `--source-root` and
the selected `--subtree`. The full manifest is checked before extraction starts.
Without this option, discovery is unchanged.

```yaml
schema-version: 1
exam: jee-main
reviewed: true
papers:
  - path: 2026/example.pdf
    sha256: "<64-character lowercase SHA-256>"
```

For example, after reviewing the JEE Main selection and setting `reviewed: true`:

```bash
python scripts/run_path_mirrored_extraction.py \
  --source-root ../question-papers-vault \
  --subtree previous-year-question-bank/jee-main \
  --selection-manifest ../question-papers-vault/previous-year-question-bank/jee-main/moodle-selection-2028.yaml \
  --output-root ../question-papers-vault-moodle \
  --languages english --resume
```

Run separately with the desired language combinations. Adding a PDF does not
change the selection; review and update the manifest and hashes explicitly.
With `--rebuild-combined-xml`, the combined files along selected output paths
contain only the selected PDFs for the requested language combination, and all
selected outputs must exist. Unselected branch combined files are left untouched;
rebuild them separately if needed. Other previously generated XMLs are not removed.

#### Optional marking-scheme prompt context

```bash
python scripts/run_path_mirrored_extraction.py \
  --source-root ../question-papers-vault \
  --subtree previous-year-question-bank/wbjee/2014 \
  --output-root ../question-papers-vault-moodle \
  --mode context \
  --use-grading-profile \
  --grading-profile-model gemini-3.5-flash-lite \
  --default-scheme "correct +1, incorrect -1/3, unanswered 0"
```

The fallback above is illustrative; choose it explicitly for your papers.
These four grading options are also accepted by the unified `extract` CLI.
With the feature disabled, existing extraction behavior is unchanged and no
grading-profile analysis is requested. When enabled:

1. Look for `<paper>/grading-profile.md` and its `grading-profile.meta.json`
   sidecar alongside its OCR folders.
2. Reuse it if the sidecar's PDF and OCR hashes match, without calling the
   analysis model. Legacy profiles with hashes in Markdown are migrated on reuse.
3. If missing, use the existing full-paper OCR Markdown, or run full-paper OCR
   first when that Markdown is absent. Generate one profile before extracting
   questions, even if extraction is restricted to a page range.
4. Include only scoped marking rules in each question-extraction prompt, in
   context, agent, remote, or batch mode. Hashes, review state, and other audit
   metadata are not sent to the model. For XML without a structured profile,
   ask the model for policy and scoring tags and apply supported proposals.

The analysis model is independent of `--model-name`; there is no separate
post-extraction answer-grading AI call. Invalid generation stops the paper;
raw responses are retained. If the paper has no scheme, the generic fallback
is `correct +1, incorrect 0, unanswered 0`; override it with `--default-scheme`.
This is a configurable fallback, not an official exam rule.
Unknown scopes remain flagged for review, not silently defaulted.
The analysis treats an unsigned `Wrong Marks : 1` as a one-mark deduction
(`incorrect -1`) and preserves the original wording as evidence. It does not
infer the response format or unanswered score from that field. Those still need
paper evidence or a matching reviewed policy; otherwise grading remains
unsupported.

`--force` reruns extraction but reuses a matching profile.
`--force-grading-profile` regenerates only the profile; if extracted output
already exists, also supply `--force` to rerun extraction with the new profile.
It cannot be combined with `--resume` or `--replace-pages`.
Stale profiles require explicit regeneration. Profile content is fingerprinted
in extraction checkpoints; adding, removing, or editing the profile prevents
resuming incompatible batches. The Markdown-routing contract is also versioned,
so older checkpoints cannot silently resume under the new routing. Previously extracted XML without this feature
requires `--force` (or a new output directory), not automatic reuse.

This Markdown contains marking schemes, **not an answer key**. For XML extraction
without `--grading-profile`, AI proposes `grading-policy:policy-N`, where N is
the numbered Markdown scheme, plus `grading-mode:MODE`, `grading-correct:NUMBER`,
`grading-incorrect:NUMBER`, and `grading-unanswered:NUMBER`. Conditional
multiple-choice also requires `grading-partial-per-correct:NUMBER`. The pipeline
checks the proposals and answer format and sets the Moodle type and grading;
no `idnumber` or YAML is required. All results remain `review:required`.
Missing, conflicting, unsourced, invalid, and unsupported proposals retain the
original question and get `grading:unsupported` and a warning. The temporary
`grading-mode` and scoring tags are removed from final XML even when routing is
unsupported; policy, review, and other tags remain. Existing XML is not changed
automatically; use `--force` to re-extract it with this behavior.

Markdown routing is deliberately limited: conditional partial credit currently
recognizes the stated four-option JEE rule only, and proportional partial
credit, alternative keys and matrix rules are flagged for separate review.
Bonus proposals must explicitly include blank responses and provide valid
nominal answer metadata. Other wordings may also be flagged even if Moodle can
represent them. These checks do **not** prove that AI selected the correct
scope, interpreted the rule correctly, captured every exception, or supplied
the correct answer. Review all of these against the official paper and key
before graded use. A supplied structured `--grading-profile` takes precedence;
use its reviewed-key form when verified routing is needed.

The profile-analysis prompt asks for explicitly sourced question-specific
exceptions, including marks-to-all and alternative answers, separately from
section rules. The extraction prompt requires uncertain and unsupported rules
to be flagged. These instructions do not guarantee
that OCR, AI, or a provided key is correct; verify the final official key and
actual Moodle grading. Existing cached Markdown profiles are reused when their
source hashes match, so prompt changes alone do not regenerate them. Use
`--force-grading-profile` and, when output already exists, `--force` to
regenerate and re-extract after reviewing the source.

Previously offline-regraded checkpoints cannot be resumed or used for page
replacement under their original grading configuration. Use a new output
directory, or back up and force a fresh extraction instead. If an offline
repair was interrupted, restore the affected files from its backup before
continuing.

| Option | Purpose | Default |
|---|---|---|
| `--source-root PATH` | Required root containing source PDFs. | None |
| `--subtree PATH` | Existing directory inside `--source-root`; limits discovery and repair, and scopes combined rebuilding when requested. | Whole source root |
| `--top-category TEXT` | Top-level Moodle category. | None |
| `--output-root PATH` | Required output root. | None |
| `--mode context\|agent\|remote\|batch\|sequential` | AI or OCR communication mode. | `context` |
| `--languages LANGUAGES` | Comma-separated target languages. | `english` |
| `--model-name NAME` | Gemini model override. | Unified pipeline default |
| `--instruction-page-model-name NAME` | Gemini model for instruction-page classification. | `--model-name` |
| `--model NAME`, `--ocr-model NAME` | Mistral OCR model. | `MISTRAL_OCR_MODEL` or `mistral-ocr-latest` |
| `--batch-size COUNT` | Maximum OCR pages per extraction request; `0` uses one batch. | `5` |
| `--parallel-workers COUNT` | Maximum PDFs processed concurrently. | `1` |
| `--bucket-name NAME` | GCS bucket for remote mode. | `GCS_BUCKET_NAME` |
| `--instruction-file PATH` | Optional extraction instruction file. | None |
| `--use-grading-profile` | Enable marking-profile generation/reuse and unreviewed Markdown-driven XML routing. | False |
| `--grading-profile-model NAME` | Independent grading-profile analysis model. | `gemini-3.5-flash-lite` |
| `--force-grading-profile` | Force profile regeneration, independently of extraction's `--force`. | False |
| `--default-scheme TEXT` | Fallback only when the entire paper has no scheme. | `correct +1, incorrect 0, unanswered 0` |
| `--grading-policy PATH` | Apply one reviewed YAML policy to every PDF in the run. | None |
| `--discover-grading-policy` | Discover each PDF's year-directory policy; requires `--use-grading-profile`. | False |
| `--dry-run` | Print commands without executing extraction. | False |
| `--force` | Re-run extraction when target XML exists. | False |
| `--repair-invalid-xml` | Attempt AI syntax repair of malformed responses. | False |
| `--resume` | Resume per-PDF batch checkpoints. | False |
| `--replace-pages START END` | Re-extract and replace saved batches for an inclusive page range. | None |
| `--disable-ocr-cache` | Disable local OCR cache. | False |
| `--rebuild-combined-xml` | Rebuild hierarchical combined Moodle XML after successful extraction. | False |
| `--verbose` | Print per-file metadata. | False |

Combined Moodle XML is not rebuilt unless `--rebuild-combined-xml` is supplied. To rebuild later, run:

Combined XML is also locally formatted before saving, without rewriting its source XML files.

```bash
python scripts/rebuild_combined_moodle_xml.py \
  --output-root ../question-papers-vault-moodle \
  --subtree ncert-exemplar-question-bank
```

#### Reviewed shared marking policy

`--grading-policy PATH` optionally combines a reviewed YAML policy with paper
OCR analysis. It requires `--use-grading-profile` in extraction. The policy
must identify the paper in the OCR, match its creation year, headings and
question numbers, and have `reviewed: true` and a source URL. Scope mismatches
stop processing. AI-proposed paper rules are compared per question. Matching
complete paper rules retain paper provenance; otherwise the policy supplies
missing marks or overrides a clearly conflicting simple rule, with an explicit
warning and review note. If simple marks cannot be verified against the
evidence, the policy is used with a warning. Unsupported or special rules remain
unsupported for review instead of being overwritten. Paper proposals
must use simple `correct N, incorrect N, unanswered N` fields supported by
verbatim evidence; other wording is conservatively flagged. Only simple
single-choice and numerical scoring is supported. Partial-credit rules and
repeated question numbers within one subject require separate review. OCR and
AI may omit rules, so all results and answers still require human review. The
policy is not an answer key; negative numerical scoring requires the Moodle
plugin described above.

The JEE Main draft at
`../question-papers-vault/previous-year-question-bank/jee-main/2026/grading-policy.yaml`
is unreviewed and cannot be used until its exact official source and all rules
are verified. To process multiple years, opt into year-directory discovery:

```bash
python scripts/run_path_mirrored_extraction.py \
  --source-root ../question-papers-vault \
  --subtree previous-year-question-bank/jee-main \
  --output-root ../jee-main-question-papers-moodle \
  --use-grading-profile \
  --discover-grading-policy \
  --dry-run
```

Remove `--dry-run` to run. The standalone
`scripts/run_path_mirrored_grading_profiles.py` also accepts
`--discover-grading-policy`; select matching source and OCR roots. Discovery
looks for `grading-policy.yaml` in the paper's four-digit year directory within
the source root. If no file exists, that paper uses the existing AI/default
workflow; an unreviewed, invalid, or nonmatching policy is an error. For a
single explicit policy, use `--grading-policy PATH` instead of discovery.
Metadata records the policy hash, source and field
provenance. Adding, removing or changing the policy requires profile
regeneration (`--force-grading-profile`, or standalone `--force`); existing
XML also requires extraction `--force`. Policy hashes participate in checkpoint
validation. The `--default-scheme` remains unchanged when no policy is supplied.

Identical resolved rules are grouped into contiguous question ranges within
each subject and section. Exceptions, conflicts and different provenance remain
separate. XML routing validates source question numbers against these ranges.
Resolved policy schemes include a Moodle defaultgrade derived from their correct
marks, explicitly overriding generic XML template grades in extraction prompts.
Previously generated profiles are not automatically regrouped; regenerate the
profile and re-extract existing XML to use the shorter prompt.

### OCR-only extraction

```bash
python scripts/run_ocr_only_path_mirrored_extraction.py \
  --source-root ../question-papers-vault \
  --output-root ../ocr-output
```

The runner prints and flushes progress by default, including skipped PDFs and saved results.
Sequential mode identifies the PDF being processed. Batch mode reports uploads and aggregate
remote request counts; the batch API does not identify which PDF is currently running.
Redirect stdout and stderr to a file if a persistent log is needed.

| Option | Purpose | Default |
|---|---|---|
| `--source-root PATH` | Required root containing source PDFs. | None |
| `--output-root PATH` | Required directory for mirrored OCR output. | None |
| `--mode sequential\|batch` | Use direct sequential OCR or Mistral OCR batch jobs. | `sequential` |
| `--ocr-model NAME`, `--model NAME` | Mistral OCR model. | `MISTRAL_OCR_MODEL` or `mistral-ocr-latest` |
| `--force` | Overwrite an existing OCR XML output. | False |
| `--disable-ocr-cache` | Disable the OCR cache. | False |
| `--dry-run` | Print planned OCR work. | False |
| `--verbose` | Print additional output details. | False |

### Standalone OCR grading proposals

After OCR-only extraction, generate a marking-only proposal for each PDF:

```bash
python scripts/run_path_mirrored_grading_profiles.py \
  --source-root ../question-papers-vault \
  --ocr-root ../ocr-output \
  --default-scheme "correct +4, incorrect -1, unanswered 0"
```

Set `GEMINI_API_KEY` for generation and override the default scheme if needed; the example marks are
illustrative, not a universal or official rule. The script reads each mirrored
`<paper>/markdown/<paper>.md` and saves `grading-response.txt`,
`grading-profile.md`, and `grading-profile.meta.json` alongside `markdown/`
and `ocr/`. The Markdown contains scoped rules and evidence; the JSON sidecar
contains source hashes and generation/review metadata. `--model-name` selects
the Gemini model (default `gemini-3.5-flash-lite`); `--force` regenerates existing
grading outputs. `--dry-run` lists the planned profile outputs without generating
them. Matching profiles are reused without an AI call. Processing
reports per-paper failures (including missing OCR, stale profiles without
`--force`, or exhausted invalid-response retries) and continues with the remaining
PDFs. It returns a nonzero exit status if any paper failed.
This runner prepares all profiles before extraction using the same shared
generation/reuse implementation as the extraction pipeline.
Without `--default-scheme`, the fallback is `correct +1, incorrect 0, unanswered 0`.
An invalid response is retried up to three times with the validation error and
OCR text (four total attempts), adding AI requests. If all attempts are invalid,
the final response is saved for inspection and any previous profile remains
unchanged. Extraction also uses these retries, but will not extract questions
from a paper whose profile generation failed. Literal backslashes in
JSON strings (for example, LaTeX in OCR evidence) are escaped before parsing;
the metadata sidecar records whether this repair was needed.
Set `--ocr-root` to the mirrored root corresponding to `--source-root`, not to
an individual paper's output folder.

The AI proposes one rule per distinct subject/section/question-range scope,
with up to five short, source-verified evidence excerpts per rule. It must not
copy whole instruction blocks or neighboring categories; oversized citations
are rejected and retried. It does not produce one entry per question or any
answer key.
If it reports that the paper has no marking scheme, the specified default is
applied once to the whole paper. Ambiguous scopes remain `unknown` and are
reported as a warning. Profiles are marked **unreviewed** in their metadata
sidecar: verify the identified subjects, ranges, sections, OCR, rules and
assumptions. This script uses OCR text only and does not verify whether
the OCR omitted instructions. Enable `--use-grading-profile` during extraction
to include its scoped marking rules in each question-extraction prompt (adding
input tokens per request). It is not accepted by the separate reviewed answer-key
`--grading-profile` option and is not integrated into generation.

### Chapter question generation

Chapter questions use the same exam-level profiles as tutorials, with difficulty
relative to the selected exam; the chapter syllabus and the structured spec's
question formats, counts and grading remain authoritative. The `--standards`
value selects the profile, or the spec's exam name is used when the standard is
general. Conflicting recognized standards and spec exam names are rejected.
These are prompt guidelines, not validated difficulty measurements. Pilot and
review the generated questions and solutions against the target year's syllabus.
Existing output and completed checkpoints are not automatically regenerated
when profiles change.

```bash
python scripts/run_path_mirrored_question_generation.py \
  --source-root ../chapters \
  --top-category "Chapterwise Question Bank" \
  --output-root ../chapter-moodle \
  --mode agent \
  --num-questions 20
```

For the competitive-exam chapter bank, keep `--source-root ../competitive-exams-chapters`
fixed, even with `--subtree`, and use `--top-category chapterwise-question-bank`.
For every chapter input, including syllabus YAML and chapter-code PDFs, the
wrapper writes question files and checkpoints in the same dedicated chapter
directory as tutorials. For example, `wbjee/class11/chemistry/bonding.yaml`
uses `wbjee/class11/chemistry/bonding/` under the output root. A matching OCR
cache is reused from that directory's `ocr/cache/`.

Older question files and checkpoints in the subject directory are not moved:
matching outputs are reused there, and incomplete checkpoints resume there.
If matching outputs exist in both locations, generation stops for review.
`--force` refuses the older layout; first review and migrate its files or use
a separate output root. The chapter index still reads either layout and flags
duplicate artifacts as ambiguous. If migrating manually, preserve the
checkpoint, its XML files and source sidecars together, including any pending
question-type chunks; validate their hashes and categories. Rebuild indexes and
review proposals after moving artifacts, since recorded paths and hashes are bound.

Question PDFs use a `_questions.pdf` suffix to avoid overwriting tutorial PDFs.
An older PDF in a chapter directory whose identity cannot be distinguished
from a question PDF requires review before PDF question generation.
There is no `--resume` flag: matching outputs are reused by default. Adaptive
checkpoints embed the spec used to create them and record each completed XML's
category and SHA-256. On reuse, the embedded spec takes precedence over a
changed or explicitly supplied spec, so an interrupted run continues with its
original allocation rules. `--force` regenerates using the currently selected
spec when one is available; if not, it falls back to the embedded spec (subject
to the older-layout restriction above).
Language settings and saved output integrity must still match for reuse.
Checkpoint mismatch errors identify the differing settings and relevant hashes.
The checkpoint's chapter-content SHA-256 is calculated from UTF-8 text used for
generation: converted Markdown for YAML sources, OCR text for PDFs, or the
Markdown text itself. It is not necessarily the hash of the source file bytes.
Completed legacy checkpoints without an embedded spec can still be skipped
when their saved files, categories, checksums and question counts validate;
an incomplete legacy checkpoint still needs its original spec to resume.
Grading-contract version enforcement and custom grading migration are deferred.
Resume checks preserve existing XML grading; they do not certify exam scoring.
`--verbose` prints the per-source effective spec and checkpoint path, while all
parsed command-line arguments are printed at startup.
Combined Moodle XML is not rebuilt unless `--rebuild-combined-xml` is supplied;
this lets generation finish or resume without failing on unrelated or incomplete
checkpoints elsewhere in the output tree. The standalone
`scripts/rebuild_combined_moodle_xml.py` command can rebuild it later, optionally
limited to an output subtree.
When separate question-type generation is enabled, `--split-large-question-types`
limits each generation request to `--question-type-chunk-size` questions
(default `40`). Valid chunk results are merged into one XML per type and their
temporary XML/cache files are removed after the type succeeds. If a chunk fails,
validated chunks are retained for resume and the failed XML is saved under the
chapter's hidden `.failed/` directory. Failed artifacts are diagnostic only
and are not included in combined Moodle XML.
For generated Moodle XML, malformed XML, invalid question structure or counts,
and applicable grading validation failures trigger up to three generation
attempts per request. Failed responses are saved in `.failed/`; only validated
responses are cached or published. Translation chunks also retry validation up
to three times. These attempts are separate from API-error `--retry-limit`.
Agent environments are deleted on normal completion and handled failures;
cleanup errors are reported. Abrupt process termination or an API failure
before an environment ID is returned can still require manual cleanup.

To migrate legacy adaptive outputs without generating questions, stop all
writers and first run a read-only check:

```bash
python scripts/migrate_chapter_question_categories.py \
  --source-root ../competitive-exams-chapters \
  --output-root ../competitive-exams-chapters-moodle
```

Add `--backup-root ../chapterwise-category-migration-backup` to apply. Use a
new directory outside both repositories. The migrator stages individual and
combined XMLs, backs up originals, and journals the changes before publishing.
If publishing is interrupted, rerun with the same backup directory. OCR XML
and other non-Moodle assets are not changed.

| Option | Purpose | Default |
|---|---|---|
| `--source-root PATH` | Required root containing PDF/Markdown sources. | None |
| `--subtree PATH` | Existing directory inside `--source-root`; limits discovery and, with `--rebuild-combined-xml`, rebuilding. | Whole source root |
| `--source-file PATH` | Process one source file relative to `--source-root`; mutually exclusive with `--subtree`. | All sources |
| `--top-category TEXT` | Top-level Moodle category. | None |
| `--output-root PATH` | Required root for mirrored question outputs. | None |
| `--mode context\|agent\|remote\|batch\|sequential` | AI communication mode. | `context` |
| `--languages LANGUAGES` | Comma-separated target languages. | `english` |
| `--standards STANDARD` | Override the exam standard inferred from the source path. | Inferred |
| `--model-name NAME` | Gemini model override. | Unified pipeline default |
| `--ocr-model NAME` | Mistral OCR model for PDF inputs. | `MISTRAL_OCR_MODEL` or `mistral-ocr-latest` |
| `--output-format xml\|pdf` | Select Moodle XML or PDF output. | `xml` |
| `--pdf-engine html\|tex` | Select PDF rendering engine. | `html` |
| `--num-questions COUNT` | Questions generated per source file. | `5` |
| `--num-papers COUNT` | Split XML across this many paper files. | `1` |
| `--difficulty-mix MIX` | Override spec difficulty ratios. | Spec value, or generic fallback `easy:0.2,medium:0.5,hard:0.3` |
| `--page-range START END` | Optional 1-based PDF page range. | All pages |
| `--exam-duration-minutes MINUTES` | Exam duration for PDF output. | None |
| `--spec PATH` | Explicit YAML/JSON spec; otherwise select a matching subject template. | Inferred |
| `--instruction-file PATH` | Optional instruction profile. | None |
| `--separate-by-question-type` | Write each exact/adaptive question type to separate XML. | False |
| `--split-large-question-types` | Generate large question types in chunks; requires `--separate-by-question-type`. | False |
| `--question-type-chunk-size COUNT` | Maximum questions per generation request when splitting is enabled. | `40` |
| `--translate-to LANGUAGES` | Create non-English English-master bilingual outputs. | None |
| `--parallel-workers COUNT` | Maximum concurrent source files. | `1` |
| `--bucket-name NAME` | GCS bucket for remote mode. | `GCS_BUCKET_NAME` |
| `--watermark-text TEXT` | PDF watermark. | Empty |
| `--header-text TEXT` | Repeating HTML PDF header. | Empty |
| `--footer-text TEXT` | Repeating HTML PDF footer. | Empty |
| `--dry-run` | Print commands without executing. | False |
| `--force` | Generate even when matching output exists. | False |
| `--repair-invalid-xml` | Attempt AI syntax repair of malformed responses; XML output only. | False |
| `--rebuild-combined-xml` | Rebuild hierarchical combined Moodle XML after successful generation. | False |
| `--disable-ocr-cache` | Force fresh Mistral OCR. | False |
| `--verbose` | Print per-file metadata and effective spec/checkpoint path. | False |

### Paper generation

Run these commands from the `academic-content-pipeline` repository. The runner
discovers batch specs recursively under `--spec-root`, starts one Moodle XML
generation job per spec, and mirrors each spec's parent folder below
`--output-root`. Without `--spec` or `--subtree`, the bundled templates select
NEET UG, JEE Main, JEE Advanced, and WBJEE.

Preview all discovered jobs without generating papers:

```bash
python scripts/run_path_mirrored_paper_generation.py \
  --spec-root src/academic_content_pipeline/resources/spec_templates \
  --output-root ../exam-practice-papers \
  --mode agent \
  --num-tests 1 \
  --dry-run
```

Remove `--dry-run` to run the jobs. To select one exam's batch spec, keep the
same spec root and use `--subtree`:

```bash
python scripts/run_path_mirrored_paper_generation.py \
  --spec-root src/academic_content_pipeline/resources/spec_templates \
  --subtree neet_ug \
  --output-root ../exam-practice-papers \
  --mode agent \
  --languages english \
  --year 2027 \
  --num-tests 4 \
  --resume
```

Alternatively, use `--spec neet_ug/batch.template.yaml` instead of `--subtree`
to select a single spec. The two options cannot be combined. If `--spec-root`
is omitted with `--spec`, the spec's parent becomes the root, so its output is
written directly under `--output-root` rather than an exam subfolder.

To keep generated outputs in an exam-specific repository, select only that exam
and change the output root. For assessment-course imports also set the required
top category:

```bash
python scripts/run_path_mirrored_paper_generation.py \
  --spec-root src/academic_content_pipeline/resources/spec_templates \
  --subtree jee_advanced \
  --output-root ../jee-advanced-practice-papers-moodle \
  --top-category full-length-mock-papers \
  --mode agent --languages english --year 2027 --num-tests 4 --dry-run
```

JEE Advanced outputs `paper1` and `paper2`; JEE Main outputs `paper1`; WBJEE
outputs `mathematics` and `physics_chemistry`. Each is a separate paper when
limiting an assessment inventory. NEET uses `full_paper`. Keep reviewed,
hash-bound generation timestamps separately for recent-mock selection: neither
the target year, test number nor file modification time proves generation time.

With the bundled spec root, output directories use canonical exam names and a
language subfolder, for example:

```text
exam-practice-papers/
  neet-ug/2027/english/neet_ug_english_test_001_full_paper.xml
  jee-main/2027/english/
  jee-advanced/2027/english/
  wbjee/2027/english/
```

Language combinations such as `english,bengali` use their own
`english_bengali` folder and checkpoint. With `--year 2027`, the year is
inserted after the exam folder and the category is
`$module$/top/neet-ug/2027/english/test_001/full_paper` for the first NEET
paper (or includes `--top-category` if supplied). Each batch output has its own
`test_NNN/<paper_id>` category; for example, JEE Advanced uses separate
`test_001/paper1` and `test_001/paper2` categories.
The runner preserves nested spec folders and does not add a year automatically
when `--year` is omitted. Multiple discovered
specs cannot target the same output directory. Combined Moodle XML is not
rebuilt by default. Add `--rebuild-combined-xml` to rebuild it across the output
root after all jobs succeed. `--defer-combined-xml` explicitly selects the
default of not rebuilding; the two flags cannot be combined.

To rebuild existing outputs later at every folder level, use the existing
standalone combiner:

```bash
python scripts/rebuild_combined_moodle_xml.py \
  --output-root ../exam-practice-papers \
  --subtree neet-ug/2028
```

Omit `--subtree` to rebuild the whole output root. A subtree rebuild updates
that folder and its descendants, not its ancestors.

`--resume` checks the saved configuration and output hashes and resumes a
compatible checkpoint; without a checkpoint it starts a new run if the
corresponding output files do not already exist. Keep the
spec root, output root, language, category and other checkpoint settings
consistent with the existing run. `--num-tests` is the desired total: increase
it to append test sets, not to repeat the existing count. `--force` starts a
fresh run and cannot be combined with `--resume`. Changing or omitting a
previously used `--top-category` does not migrate an existing checkpoint.
If a generated group contains malformed XML, the batch retains that response
for diagnosis and automatically retries the group within the
`--max-paper-attempts` limit. Other saved groups are reused; if the limit is
reached, resume the checkpoint to retry without starting over.
Without `--year`, Moodle categories follow the spec-relative path, not the
output folder slug: the NEET batch example uses
`$module$/top/neet_ug/batch.template/english/test_001/full_paper` when
`--top-category` is omitted.
Checkpoints created or migrated without a year category will not resume with
`--year` unless their categories and hashes are migrated; use a separate output
directory or migrate them safely before resuming. `scripts/migrate_exam_practice_outputs.py`
preserves per-test and per-paper category suffixes when migrating or
recategorizing checkpoints using the current scheme.
Checkpoints using the older shared category scheme cannot resume with the new
per-paper scheme; use a new output directory or `--force` for a fresh run.

| Option | Purpose | Default |
|---|---|---|
| `--spec-root PATH`, `--source-root PATH` | Root containing paper/batch specs. Required for discovery. | None |
| `--spec PATH` | Generate one spec instead of discovering batch specs. Mutually exclusive with `--subtree`. | None |
| `--subtree PATH` | Discover batch specs only below this directory. Mutually exclusive with `--spec`. | Whole spec root |
| `--output-root PATH` | Required output root; spec folders are mirrored below it. | None |
| `--mode context\|agent\|remote\|batch` | AI communication mode. | `context` |
| `--model-name NAME` | Gemini model override. | Unified pipeline default |
| `--languages LANGUAGES` | Comma-separated target languages. | `english` |
| `--top-category TEXT` | Optional additional top-level Moodle category. | None |
| `--year YYYY` | Add a four-digit year to output paths and Moodle categories. | None |
| `--standards STANDARD` | Override the standard inferred from the spec path. | Inferred |
| `--tags TAGS` | Comma-separated global tags. | Empty |
| `--difficulty-mix MIX` | Override spec difficulty ratios. | Spec value, or generic fallback `easy:0.2,medium:0.5,hard:0.3` |
| `--num-tests COUNT` | Override the test-set count from the batch spec. | Batch spec value (for example, `50`) |
| `--max-paper-attempts COUNT` | Maximum generation attempts per unfinished paper. | `3` |
| `--reference-paper [PAPER_ID=]PATH` | PDF/OCR Markdown reference; repeat for paper-specific mappings. | None |
| `--sample-pdf PATH` | Deprecated reference alias. Mutually exclusive with other reference options. | None |
| `--no-reference-paper` | Ignore template reference defaults. Mutually exclusive with reference options. | False |
| `--reference-analysis-mode batched\|full` | Reference analysis mode. | `batched` |
| `--reference-analysis-model-name NAME` | Model for reference analysis and chapter planning. | `--model-name` |
| `--exam-duration-minutes MINUTES` | PDF exam duration (CLI compatibility). | None |
| `--parallel-workers COUNT` | Maximum concurrent spec runs. | `1` |
| `--resume` | Resume existing checkpoints or start a new run. | False |
| `--force` | Start fresh in an existing output directory. Cannot be combined with `--resume`. | False |
| `--repair-invalid-xml` | Attempt AI syntax repair of malformed responses. | False |
| `--dry-run` | Print commands without running them. | False |

### Artifact translation

```bash
python scripts/run_path_mirrored_artifact_translation.py \
  --source-root ./reviewed-english \
  --output-root ./translated \
  --translate-to bengali,hindi
```

| Option | Purpose | Default |
|---|---|---|
| `--source-root PATH` | Required root containing reviewed `.xml`, `.html`, or `.tex` artifacts. | None |
| `--output-root PATH` | Mirrored translation root; required unless `--in-place` is used. | None |
| `--in-place` | Write translations beside English source files. | False |
| `--mode context\|agent\|remote\|batch\|sequential` | AI communication mode. | `context` |
| `--translate-to LANGUAGES` | Required comma-separated target languages. | None |
| `--model-name NAME` | Gemini model override. | Unified pipeline default |
| `--bucket-name NAME` | GCS bucket for remote mode. | `GCS_BUCKET_NAME` |
| `--xml-chunk-size COUNT` | Moodle XML questions sent per AI request. | `5` |
| `--parallel-workers COUNT` | Maximum concurrent source artifacts. | `1` |
| `--dry-run` | Print commands without executing. | False |
| `--force` | Regenerate existing translations. | False |

### Tutorial generation

```bash
python scripts/run_path_mirrored_tutorial.py \
  --source-root ../chapters \
  --output-root output/tutorials \
  --mode agent --fix-tutorial
```

For already-generated HTML, use the same source and output roots and language
selection with `--mode agent --fix-existing-tutorial` instead. It matches each
source to its exact mirrored HTML filename, skips missing matches without
generating them, and fails if multiple sources map to one HTML. Use `--dry-run`
to inspect the selected files. Do not run it on outputs being generated or
edited concurrently; `--force` and `--generate-pdf` are not supported in this
mode. Re-render any stale PDFs separately.

| Option | Purpose | Default |
|---|---|---|
| `--source-root PATH` | Required root containing PDF/Markdown/YAML sources, or HTML files for `--render-pdf`. | None |
| `--output-root PATH` | Mirrored tutorial output root. | None |
| `--mode context\|agent\|remote\|batch\|sequential` | AI communication mode. | `context` |
| `--languages LANGUAGES` | Comma-separated target languages. | `english` |
| `--model-name NAME` | Gemini model override. | Unified pipeline default |
| `--ocr-model NAME` | Mistral OCR model for PDF inputs. | `MISTRAL_OCR_MODEL` or `mistral-ocr-latest` |
| `--pdf-engine html\|tex` | PDF rendering engine. | `html` |
| `--page-range START END` | Optional 1-based PDF page range. | All pages |
| `--parallel-workers COUNT` | Maximum concurrent source files. | `1` |
| `--bucket-name NAME` | GCS bucket for remote mode. | `GCS_BUCKET_NAME` |
| `--watermark-text TEXT` | PDF watermark. | Empty |
| `--header-text TEXT` | Repeating HTML PDF header. | Empty |
| `--footer-text TEXT` | Repeating HTML PDF footer. | Empty |
| `--dry-run` | Print commands without running. | False |
| `--force` | Regenerate matching tutorial output. | False |
| `--generate-pdf` | Render generated tutorials to PDF. | False |
| `--review-tutorial` | Run an additional AI review for each newly generated draft. | False |
| `--fix-tutorial` | Review, correct and re-review newly generated agent HTML tutorials. | False |
| `--skip-html-mathjax-validation` | Skip the translated-text MathJax check and automatic repair. | False |
| `--fix-existing-tutorial` | Review and correct matching existing agent HTML tutorials without regeneration. | False |
| `--render-pdf` | Re-render existing HTML to PDFs beside it without AI generation. | False |
| `--disable-ocr-cache` | Force fresh Mistral OCR. | False |
| `--verbose` | Print inferred per-file metadata. | False |

## Offline category backfill

Write categorized copies or update existing Moodle XML in place.

```bash
python scripts/backfill_moodle_categories.py \
  --source-root ../question-papers-vault \
  --input-root ../question-papers-vault-moodle \
  --subtree neet_ug/ncert_exemplar/class11/biology \
  --output-root ../question-papers-vault-categorized \
  --top-category "Chapterwise Question Bank" \
  --languages english \
  --languages english,bengali \
  --languages english,hindi \
  --dry-run
```

Remove `--dry-run` after reviewing the preview.

| Option | Purpose | Default |
|---|---|---|
| `--source-root PATH` | Required root containing original PDFs or chapter files. | None |
| `--input-root PATH` | Required root containing existing Moodle XML. | None |
| `--output-root PATH` | New copy directory, or the input root for in-place updates. | None |
| `--backup-root PATH` | Required new separate backup directory for in-place updates. | None |
| `--top-category TEXT` | Required top-level Moodle category. | None |
| `--subtree PATH` | Process only this directory relative to `--input-root`. | Whole input root |
| `--languages LANGUAGES` | Repeat for every language combination to match. | Required |
| `--legacy-languages LANGUAGES` | Language combination for XML named exactly like its source. | None |
| `--spec PATH` | Original paper/batch spec for an existing paper-output tree. | None |
| `--dry-run` | Preview mappings without writing files. | False |

In-place updates require a new separate backup root and a stopped set of pipeline writers. The script validates checkpoint output hashes before writing and protects resume integrity.

## NCERT Exemplar validation

```bash
python scripts/check_ncert_exemplar_xml.py \
  --root ../ncert-exemplar-staging
```

| Option | Purpose | Default |
|---|---|---|
| `--root PATH` | Required root containing extracted language XML files. | None |

The checker reports missing language files, unsupported question types, malformed matching items, invalid grading, missing referenced images, and unequal question counts.

## Offline NCERT recovery

Rebuild XML from saved checkpoint responses without AI or OCR requests:

```bash
python scripts/rebuild_ncert_exemplar_xml.py \
  --source-root ../question-papers-vault-moodle/neet_ug/ncert_exemplar \
  --output-root ../ncert-exemplar-recovered
```

| Option | Purpose | Default |
|---|---|---|
| `--source-root PATH` | Existing bank or backup containing checkpoints and saved responses. | None |
| `--output-root PATH` | Required new, separate staging directory. | None |

The output directory must not already exist. Rebuilt files contain no checkpoints and cannot be resumed.

## Remote cleanup

Delete Google AI Studio batch jobs, managed environments, or both:

```bash
python scripts/cleanup.py batches
python scripts/cleanup.py environments
python scripts/cleanup.py all
```

| Argument/Option | Purpose | Default |
|---|---|---|
| `batches` | Delete Google AI Studio batch jobs. | Required positional value |
| `environments` | Delete managed agent environments. | Required positional value |
| `all` | Delete both resource types. | Required positional value |
| `--api-key KEY` | Google AI Studio API key. | `GEMINI_API_KEY` or secure prompt |

## Generated templates and Moodle integration

- Subject chapter-bank templates are under `src/academic_content_pipeline/resources/spec_templates/<exam>/`.
- The exam manifest is `src/academic_content_pipeline/resources/spec_templates/exam_template_manifest.yaml`.
- Exam type mixes are provisional review estimates, **not measured historical probabilities**. They retain the previous paper-style allocations and split the former general MCQs into calculation/conceptual shares of 80/20 for Mathematics, 60/40 for Physics, 40/60 for Chemistry and 10/90 for Biology (rounded to whole questions per section). Subject chapter-bank weights are derived from those paper counts, with manifest-defined practice-only adjustments. JEE Main, JEE Advanced, and WBJEE chapter banks include four-, five-, and six-statement single-choice patterns as optional 1% preferences each, not mandatory counts or claims about past-paper frequencies. Adaptive planning may omit unsuitable patterns. The existing multiple-correct type and its grading profiles remain separate; these statement patterns do not represent multiple-response questions. Mock-paper allocations are unchanged. Styles can overlap; each allocation chooses one primary style. Review these estimates against classified papers before treating them as historical frequencies.
- Question types use `resources/catalogs/question-types.yaml`. The former `mcq_types.yaml`, its names and IDs, and the pipeline CLI option `--mcq-types` are no longer supported. Update custom specs and catalogs explicitly; the old numerical type is ambiguous and must be reviewed as either `calculation-mcq` or `numerical-answer`. Separate-output filenames use underscore-normalized type names (for example `calculation_mcq`); use a fresh output root when regenerating rather than mixing them with old checkpoints or question banks.
- Paper section `scoring` declares a `mode` and correct, incorrect, and unanswered marks. Supported modes are `single-choice`, `numerical`, `proportional-multiple-choice` (credit proportional to correct selections, zero if any incorrect option is selected), and `conditional-multiple-choice` (numeric `partial-per-correct`, not free-text `partial_rules`). Chapter-bank `grading_profiles` are derived from paper sections. The shared grading code uses these rules rather than exam names. Adaptive chapter XML requires `grading_profiles`; multiple-response paper sections require an explicit mode.
- Generation supplies an explicit `grading-policy:policy-N` Moodle tag contract. The model identifies the correct options with positive fractions totaling 100, or supplies accepted numerical values and tolerances. The shared finalizer applies the same grading implementation as reviewed extraction: JEE Advanced Section 2 becomes `bsconditional` (+4 full, +1 per correct-only partial selection, -1 if any wrong selection); JEE Main negative numerical becomes `bsnegativenum`; WBJEE Category-3 remains native proportional `multichoice` with `single=false`, even when only one option is correct. Missing policy tags can be resolved only when exactly one policy matches the answer format; ambiguous, unknown and incompatible tags are rejected. Full-paper generation also verifies each section's question count. Multiple chapter policies sharing an answer format (for example 2-mark and 4-mark numerical) require explicit tags; the model's policy assignment still requires content/section review.
- For deferred-feedback single-choice questions, incorrect answer fractions—not the retry penalty—encode negative marks, and quiz slot marks must match the specified question marks. Existing single-policy single-choice validation remains strict. Custom types require their corresponding plugins to be installed and verified on the target Moodle site before import; offline generation does not inspect a live site's installed plugins. Generation/finalization tests do not certify the factual correctness of AI answers or OCR. XML generation with an instruction Markdown file requires a structured `--spec`; prose alone is not a verified grading contract. Extraction still requires a reviewed `--grading-profile` for verified historical scoring. Inspect previously completed XML before reuse; old cached outputs are not automatically migrated or certified.
- A custom chapter spec can declare a single shared rule, for example:

  ```yaml
  grading_profiles:
    - mode: single-choice
      correct: 4
      incorrect: -1
      unanswered: 0
  ```

  The generator includes the corresponding grading instructions and validates newly generated single-choice XML. Multiple profiles are supported through the per-question policy tags above; numerical tolerances and answer correctness must still be reviewed. XML validation failures, including invalid policy assignments, trigger up to three generation attempts; invalid full-paper responses are retained under `.failed/` and are not published to the successful-response cache. A failed cached override is rejected without making a new AI call.
- Prompts are organized by command under `prompts/commands/`, with shared rules in
  `prompts/shared/` and exam profiles in `prompts/exams/`. See
  [the prompt guide](prompts/README.md) for compatibility paths and cache behavior.
- Chapter question generation is organized in `processors/questions.py` (workflow),
  `processors/question_requests.py` (model requests and caches), and
  `processors/question_types_workflow.py` (per-type outputs and checkpoints).
  Existing `content_processors` imports remain available for compatibility.
- Mirrored question generation, extraction, and paper generation rebuild combined XML only when `--rebuild-combined-xml` is supplied.
- Run `python scripts/rebuild_combined_moodle_xml.py --output-root PATH [--subtree RELATIVE_PATH]` to rebuild hierarchical combined XML from existing outputs.
- Do not import individual source XML and an ancestor combined XML together unless duplicate questions are intentional.
- Enable **Get category from file** in Moodle for categorized XML imports.
- Run language combinations into separate staging trees or separate output roots because OCR caches, images, temporary files, and checkpoints are isolated per output root.

## Safe operation notes

- Keep specs and syllabuses inside the repository using relative paths for portable checkpoints.
- Resume settings must match category, source, spec, format, backend, and checkpoint-related configuration.
- `--force` replaces existing batch outputs for the selected language and should be used only when replacement is intentional.
- Stop all extraction, generation, repair, backfill, and other writers before category backfill or repair operations.
- Back up hidden checkpoint folders and OCR assets before recovery or repair.
- PDF OCR artifacts, saved prompts, profiles, and reference excerpts may contain sensitive or licensed source material; protect output directories accordingly.
