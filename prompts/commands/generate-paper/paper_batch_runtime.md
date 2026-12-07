# Runtime prompt fragments

<!-- prompt: subject-count -->
Generate exactly {{question_count}} questions for {{subject_name}}.
<!-- end prompt -->

<!-- prompt: chapter-plan-request -->
Create a proposed chapter-level question allocation for a competitive-exam mock paper. Use the complete syllabus below to judge each chapter's breadth and question potential. This is a reasoned allocation, not an official historical weighting. Allocate integer question counts; a chapter may receive zero only when its scope does not support a suitable question. Every listed chapter ID must appear exactly once, and counts must sum exactly to {{total_questions}}. Return only JSON in this shape: {"chapters":[{"id":"chapter-id","questions":2}]}.

Subject: {{subject_name}}
Total questions: {{total_questions_2}}

Complete syllabus chapters:
{{chapter_text}}
<!-- end prompt -->

<!-- prompt: group-count -->
Generate exactly {{group_count}} questions for {{subject_name}} using only the chapter quotas specified in the user request.
<!-- end prompt -->

<!-- prompt: chapter-plan-system -->
You are an exam-paper blueprint planner. Return only valid JSON matching the requested chapter allocation schema. Do not write questions.
<!-- end prompt -->

<!-- prompt: chapter-plan-retry -->
{{prompt}}

The previous allocation failed validation: {{exc}}
Previous response:
{{raw_plan}}

Correct the allocation and return the complete JSON object. The counts must sum to exactly {{question_count}}.
<!-- end prompt -->

<!-- prompt: batch-originality -->


BATCH GENERATION REQUIREMENTS:
- This is test set {{test_index}} of {{test_count}}, paper '{{paper_id}}'. Follow this paper specification exactly.
- Generate novel questions; do not copy or paraphrase any previously used question stems listed below.

<!-- end prompt -->

<!-- prompt: previous-stems-label -->

Previously used question stems:

<!-- end prompt -->

<!-- prompt: subject-only -->
{{additional_prompt}}
- Generate exactly {{question_count}} questions for {{subject_name}} only; do not generate questions for other subjects.

<!-- end prompt -->

<!-- prompt: group-xml-retry -->

The previous response for this group contained malformed XML: {{error}}. Produce a complete replacement and strictly validate and correct its XML before sending it.

<!-- end prompt -->

<!-- prompt: chapter-tagging -->
- Assign questions to chapters exactly as listed below. For every question, set its Moodle <name><text> to start with the exact chapter ID in square brackets, e.g. [ch001-example] Question title.

<!-- end prompt -->
