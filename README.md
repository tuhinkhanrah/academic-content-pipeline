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
claim about printed chapter numbering. YAML supplies explicit titles/order.
When a subject has a `chapter-order.yaml`, the index requires every chapter ID
exactly once and uses that sequence instead of inferred filename weights. It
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

For new Moodle XML, the default [tagging instructions](prompts/core/naming_and_tags_rules.md)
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
| `--verify-online` | Verify extracted answers online. | False |
| `--grading-profile PATH` | Apply a reviewed, PDF-specific section mapping and answer key to XML extraction. Requires `--input-file`. | None |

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
```

Obtain the digest with `sha256sum paper.pdf`. Use the source question number
as a quoted, unique key and list correct option positions starting at 1 in
source order. For numerical questions provide the reviewed values and
tolerances; extracted values must match. This example is illustrative, not a
historical paper's key. Include exactly the questions in the requested page
range; missing, duplicate or unassigned IDs fail validation. A profile is
bound to the PDF digest and its contents and extraction prompt files are bound
to the checkpoint. A changed profile or prompt requires a fresh extraction. Review transcription, option order,
explanations and numerical tolerances before importing: grading validation
does not verify OCR or the supplied key.

The profile supports native single-choice, numerical without deductions, and
proportional multiple-choice with zero if any wrong option is selected.
Negative numerical answers use `bsnegativenum`; conditional multiple-response
answers use `bsconditional`. Install the corresponding Moodle question-type
plugins from the `bosonance-moodle-plugins` repository (`qtype/`)
before importing those XML types. They target Moodle 5.3.1 and are alpha;
test on an isolated site before production use. Qbank preview/import also
requires `local_bosonanceqbank` 1.3.8 or newer. The conditional type supports the
specific rule expressed by `partial-per-correct`: full marks for all correct
and no wrong selections, that many marks per selected correct option for a
proper subset, and `incorrect` if any wrong option is selected. Other
conditional rules are rejected. Moodle fractions have finite precision and
XML import accepts only its standard answer fractions; unsupported ratios are
rejected and some representable thirds are approximate. Use deferred feedback
and keep each quiz slot mark equal to its question's `defaultgrade`. Changing
the slot mark later can rescale existing attempts. Cross-course restore from a
separate question bank with embedded files has not been validated; test the
intended backup and restore workflow separately. Without a profile, extraction
remains available but its grading is unverified.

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
| `--difficulty-mix MIX` | Comma-separated difficulty ratios. | `easy:0.2,medium:0.5,hard:0.3` |
| `--exam-duration-minutes MINUTES` | Exam duration for PDF output. | None |
| `--translate-to LANGUAGES` | After generation, create English-master bilingual artifacts for comma-separated non-English languages. | None |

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
| `--max-paper-attempts COUNT` | Maximum new generation attempts for each unfinished paper per invocation. | `3` |
| `--difficulty-mix MIX` | Comma-separated difficulty ratios. | `easy:0.2,medium:0.5,hard:0.3` |
| `--exam-duration-minutes MINUTES` | Exam duration for PDF output. | None |
| `--reference-paper [PAPER_ID=]PATH` | Add a PDF or OCR Markdown reference; repeat for paper-specific batch references. Mutually exclusive with `--sample-pdf` and `--no-reference-paper`. | None |
| `--sample-pdf PATH` | Deprecated alias for `--reference-paper`. | None |
| `--no-reference-paper` | Ignore reference defaults declared in batch templates. Mutually exclusive with reference options. | False |
| `--reference-analysis-mode batched\|full` | Analyze references in fixed batches or as one full request. | `batched` |
| `--reference-analysis-model-name NAME` | Stateless Gemini model for reference analysis and chapter planning; defaults to `--model-name`. | `--model-name` |

`--reference-paper` may be unkeyed for every paper or keyed as `paper1=path/to/file.pdf`. Keyed references cannot be combined with unkeyed references. `--num-tests` is the desired total test-set count; increasing it while resuming appends test sets. `--force` cannot be combined with `--resume`.

Checkpointed batch-paper generation requires `--output-format xml`. Supported `uniqueness_scope` values are `all_papers`, `paper_type`, `test_set`, and `none`.
When using the path-mirrored paper-generation runner, template IDs such as `neet_ug`, `jee_main`, and `jee_advanced` are written under the canonical output folders `neet-ug`, `jee-main`, and `jee-advanced`. Nested spec folders remain unchanged.

### `generate-tutorial`

Generate or re-render an exam-oriented tutorial.

```bash
python -m academic_content_pipeline.unified_pipeline agent generate-tutorial \
  --input-file ../chapters/kinematics.md \
  --output-dir output/tutorials \
  --generate-pdf \
  --pdf-engine html
```

| Option | Purpose | Default |
|---|---|---|
| `--input-file PATH` | Use one PDF, Markdown or chapter-syllabus YAML source. | None |
| `--input-dir PATH` | Process chapter PDF/Markdown/YAML, or HTML with `--render-pdf`. | None |
| `--page-range START END` | Limit chapter PDF processing to an inclusive 1-based page range. | All pages |
| `--title TEXT` | Set the tutorial title. | None |
| `--generate-pdf` | Render the generated tutorial to PDF. | False |
| `--render-pdf` | Render existing HTML input to PDF beside the HTML; do not run AI generation. | False |

`--render-pdf` requires `--pdf-engine html`, exactly one HTML input source, and cannot be combined with `--generate-pdf`.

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
| `--xml-rules PATH` | Moodle XML generation rules. | `prompts/core/moodle_xml_rules.md` |
| `--xml-extraction-rules PATH` | Moodle XML extraction rules. | `prompts/core/moodle_xml_extraction_rules.md` |
| `--tags-rules PATH` | Naming and tag rules. | `prompts/core/naming_and_tags_rules.md` |
| `--templates PATH` | Moodle XML templates. | `prompts/core/moodle_xml_templates.md` |
| `--pdf-rules PATH` | Explicit PDF rules override. | None |
| `--pdf-rules-html PATH` | HTML PDF rules. | `prompts/core/pdf_html_rules.md` |
| `--pdf-rules-tex PATH` | TeX PDF rules. | `prompts/core/pdf_tex_rules.md` |
| `--reasoning-rules PATH` | Step-by-step reasoning and solution rules. | `prompts/core/reasoning_rules.md` |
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
| `--dry-run` | Print commands without executing extraction. | False |
| `--force` | Re-run extraction when target XML exists. | False |
| `--resume` | Resume per-PDF batch checkpoints. | False |
| `--repair` | Rebuild completed XML and checkpoints offline from saved responses. | False |
| `--repair-backup-root PATH` | Required new separate directory for pre-repair backups. | None |
| `--replace-pages START END` | Re-extract and replace saved batches for an inclusive page range. | None |
| `--disable-ocr-cache` | Disable local OCR cache. | False |
| `--rebuild-combined-xml` | Rebuild hierarchical combined Moodle XML after successful extraction. | False |
| `--verbose` | Print per-file metadata. | False |

`--repair` cannot be combined with `--resume`, `--force`, or `--replace-pages`. Combined Moodle XML is not rebuilt unless `--rebuild-combined-xml` is supplied. To rebuild later, run:

```bash
python scripts/rebuild_combined_moodle_xml.py \
  --output-root ../question-papers-vault-moodle \
  --subtree ncert-exemplar-question-bank
```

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

### Chapter question generation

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
For chapter-code inputs such as `kebo101.pdf`, the wrapper keeps XML in the
dedicated chapter directory and reuses a matching OCR cache in that directory's
`ocr/cache/`.
There is no `--resume` flag: matching outputs are reused by default. Adaptive
checkpoints embed the spec used to create them and record each completed XML's
category and SHA-256. On reuse, the embedded spec takes precedence over a
changed or explicitly supplied spec, so an interrupted run continues with its
original allocation rules. `--force` regenerates using the currently selected
spec when one is available; if not, it falls back to the embedded spec.
Language settings and saved output integrity must still match for reuse.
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
| `--difficulty-mix MIX` | Difficulty ratios. | `easy:0.2,medium:0.5,hard:0.3` |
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
specs cannot target the same output directory. Successful jobs rebuild
hierarchical combined Moodle XML after all jobs finish.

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
| `--difficulty-mix MIX` | Difficulty ratios. | `easy:0.2,medium:0.5,hard:0.3` |
| `--num-tests COUNT` | Test sets per spec. | `1` |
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
  --mode agent
```

| Option | Purpose | Default |
|---|---|---|
| `--source-root PATH` | Required root containing PDF/Markdown sources, or HTML files for `--render-pdf`. | None |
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
- Prompt rules are under `prompts/core/`, `prompts/extractor/`, `prompts/generator/`, `prompts/instructions/`, and `prompts/translator/`.
- Question generation and extraction rebuild combined XML only when `--rebuild-combined-xml` is supplied. Paper generation continues to rebuild after successful jobs.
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
