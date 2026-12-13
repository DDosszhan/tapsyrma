# Tapsyrma V2 rollout

The existing Course → Chapter → Topic → Lesson hierarchy stays in place. Formal
assessments remain in Exams. A chapter is imported as a draft and published only
after teacher review.

## Stage 1 — Unit and content foundation

- Add Learn, Practice and Mastery unit types while retaining `mixed` for older
  lessons and their progress records.
- Render structured, escaped content blocks and embed existing lesson questions
  at `quick_check` and `question_group` positions.
- Add objective IDs to units and questions. Validate V2 chapter folders before
  import, keep the V1 importer, reject unsupported question kinds and unsafe
  assets, and import new chapters as drafts.
- Exit gate: V1 and V2 course tests pass; preview and repeat import do not
  change existing answers or published content.

The first implementation supports a reviewed **folder** package. A ZIP upload
flow, imported image assets and arbitrary SVG are not yet supported. Diagrams
must be reviewed static files registered in the codebase.

## Stage 2 — Chapter 5 teaching pilot

- Review all 15 System Software units and their 60 original scored questions
  against the applicable official syllabus, question keys and marking rubrics.
- Verify any textbook or past-paper claim against the actual source before it
  is used. The current draft records the official syllabus source; the named
  coursebook and mark schemes were not available during drafting.
- Try the draft with a small Grade 10 group. Record unclear explanations,
  ambiguous answers and timing, then revise before publishing more widely.
- Exit gate: teacher signs off syllabus coverage, answer keys, scoring and
  student-facing English; no unit becomes visible merely because it was imported.

## Stage 3 — Shared question interactions

The shared engine handles answer parsing, deterministic grading and question
widgets for Exams and Courses. Lesson practice also has table completion,
trace tables, diagram labelling and code completion. The V2 importer and
teacher editor validate these lesson formats before saving. The migration adds
fields to lesson questions and preserves existing answer and progress rows.
See [structured questions](../courses/content/IMPORTING_V2.md#structured-questions).

## Stage 4 — Mastery and teacher diagnostics

- In Mastery units, learners submit an answer to every question before
  feedback, explanations or retries are available. The first pass earns
  mastery at 80% of the available marks when all its answers are graded.
- The best score adds each question's highest mark. The submission count
  includes individual answers and retries. Both use current question versions.
  The existing unit completion indicator still tracks full marks.
- Section administration includes an Objective mastery report. It shows
  first response marks and coverage by goal for active student accounts in
  the course grade, with no identifiable student information in the report.

## Stage 5 — Simulations and adaptive review

- Review uses marks lost on current, published lesson questions. It groups
  tagged mistakes by objective and older untagged mistakes by lesson.
  Exercises come from published practice for the learner's grade. Topics
  without an eligible exercise link back to the lesson.
- A full-mark review advances the spacing to 1, 3, 7, 14 and 30 days.
  An incorrect review is due again after one day. A new error in a regular
  lesson reopens the topic. The schedule is separate from marks and progress
  in lessons, Mastery and Exams.
- The simulation library offers disk defragmentation, binary place values,
  logic gates and program translation. Lessons can use the same components
  with [validated parameters](../courses/content/IMPORTING_V2.md#content-blocks).

## Model evaluation before a production switch

Keep the current production model settings while testing. For new curriculum
drafts, compare `gpt-6-luna`, `gpt-6.2-sol` and `gpt-6.3-astra` on the same
Chapter 5 briefs. For grading, compare the current `gpt-6.1-sol` with
`gpt-6.2-sol` and `gpt-6.3-astra` on anonymised answers with teacher marks.
Measure syllabus errors, wrong keys, teacher edit time, grading errors greater
than one mark, false full credit, latency and cost per accepted item. Choose a
model separately for drafting and grading; require teacher review before any
model-generated content is published. Store model choices only in private
environment settings.
