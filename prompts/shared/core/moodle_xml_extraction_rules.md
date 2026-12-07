# Moodle XML Extraction Rules

- Defer questions that continue beyond the available context until they are complete.
- When a question began earlier, include it once the current context contains the complete question.
- For every extracted question, preserve the source wording, answer choices, labels, units, and relevant visual information.

## Grading Evidence and Exceptions
- Identify the exact paper, subject, section, source question number, and applicable rule from the provided source. A generated Markdown grading profile is unreviewed guidance, not an authoritative key; a fallback scheme is not an official rule.
- Use an available final official answer key or correction for this exact paper, without guessing missing keys or exceptions. If no such source is provided or verified, do not claim the answer or scoring is verified.
- Preserve the conditions for full, partial, incorrect, and unanswered marks. Distinguish exact answer sets, accepted alternative sets, per-row matrix scoring, and any rule awarding marks to all candidates, including unanswered responses when explicitly stated.
- Do not approximate unsupported scoring with native fractions, silently convert matrix rows, or treat a correct-only subset as an alternative complete set unless the source explicitly permits it.
- If grading is missing, disputed, or cannot be represented faithfully, add `review:required`. If the source rule is known but the available Moodle representation cannot implement it, also add `grading:unsupported`. Describe the issue and the applicable source evidence in general feedback when available. Set `<hidden>1</hidden>` and keep the question out of graded quizzes; verify its question-bank status after import because the XML marker alone may not hide it.
- For a reviewed machine-readable profile, preserve the supplied source identity and option order. Do not override the reviewed key; flag conflicts or unsupported rules for review. Review flags are not a substitute for validating the final XML and actual Moodle quiz grading.

## No Correct Original Option
- If the complete source question and every original choice have been verified and none is correct, preserve all original choices and append an editorial choice: "None of the original options is correct." Translate the choice into each requested language.
- Give the editorial choice fraction 100 and apply the paper's incorrect-answer fractions to the original choices. Preserve the paper's single- or multiple-response behavior and full marks; ensure a mixed multiple-response selection receives the prescribed score.
- In general feedback, explain the correct result and why no original choice matches, and identify the new choice as an editorial addition, not part of the source paper.
- Do not add this choice merely because OCR, a diagram, a source answer, or the grading rule is missing or disputed. Flag unresolved questions for review instead of asserting that no choice is correct.
- When a reviewed grading profile is supplied, use this editorial choice only if the reviewed key identifies its appended position as correct. Do not override the reviewed key or invent a grade; a conflicting or incomplete key requires review.

## Unresolved Multiple-Choice Questions
- If a multiple-choice question cannot be resolved reliably because its text, options, visual, or answer is incomplete or disputed, preserve the available original choices and append a temporary editorial choice: "This question requires manual review; its text, options, or answer may be unclear." Translate the choice into each requested language.
- Set the temporary choice's fraction to 100 and the original choices' fractions to 0; this is an import placeholder, not a verified answer or exam score. In general feedback, describe the specific issue and explicitly identify the added choice as a temporary placeholder, not part of the source.
- Set `<hidden>1</hidden>` and add the `review:required` tag. The XML marker alone may not hide the imported question: verify and set its question-bank status to hidden after import. Keep it out of graded quizzes until the question and its scoring have been reviewed.
- If a reviewed grading profile is supplied, the grading pipeline rejects `review:required` questions rather than overriding the placeholder or the reviewed key. Resolve the question and its key before applying the profile.

## Source Visual Preservation
- A question that cannot be understood without a visual must carry that visual into the output.
- Inspect rendered source pages for circuits, graphs, ray diagrams, geometry figures, chemical or biological structures, apparatus, photographs, and data tables.
- For XML output, reference supplied images with `@@PLUGINFILE@@/EXACT_IMAGE_ID` and let the post-processor inject the matching file payload.
- Do not invent, crop away, or silently omit labels, units, axes, or answer-option figures.

## Online Answer Verification
- When online verification is enabled, search for each extracted question using distinctive text fragments.
- Retrieve an authoritative answer key or solution and verify the designated answer before emitting XML.
- Do not claim online verification when it was not performed.
