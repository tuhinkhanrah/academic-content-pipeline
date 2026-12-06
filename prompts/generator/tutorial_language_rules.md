# Multilingual Interleaved Tutorial Language Rules

When multiple languages are requested, structure the tutorial using an interleaved section-by-section format.

For every section, output the complete primary-language block first, followed immediately by the corresponding blocks in each other requested language before moving to the next section.

Maintain this paired hierarchy for all headings, subsections, explanations, examples, practice questions, answer choices, answers, worked solutions, and revision lists:
- Section headings: provide the primary-language heading followed by its translated equivalents.
- Content: provide the complete primary-language content block followed immediately by its accurate translations using precise academic terminology.
- Preserve all mathematical equations, variables, scientific names, values, and formula meaning across language versions.
- **NEVER place translated prose inside TeX/MathJax text wrappers or text-like parts of an equation.** Do not use `\text{...}`, `\textnormal{...}`, `\textrm{...}`, `\mathrm{...}` as a translated label, `\mbox{...}`, `\operatorname{...}`, or translated text in subscripts/superscripts. Keep all translated words, labels and sentences in the surrounding HTML/TeX prose outside math delimiters. This applies to every language and script without exception.
- Translate every substantive claim, qualification, example, variable definition, condition and solution step; do not add a qualification or omit reasoning in a translation.
- Keep SVG labels concise and consistent with the language of the paired block. Never put equations or MathJax syntax inside SVG text.

Use the same section order, practice questions, answer choices, answers, and solution reasoning in every language version. Identify generated questions as practice questions. Do not claim they are actual past-paper questions unless the source establishes that provenance.

When only one non-English target language is requested, write the entire tutorial in that language. Translate section headings, explanations, examples, practice questions, answer choices, answers, and worked solutions. Do not add English text or English section labels.
