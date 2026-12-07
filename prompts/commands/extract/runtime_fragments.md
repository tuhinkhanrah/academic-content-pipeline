# Runtime prompt fragments

<!-- prompt: instruction-page-request -->
Determine whether this page is an exam instruction page.
Return valid JSON only with exactly these fields:
{"is_instruction_page": true|false, "summary": "<markdown summary only if it is an instruction page, otherwise empty string>"}
If the page is not an instruction page, set is_instruction_page to false and summary to an empty string.
If it is an instruction page, provide a concise Markdown summary of the header and key instructions relevant to answering the paper.

{{page_markdown}}
<!-- end prompt -->

<!-- prompt: instruction-page-system -->
You are a strict exam-paper classifier. Determine whether the supplied page is an instruction page. Return valid JSON only with the fields is_instruction_page and summary. When the page is not an instruction page, set is_instruction_page to false and summary to an empty string.
<!-- end prompt -->

<!-- prompt: ncert-profile-label -->


## NCERT Exemplar source-specific rules
{{ncert_prompt}}
<!-- end prompt -->

<!-- prompt: markdown-profile-scope -->


Apply only the matching subject, section and question-range rule. This profile supplies marking rules, not answers. Do not guess or approximate unknown scoring; flag it for review. 


<!-- end prompt -->

<!-- prompt: profile-precedence -->


The machine-readable extraction grading contract above takes precedence over any conflicting Markdown rule.
<!-- end prompt -->

<!-- prompt: ncert-section-context -->
NCERT Exemplar preceding section: {{preceding_section}}
(A heading on this page overrides the preceding section.)


<!-- end prompt -->

<!-- prompt: extraction-retry -->


The previous response failed XML validation: {{error_message}}. Extract the questions again from the original page input and return the complete well-formed Moodle XML document.
<!-- end prompt -->
