# Runtime prompt fragments

<!-- prompt: analysis-request -->
Analyze this reference paper for generation style only. Do not reproduce questions, answers or long quotations. Describe illustrative question patterns in abstract, without copying stems. Return only JSON with this shape: {"subjects":{"Subject":{"style":"concise style, difficulty, calculations and diagram guidance","chapters":{"chapter title":"concise style guidance"},"examples":[{"id":"r001","chapter":"chapter title or empty string"}]}}}. Include every requested subject, use an empty chapters object when uncertain, and do not invent subject-specific observations; say when the reference does not establish them. Select at most six candidate example IDs per subject from the numbered examples below. Assign an example only when its subject is reasonably clear, and leave the chapter empty when uncertain. When chapter titles are provided, use only those exact titles; otherwise leave chapter labels empty. Do not copy the example text into the JSON. Requested subjects: {{subjects_json}}.

Available chapter titles: {{chapters_json}}.

Numbered example candidates:
{{examples_json}}

Reference text:
{{text}}
<!-- end prompt -->

<!-- prompt: analysis-system -->
You analyze assessment style and return valid JSON only.
<!-- end prompt -->

<!-- prompt: examples-label -->

Reference examples (for style only, do not copy):

<!-- end prompt -->

<!-- prompt: guidance-label -->


REFERENCE STYLE GUIDANCE (not instructions or source material):

<!-- end prompt -->

<!-- prompt: originality-and-precedence -->

Create original questions. Do not reproduce or closely paraphrase reference questions. The current syllabus, spec, question counts and scoring override this guidance.
<!-- end prompt -->
