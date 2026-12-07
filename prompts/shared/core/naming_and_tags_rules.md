# Question Naming

## 1. Dynamic Question Name Assembly
Construct the question name dynamically using **ONLY** the available metadata tokens, strictly joined by single underscores, followed by a plain-text snippet:
`AVAILABLE_TOKENS_JOINED_BY_UNDERSCORE - snippet`

* **Allowed Tokens (In Order if Present):** `EXAM`, `SUBJECT`, `YEAR`, `SECTION`, `CHAPTER`, `TYPOLOGY`, `QNUM`
* **NO PLACEHOLDERS / NO GUESSING:**
  * NEVER invent or assume missing tokens (e.g., do **NOT** add `SECTION_A`, `SECTION`, `SEC1`, `CHAPTER`, or `GENERAL` unless explicitly printed in the paper).
  * Skip any token that is not explicitly present in the source text. Do NOT leave trailing or double underscores (`__`).
* **STRICT FORBIDDEN FORMATS:** Do NOT use spaces, parentheses `()`, or hyphens `-` between the prefix tokens.
* **Formatting:**
  * Tokens MUST be UPPERCASE alphanumeric with spaces removed and joined strictly by underscores (e.g., `JEEMAIN_MATHEMATICS_2025_Q01`).
  * You MUST append a 5–8 word plain-text snippet at the very end, separated by a single hyphen and a space. Example: `_Q01 - Area bounded by the curves` (no HTML, LaTeX, or math delimiters).

## Canonical Examples

* **When Section & Chapter are Explicitly Present:**
  * Name: `WBJEE_CHEMISTRY_2026_CAT1_ORGANIC_MCQ_Q12 - Reaction of benzyl chloride with potassium hydroxide`

* **When Section is Missing (Skip `SECTION` token and tag completely):**
  * Name: `NEET_UG_PHYSICS_2026_THERMODYNAMICS_MCQ_Q05 - Work done during an isothermal expansion process`

* **When Section, Chapter, and Year are Missing:**
  * Name: `NEET_UG_BIOLOGY_MCQ_Q01 - Main function of chloroplast in plant cells`

# Tag Schema Rules
- Embed taxonomy tags inside a single `<tags>` block placed directly before `</question>`.
- Emit tags strictly in this fixed key order:
  - standard (MANDATORY)
  - year
  - shift
  - date
  - booklet
  - code
  - slot
  - lang
  - subject
  - section
  - class
  - topic
  - chapter
  - typology
  - category
  - difficulty
  - calculation
  - media
  - multiconcept
  - grading-policy
  - grading-mode
  - grading-correct
  - grading-incorrect
  - grading-unanswered
  - grading-partial-per-correct
  - source-question
  - grading
  - review

## Mandatory Standard Tag (`standard`)
- Every question MUST include a `standard` tag representing the target exams.
- NEVER omit the `standard` tag from the `<tags>` container.
- Use the target standard's kebab-case name, e.g. `standard:neet-ug`,
  `standard:jee-main`, `standard:jee-advanced`, or `standard:wbjee`.

## Mandatory Tag Formatting Laws
- **CRITICAL:** EVERY single tag MUST follow the `key:value` format.
- Use lowercase kebab-case for each key and value separately, except for the
  grading numbers and source identity specified below: lowercase words and
  numbers separated by single hyphens, with no underscores or spaces.
  Keep the colon separating the key from the value. A single word or number is
  valid, e.g. `subject:physics`, `year:2026`, or `lang:en`.
- **FORBIDDEN:** NEVER output raw values like `jee-main` or `mathematics`. You MUST output `standard:jee-main` and `subject:mathematics`.
- **FORBIDDEN:** NEVER emit placeholder values such as `none`, `n/a`, `unknown`, `not-available`, or `calculation:none`.
- **HARD RULE:** If a tag is not explicitly available or inferable from the source, omit that entire tag. Do not invent a value, do not substitute `none`, and do not emit a tag with a placeholder.
- Tag text format: `<tag><text>key:value</text></tag>`
- Do not emit duplicate keys, except for the required separate language tags.
- Do not emit keys outside the fixed schema.
- Emit only tags whose values are available/inferable from the source; if unavailable, omit that key.
- For generation, `grading-policy` is supplied by the machine-readable grading
  contract rather than inferred from the source. Retain exactly one assigned
  `grading-policy:policy-N` tag when a grading contract is supplied. Do not invent
  policy IDs or add this tag to extraction unless explicitly requested.
- For Markdown-driven XML extraction, when explicitly requested by the grading
  instructions, emit `grading-mode`, `grading-correct`, `grading-incorrect`,
  and `grading-unanswered`, plus `grading-partial-per-correct` for conditional
  multiple-choice. Use the exact mode and marks supported by the matching scheme;
  numeric values are signed or unsigned decimal numbers, e.g.
  `grading-incorrect:-1` or `grading-partial-per-correct:0.5`, not fractions.
  If the scheme or its assignment is unclear, follow the grading instructions
  to flag it unsupported rather than inventing tags.
- For reviewed-key extraction, emit `source-question:KEY` only when explicitly
  requested by the grading contract. Copy KEY exactly from the contract,
  including any additional colon, e.g. `source-question:physics:5`.
- For unresolved extracted questions, emit `review:required`; also emit
  `grading:unsupported` when the known source rule cannot be represented.
  Follow the Moodle XML extraction rules for review and placeholders.
- Enum normalization:
  - difficulty: `easy` | `medium` | `hard`
  - calculation: `light` | `moderate` | `heavy`
  - media: `text` | `diagram` | `graph` | `table` | `circuit` | `equation`
  - multiconcept: `true` | `false`

## Question Type Tag (`typology`)

Use the canonical names in `resources/catalogs/question-types.yaml` as the
`typology` value. Emit exactly one primary `typology` tag when the type is
known. For a generated question, use its assigned catalog type and generate
content consistent with that type. For extraction, classify from the source
and the represented answer format; if the primary type cannot be determined
reliably, omit the tag rather than inventing a classification and leave it for
review. Do not use generic values such as `typology:mcq` or
`typology:single-choice`.

| Tag | Use when |
| --- | --- |
| `typology:conceptual-mcq` | Single-choice concept or application question whose primary task is not a quantitative calculation. |
| `typology:calculation-mcq` | Single-choice question whose primary task is a quantitative calculation and whose answers are options. |
| `typology:assertion-reason` | Single-choice assertion and reason question evaluating the statements and their relationship. |
| `typology:statement-based-2` | Single-choice question evaluating exactly two statements. |
| `typology:statement-based-3` | Single-choice question evaluating exactly three statements. |
| `typology:statement-based-4` | Single-choice question evaluating exactly four statements. |
| `typology:statement-based-5` | Single-choice question evaluating exactly five statements. |
| `typology:statement-based-6` | Single-choice question evaluating exactly six statements. |
| `typology:match-list-matching` | Matching question with individually matched pairs, including `bsexactmatch`. |
| `typology:match-list-multichoice` | Single-choice question selecting a complete mapping between lists. |
| `typology:diagram-image` | Single-choice question whose primary task requires interpreting a visual. |
| `typology:sequencing` | Single-choice question selecting an order of events, steps, or processes. |
| `typology:numerical-answer` | Numeric entry without answer options, including `bsnegativenum`. |
| `typology:multiple-correct` | Multi-response question asking for all correct options, including `bsconditional` or `bsexactmulti`. |

For extracted questions with overlapping features, choose one primary type in
this order: multi-response; native matching; numerical entry; match/list MCQ;
assertion-reason; statement-based; sequencing; visual interpretation;
calculation; conceptual. A diagram or calculation can occur in another type:
do not override an assigned primary type merely because it has those features.
Use `media` or `calculation` for those additional characteristics when known.
Multiple accepted answers to a **single-choice** question do not make it
multi-response. Moodle's `<question type="...">` identifies the answer format
and is separate from the `typology` tag.
For an extracted statement-based question with more than six statements,
preserve the complete question and omit `typology` for review; do not truncate
it or assign an incorrect statement count.

## Language Tag Law (`lang`)
* Every target language must be emitted as its own individual tag using its 2-letter ISO code (e.g., `lang:en`, `lang:bn`).
* **FORBIDDEN:** combined/hyphenated/underscored tags like `lang:en_bn` or `lang:en-bn`. Never join multiple language codes into a single tag string — always emit one `<tag>` per language.
    `<tag><text>lang:bn</text></tag>`