# Moodle XML Reference Templates (Compact)

Skeleton structures for each question type. Reuse these tag shapes; fill content per question. Feedback text should follow the Feedback Rules in the core rules doc, not the placeholder text below.

The grade and fractions below are illustrative only. Follow the applicable exam
scoring instructions. Moodle `<penalty>` is a retry penalty, not a wrong-answer
deduction; for deferred feedback use zero retry penalty and encode a
single-choice deduction in each wrong answer's fraction. Native numerical
cannot deduct marks for an unmatched answer. Native multi-response and matching
cannot implement every partial-credit or all-or-nothing rule; do not claim
otherwise or substitute a different rule.

For generated assessments, the machine-readable grading contract supplied by
the pipeline overrides these native skeletons. Retain the assigned
`grading-policy:policy-N` tag and identify all correct options with positive
fractions totaling 100. The pipeline finalizes conditional multiple-response
as `bsconditional` and negative numerical as `bsnegativenum`, and rejects
missing or ambiguous policy assignments. Do not confuse an answer's correctness
with its final partial-credit weight. Reviewed extraction uses the source IDs,
source option order and independently supplied paper-specific key instead.

The generated XML MUST NOT contain `<correctfeedback>`, `<partiallycorrectfeedback>`, or `<incorrectfeedback>`. Use only `<generalfeedback format="html">` for the complete solution explanation.

The skeletons in Sections 2-7 are text-only for brevity. Whenever a question, option, or explanation carries a diagram, photo, graph, or chemical structure, apply Section 8, except that native matching dropdown answers must remain plain text as specified in Section 6.1.

## 1. File Wrapper

<?xml version="1.0" encoding="UTF-8"?>
<quiz>
  <!-- Individual <question> nodes go here -->
</quiz>

## 2. Single-Response MCQ (`single="true"`)

Applies to standard direct-answer, "best answer", and negative/"NOT"/"EXCEPT" phrasing — same skeleton, only questiontext wording changes.

<question type="multichoice">
  <name><text>NAME</text></name>
  <questiontext format="html"><text><![CDATA[<p>QUESTION</p>]]></text></questiontext>
  <generalfeedback format="html"><text><![CDATA[<p>EXPLANATION</p>]]></text></generalfeedback>
  <defaultgrade>1.0000000</defaultgrade>
  <penalty>0.0000000</penalty>
  <hidden>0</hidden>
  <single>true</single>
  <shuffleanswers>true</shuffleanswers>
  <answernumbering>abc</answernumbering>
  <answer fraction="100" format="html"><text><![CDATA[<p>CORRECT_OPTION</p>]]></text></answer>
  <answer fraction="0" format="html"><text><![CDATA[<p>DISTRACTOR</p>]]></text></answer>
  <tags>
    <tag><text>standard:VALUE</text></tag>
  </tags>
</question>

## 3. Multi-Response MCQ (`single="false"`)

Same skeleton as above with `<single>false</single>`. Answer fractions must
implement the applicable grading rule; equal positive fractions and arbitrary
negative fractions are not a general solution.

## 4. Statement-Based MCQ (2 or 3+ statements)

Same skeleton as Section 2. `questiontext` lists statements (`Statement I/II` or an `<ol>`); options are combination phrases (e.g. "1 and 2 only", "Both Statement I and Statement II are correct"). Set `<shuffleanswers>false</shuffleanswers>` since combination options are position-dependent.

## 5. Assertion–Reasoning MCQ

Fixed 4-option pattern — always use exactly these option texts in this order:
The fractions shown are illustrative: set fraction 100 on whichever option is
actually correct and apply the configured wrong-answer fraction to the others.

<question type="multichoice">
  <name><text>NAME</text></name>
  <questiontext format="html"><text><![CDATA[
    <p><strong>Assertion (A):</strong> ASSERTION_TEXT</p>
    <p><strong>Reason (R):</strong> REASON_TEXT</p>
  ]]></text></questiontext>
  <generalfeedback format="html"><text><![CDATA[<p>EXPLANATION</p>]]></text></generalfeedback>
  <defaultgrade>1.0000000</defaultgrade>
  <penalty>0.0000000</penalty>
  <single>true</single>
  <shuffleanswers>false</shuffleanswers>
  <answernumbering>abc</answernumbering>
  <answer fraction="100" format="html"><text><![CDATA[<p>Both (A) and (R) are correct and (R) is the correct explanation of (A).</p>]]></text></answer>
  <answer fraction="0" format="html"><text><![CDATA[<p>Both (A) and (R) are correct but (R) is NOT the correct explanation of (A).</p>]]></text></answer>
  <answer fraction="0" format="html"><text><![CDATA[<p>(A) is correct but (R) is incorrect.</p>]]></text></answer>
  <answer fraction="0" format="html"><text><![CDATA[<p>(A) is incorrect but (R) is correct.</p>]]></text></answer>
  <tags><tag><text>standard:VALUE</text></tag><tag><text>typology:assertion-reason</text></tag></tags>
</question>

## 6. Matching Questions

### 6.1 Native (`type="matching"`)

Use one `<subquestion>` for each item and its correct match. Repeat as needed.
Translate language-dependent item and match text according to the requested
languages; keep language-independent symbols and units canonical. If the source
includes an extra unmatched choice, add it as a subquestion with an empty
`<text>` and its distractor inside `<answer><text>`.

For `type="matching"` only, every dropdown `<answer><text>` must be concise,
self-contained plain text. Never put HTML tags (such as `<sub>`, `<sup>`, `<p>`,
or `<span>`) or LaTeX/MathJax delimiters (`\(...\)`, `\[...\]`, `$...$`,
or `$$...$$`) there, including in distractors: Moodle dropdowns do not render
them. Use Unicode notation (e.g. ⁰ ¹ ² ³ ⁴ ⁵ ⁶ ⁷ ⁸ ⁹ ⁺ ⁻, ₀ ₁ ₂ ₃ ₄,
α β γ Δ θ λ μ ν π σ ω, → ⇌ × ÷ ± ≤ ≥ ∞) or clean plain text such as
`sp3d2`, `sp³d²`, `SF4`, or `NO2+`. XML-special characters must still be
escaped. Normal HTML and MathJax remain allowed in `<questiontext>`,
`<generalfeedback>`, and the left-hand `<subquestion><text>`.

<question type="matching">
  <name><text>NAME</text></name>
  <questiontext format="html"><text><![CDATA[<p>QUESTION</p>]]></text></questiontext>
  <generalfeedback format="html"><text><![CDATA[<p>EXPLANATION</p>]]></text></generalfeedback>
  <defaultgrade>1.0000000</defaultgrade>
  <penalty>0.0000000</penalty>
  <hidden>0</hidden>
  <shuffleanswers>true</shuffleanswers>
  <subquestion format="html">
    <text><![CDATA[<p>ITEM_1</p>]]></text>
    <answer><text>MATCH_1</text></answer>
  </subquestion>
  <subquestion format="html">
    <text><![CDATA[<p>ITEM_2</p>]]></text>
    <answer><text>MATCH_2</text></answer>
  </subquestion>
  <subquestion format="html">
    <text><![CDATA[<p>ITEM_3</p>]]></text>
    <answer><text>MATCH_3</text></answer>
  </subquestion>
  <tags><tag><text>standard:VALUE</text></tag><tag><text>typology:match-list-matching</text></tag></tags>
</question>

Optional distractor (include inside the question only when present in the source):

<subquestion format="html">
  <text></text>
  <answer><text>DISTRACTOR</text></answer>
</subquestion>

### 6.2 Via Standard MCQ (`type="multichoice"`)

Use the Section 2 skeleton; put an HTML `<table>` of Column I/II pairs in `questiontext`, and combination strings (e.g. "1-B, 2-C, 3-A") as the options. Tag `typology:match-list-multichoice`.

## 7. Numerical Question (`type="numerical"`)

<question type="numerical">
  <name><text>NAME</text></name>
  <questiontext format="html"><text><![CDATA[<p>QUESTION</p>]]></text></questiontext>
  <generalfeedback format="html"><text><![CDATA[<p>EXPLANATION</p>]]></text></generalfeedback>
  <defaultgrade>1.0000000</defaultgrade>
  <penalty>0.0000000</penalty>
  <answer fraction="100" format="moodle_auto_format">
    <text>NUMERIC_ANSWER</text>
    <tolerance>0.5</tolerance>
  </answer>
  <unitgradingtype>0</unitgradingtype>
  <unitpenalty>0.1000000</unitpenalty>
  <showunits>3</showunits>
  <tags><tag><text>standard:VALUE</text></tag></tags>
</question>

## 8. Image & Diagram Embedding

Applies to every question type above. A Moodle image is always two parts that must stay separate:

1. A reference `<img src="@@PLUGINFILE@@/FILENAME" />` inside the `<text>` CDATA.
2. A `<file name="FILENAME" path="/" encoding="base64">` sibling holding the payload.

The `<file>` element is a sibling of `<text>`, never a child of it. The `name` attribute must match the `@@PLUGINFILE@@` reference exactly. Use a unique filename per image within a question.

### 8.1 Diagram in the question stem

<questiontext format="html">
  <text><![CDATA[<p>QUESTION</p><p><img src="@@PLUGINFILE@@/q1_diagram.png" alt="DESCRIPTION" /></p>]]></text>
  <file name="q1_diagram.png" path="/" encoding="base64">BASE64_BYTES_ONLY</file>
</questiontext>

### 8.2 Diagram inside an answer option

Use when the options themselves are graphical (structures, graphs, ray diagrams). Each option carries its own file.

<answer fraction="100" format="html">
  <text><![CDATA[<p><img src="@@PLUGINFILE@@/q1_opt_a.png" alt="Option A" /></p>]]></text>
  <file name="q1_opt_a.png" path="/" encoding="base64">BASE64_BYTES_ONLY</file>
</answer>

### 8.3 Diagram inside generalfeedback

<generalfeedback format="html">
  <text><![CDATA[<p>EXPLANATION</p><p><img src="@@PLUGINFILE@@/q1_solution.png" alt="Worked solution" /></p>]]></text>
  <file name="q1_solution.png" path="/" encoding="base64">BASE64_BYTES_ONLY</file>
</generalfeedback>

### 8.4 Prohibitions

- Never put base64 bytes, a `data:image/...;base64,` URI, or a `<file>` tag inside `<text>`.
- Never emit an `@@PLUGINFILE@@` reference without its matching `<file>` sibling, and never emit a `<file>` that nothing references.
- Never use remote URLs, local filesystem paths, or `<img>` tags with a bare filename as `src`.
- `<file>` content is raw base64 characters only — no prefix, whitespace formatting, markdown fences, or commentary.
