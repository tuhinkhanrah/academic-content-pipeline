# JEE Main Exam Instructions

## Moodle XML grading contract

For generation, retain each supplied `grading-policy:policy-N` tag. Use native
single-choice multichoice for single-choice sections. Numerical questions use
the declared scoring policy: correct 4, incorrect -1, unanswered 0. Emit
accepted numerical values with explicit tolerances; the pipeline finalizes
negative numerical grading as `type="bsnegativenum"` with a -25% wildcard for
unmatched answers. Native Moodle numerical alone cannot implement this
deduction, so verify that the required plugin is available before import.
For extraction, preserve source IDs and option order; apply the reviewed,
paper-specific key and scoring profile separately. Use deferred feedback,
zero retry penalty, and quiz slot marks equal to each question's 4-mark grade.

## Mathematics Section A

- Number of Questions: 20
- Question Number : 1 to 20
- Number of Questions to be attempted: 20
- Section Marks: 80
- Multiple Choice Questions (MCQs)
- Each correct answer is awarded +4 marks
- Each incorrect answer results in −1 mark
- Moodle single-choice: defaultgrade 4, correct fraction 100, wrong fraction -25, retry penalty 0; use deferred feedback and a 4-mark quiz slot.

## Mathematics Section B
- Number of Questions: 5
- Question Number : 21 to 25
- Number of Questions to be attempted: 5
- Section Marks: 20
- Numerical Value Questions
- Each correct answer is awarded +4 marks
- Each incorrect answer results in −1 mark
- Native Moodle numerical cannot represent the wrong-answer deduction; exact grading requires a compatible verified question type.

## Physics Section A
- Number of Questions: 20
- Question Number : 26 to 45
- Number of Questions to be attempted: 20
- Section Marks: 80
- Multiple Choice Questions (MCQs)
- Each correct answer is awarded +4 marks
- Each incorrect answer results in −1 mark
- Moodle single-choice: defaultgrade 4, correct fraction 100, wrong fraction -25, retry penalty 0; use deferred feedback and a 4-mark quiz slot.

## Physics Section B
- Number of Questions: 5
- Question Number : 46 to 50
- Number of Questions to be attempted: 5
- Section Marks: 20
- Numerical Value Questions
- Each correct answer is awarded +4 marks
- Each incorrect answer results in −1 mark
- Native Moodle numerical cannot represent the wrong-answer deduction; exact grading requires a compatible verified question type.

## Chemistry Section A
- Number of Questions: 20
- Question Number : 51 to 70
- Number of Questions to be attempted: 20
- Section Marks: 80
- Multiple Choice Questions (MCQs)
- Each correct answer is awarded +4 marks
- Each incorrect answer results in −1 mark
- Moodle single-choice: defaultgrade 4, correct fraction 100, wrong fraction -25, retry penalty 0; use deferred feedback and a 4-mark quiz slot.

## Chemistry Section B
- Number of Questions: 5
- Question Number : 71 to 75
- Number of Questions to be attempted: 5
- Section Marks: 20
- Numerical Value Questions
- Each correct answer is awarded +4 marks
- Each incorrect answer results in −1 mark
- Native Moodle numerical cannot represent the wrong-answer deduction; exact grading requires a compatible verified question type.