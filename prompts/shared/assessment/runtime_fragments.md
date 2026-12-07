# Runtime prompt fragments

<!-- prompt: difficulty-fallback -->
Fallback proportions (shares of questions, not difficulty scores): Easy {{easy_percent}}%, Medium {{medium_percent}}%, Hard {{hard_percent}}%. Use these only when a subject has no explicit difficulty proportions; the exact per-subject question quotas below take precedence.
<!-- end prompt -->

<!-- prompt: difficulty-quota-rules -->
These are exact question-count quotas for each subject. Generate exactly the listed number of questions at each difficulty; do not treat the percentages as question counts. The three counts for each subject must sum to that subject's total.
<!-- end prompt -->

<!-- prompt: difficulty-subject-quota -->
- {{subject_name}} ({{total_questions}} questions total): Easy = exactly {{easy_count}} questions ({{easy_percent}}%); Medium = exactly {{medium_count}} questions ({{medium_percent}}%); Hard = exactly {{hard_count}} questions ({{hard_percent}}%).
<!-- end prompt -->

<!-- prompt: difficulty-meaning -->
Difficulty meaning: Easy tests core knowledge or a direct, usually single-step application; Medium requires applying concepts or moderate multi-step reasoning; Hard requires deeper synthesis or non-routine, multi-step reasoning while remaining within the syllabus.
<!-- end prompt -->

<!-- prompt: difficulty-rounding -->
If a percentage cannot produce a whole question, use the exact integer quotas shown above; the counts are authoritative.
<!-- end prompt -->

<!-- prompt: exact-question-count -->
- Exact total question count (required): {{generation_question_count}}

<!-- end prompt -->

<!-- prompt: exact-difficulty-counts -->
- Required difficulty counts (out of {{generation_question_count}}): easy: {{easy_count}}, medium: {{medium_count}}, hard: {{hard_count}}
- Match these difficulty counts exactly.

<!-- end prompt -->

<!-- prompt: chapter-exam-calibration -->


# Exam-level calibration for chapter questions
Apply the question-level guidance below. The syllabus limits scope; runtime question types, counts and grading contracts take precedence. Difficulty labels are relative to the selected exam, not equivalent across exams.


<!-- end prompt -->

<!-- prompt: chunk-question-count -->
- Exact total question count (required): {{requested_count}}

<!-- end prompt -->

<!-- prompt: question-xml-retry -->


The previous response failed XML validation: {{exc}}. Return the complete corrected Moodle XML document.
<!-- end prompt -->

<!-- prompt: question-type-planner-system -->
You are a chapter-specific assessment planner. Your only task is to return a valid JSON question-type allocation as requested. Do not generate questions or Moodle XML.
<!-- end prompt -->

<!-- prompt: paper-xml-retry -->


Previous response failed XML validation: {{exc}}. Regenerate the complete paper.
<!-- end prompt -->
