# Runtime prompt fragments

<!-- prompt: chapter-difficulty-distribution-exact -->
Target proportions (shares of questions, not difficulty scores): Easy {{easy_percent}}%, Medium {{medium_percent}}%, Hard {{hard_percent}}%. The exact question quotas below take precedence.
<!-- end prompt -->

<!-- prompt: chapter-difficulty-distribution-target -->
Target proportions (shares of questions, not difficulty scores): Easy {{easy_percent}}%, Medium {{medium_percent}}%, Hard {{hard_percent}}%.
<!-- end prompt -->

<!-- prompt: chapter-difficulty-quota-rules-exact -->
These are exact question-count quotas for this request. Generate exactly the listed number of questions at each difficulty; do not treat the percentages as question counts. The three counts must sum to {{total_questions}}.
<!-- end prompt -->

<!-- prompt: chapter-difficulty-quota-line-exact -->
- Chapter Questions ({{total_questions}} questions total): Easy = exactly {{easy_count}} questions ({{easy_percent}}%); Medium = exactly {{medium_count}} questions ({{medium_percent}}%); Hard = exactly {{hard_count}} questions ({{hard_percent}}%).
<!-- end prompt -->

<!-- prompt: chapter-difficulty-quota-rules-target -->
For the full target of {{total_questions}} questions, use the integer difficulty quotas below; do not treat the percentages as question counts. If the chapter source supports fewer than {{total_questions}} questions, preserve these proportions across the generated questions.
<!-- end prompt -->

<!-- prompt: chapter-difficulty-quota-line-target -->
- Chapter Questions ({{total_questions}} target questions): Easy = {{easy_count}} questions ({{easy_percent}}%); Medium = {{medium_count}} questions ({{medium_percent}}%); Hard = {{hard_count}} questions ({{hard_percent}}%).
<!-- end prompt -->

<!-- prompt: chapter-difficulty-rounding-target -->
If a percentage cannot produce a whole question, use the integer quotas shown above.
<!-- end prompt -->
