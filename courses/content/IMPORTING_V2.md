# Tapsyrma V2 chapter folders

## Chapter 5 handoff ZIP

The reviewed portable System Software handoff has its own draft importer. Run
the first command against the target Grade 10 Computer Science course to
validate without writing. Add the flag after reviewing the dry run.

```powershell
python manage.py import_system_software_chapter --archive PATH --course-id N
python manage.py import_system_software_chapter --archive PATH --course-id N --apply
```

The importer creates 19 untimed lessons and links the twentieth unit as a
separate fixed Assessment with an initial duration of 35 minutes. Open the
chapter preview and Teacher sources in Courses administration. Staff with
section access can review the paper. Give the chapter editor `courses.change_section`
and `exams.change_exam` to set the draft Assessment duration from the chapter
preview before publication.

Publish the course, chapter and linked Assessment. Eligible students can open
Unit 20 from My courses, the chapter map or Unit 19 at any time. No code or
prior lesson completion is required. The start button creates the student's
question set and starts the timer. Reopening resumes the same attempt or
shows the submission status. A second attempt requires a personal invitation
from the teacher. Results remain hidden until the teacher releases them.

The map counts completed lessons separately from the timed Assessment. A
learner's last visit is stored in `LessonProgress.last_opened_at`. Older rows
use the original opening date until the learner returns. Staff previews use
the same navigation without recording visits or submitting answers.

Units 03, 05, 07, 12, 14 and 16 have interactive figures. The importer verifies
each specification against its digest in `chapter_media.py`. Only the selected
display data and predefined traces from `simulation_context` reach the browser.
The translator, Java and debugger examples display source as text and advance
through fixed states. They never execute the displayed program.

The original SVG stays visible until the interactive figure starts. **Diagram**
opens that same protected image. **Reset** restores the model or restarts the
selected trace, keeping corrections and debugger breakpoints as specified.
These activities do not create attempts or change grades. They stay out of
the public simulation library while the chapter is under review.

The 14 optional Past Paper links are hidden by default. In **Teacher sources**,
staff with section editing and lesson question viewing permissions can approve
or hide each question paper separately. Only approved links and the paper,
question and mark labels can appear in the published lesson. Mark schemes and
teacher notes stay private. Approval does not publish the lesson or Assessment.

Repeating the same ZIP verifies the saved content and keys. A different ZIP,
an edited chapter or an existing chapter at the same position causes a
conflict instead of replacing questions or carrying their marks forward.

## Native chapter folders

The V2 importer adds a reviewed chapter to an **existing** course. It creates a
draft chapter, so a teacher can preview it before publication. The V1
`import_course_chapter` command and existing student records remain intact.

```powershell
python manage.py import_chapter_v2 --course-id 1 --package system_software
python manage.py import_chapter_v2 --course-id 1 --package system_software --apply
```

The first command validates and previews without writing. Repeating `--apply`
skips identical units. Conflicting content, answer keys or positions stop the
whole import. Adding to a chapter already visible in a published course
requires `--allow-live`; review the change before using that flag.

## Folder format

Place a package at `courses/content/<safe-slug>/`:

```text
chapter.json
objectives.json
sources.json
units/
  01-os-theory/
    unit.json
    content.json
  02-os-practice/
    unit.json
    questions.json
```

`chapter.json`:

```json
{
  "schema_version": 2,
  "course": {"grade": 10, "subject": "Computer Science"},
  "chapter": {"title": "5. System Software", "position": 5, "description": ""},
  "topics": [
    {"id": "9618-5.1", "title": "5.1 Operating Systems", "position": 1, "description": ""}
  ]
}
```

`objectives.json` is a nonempty list of `{ "id", "text", "topic_id" }`.
`topic_id` must match a topic in the chapter, or be `null` for a chapter-wide
objective. Every declared objective must be mapped to at least one unit.
`sources.json` is a list of `{ "id", "title", "reference" }` and
may be empty. Source references are recorded, not verified automatically.

`unit.json`:

```json
{
  "schema_version": 2,
  "id": "9618-5.1-u01",
  "title": "Operating Systems and Resource Management",
  "position": 1,
  "type": "theory",
  "topic_id": "9618-5.1",
  "estimated_minutes": 10,
  "objective_ids": ["9618-5.1-01"],
  "prerequisites": [],
  "content_file": "content.json"
}
```

`position` is sequential across the whole chapter and is kept as the displayed
unit number. `prerequisites` must be
earlier unit IDs in the same package. `topic_id: null` places a unit directly
under the chapter. Types are `theory`, `practice` and `mastery`; existing V1
lessons retain `mixed`. Theory needs `content_file`. Practice and mastery need
`questions_file: "questions.json"` and `total_marks`, equal to the sum of
question points. A theory unit may also have questions; practice and mastery
may also have content blocks.

`questions.json` is a list of the current lesson question fields (`position`,
`active`, `kind`, `points`, `prompt`, options, answer keys, grading guidance)
plus:

```json
{
  "question_id": "9618-5.1-u01-q01",
  "objective_ids": ["9618-5.1-01"],
  "metadata": {
    "difficulty": "medium",
    "command_word": "explain",
    "source_type": "original_exam_style",
    "source_refs": [],
    "grading_method": "rubric"
  }
}
```

Question IDs must be unique across the chapter and course. Objective IDs must
belong to the unit. Metadata keys are optional, but only the five shown above
are supported. `source_refs` must point to IDs in `sources.json`.

### Structured questions

The existing `mcq`, `short` and `open` format above still works. Structured
questions use `question_id`, `position`, `active`, `kind`, `points`, `prompt`,
`objective_ids`, `metadata` and `interaction`. Add `structured_options` for
choice interactions and `student_guidance` for optional answer-free guidance.
Choice keys use zero-based indexes into `structured_options`. Text keys use
one list of accepted spellings per field.

| Kind | Required interaction fields and grading |
| --- | --- |
| `multiselect` | `answers` lists two or three correct indexes out of four options. One mark per correct choice, with one mark deducted per incorrect choice by default. `selection_rule: "exact_correct_only"` requires the specified number of choices and awards one mark per correct choice. |
| `matching` | `left` lists prompts. `answers` gives one index per prompt, worth one mark each. Use `scoring_rule: "classification_2_of_4"` for four prompts and two reusable categories worth two marks. |
| `ordering` | `answers` lists indexes in the correct order, worth one mark per position by default. Optional `scoring_rule` values are `"exact_only"` and `"paired_2_of_4"`. |
| `cloze` | Insert `[[1]]`, `[[2]]` and so on into the prompt. `answers` gives alternatives for each blank in that order. One mark per blank by default. `"exact_only"` awards one mark for all blanks. `"grouped_cloze_v1"` uses `group_sizes` for one mark per correct group. |
| `table_completion`, `trace_table` | `headers` lists column headings and `rows` contains text or `null` for each editable cell. `answers` gives alternatives for the null cells from left to right and top to bottom. Each editable cell is worth one mark. |
| `diagram_labelling` | `diagram_slug` points to a reviewed static diagram. List the corresponding visible markers in `labels` and accepted labels in `answers`. Each label is worth one mark. |
| `code_completion` | Put numbered markers inside the code in `prompt`. `answers` gives alternatives per marker. Code responses are case sensitive and preserve punctuation and whitespace within a blank. Each blank is worth one mark. |

A one mark table key uses
`{"headers":["Step","ACC"],"rows":[["1",null]],"answers":[["5"]]}`.
Only the headings, rows and editable cell are visible to the learner.
For labelling, use a diagram marked with the requested labels and verify that
its visible text and accessible description both preserve the exercise.

## Content blocks

`content.json` is a list of these objects:

| Type | Required fields |
| --- | --- |
| `heading` | `text`; optional `level` of 2 or 3 |
| `paragraph` | `text` |
| `definition` | `term`, `text` |
| `image`, `diagram` | registered static `slug` |
| `table` | `headers` list, `rows` list of equal-length lists |
| `code` | `code`, `language` |
| `worked_example` | `title`, `steps` list |
| `callout` | `variant` (`tip`, `warning`, `common_mistake`), `text` |
| `summary` | `items` list |
| `quick_check` | active `question_id` from this unit |
| `question_group` | active `question_ids` from this unit |
| `simulation` | `name`, `params` object (see below) |

Question block references cannot repeat within a unit. Imported blocks are
rendered as escaped text. Image and diagram blocks accept only a slug already
registered in `courses.templatetags.course_content.DIAGRAMS`. The importer
rejects file paths, raw SVG, HTML blocks, arbitrary JavaScript and unknown
simulation names. Add reviewed static diagrams through the codebase and
register them before importing a chapter.

| Simulation name | Supported parameters |
| --- | --- |
| `disk_defragmentation` | `{}` |
| `binary_converter` | `bits` from 2 to 16 (default 8), `value` from 0 to `2^bits - 1` (default 13 or the maximum if smaller) |
| `logic_gates` | `gate` from AND, OR, XOR, NAND, NOR, XNOR and NOT (default AND), `a` and `b` boolean inputs (default false) |
| `translator_flow` | `mode` from `compiler`, `interpreter` and `hybrid` (default `compiler`) |

Every native simulation below accepts `{}` to use its defaults. The same components are
available in the student simulation library.

The importer checks JSON structure, field types, model rules, references,
ordering, marks and conflicts. A teacher must still review content accuracy,
originality, source claims and answer keys before publishing the chapter.
