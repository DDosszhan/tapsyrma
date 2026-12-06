# Preparing another course chapter

Put a reviewed package in `courses/content/<package-name>/`. The package name
uses lowercase letters, digits, `_` or `-`. The importer targets an **existing**
course by ID. It checks the course grade and subject; the title in a lesson's
`course` metadata is only descriptive.

```text
courses/content/data_transmission/
  chapter.json
  01-introduction/
    lesson.json
    content.txt
  02-serial-parallel/
    lesson.json
    content.txt
```

`chapter.json` defines the course and chapter hierarchy:

```json
{
  "course": {"grade": 9, "subject": "Computer Science"},
  "chapter": {
    "title": "2. Data Transmission",
    "position": 2,
    "description": "How data travels between devices"
  },
  "topics": [
    {"title": "2.1 Types of transmission", "position": 1, "description": ""},
    {"title": "2.2 Error detection", "position": 2, "description": ""}
  ]
}
```

Use `"topics": []` for a chapter with lessons directly inside it. Each
`lesson.json` follows the existing [IGCSE Hardware](hardware/01_01-cpu-foundations/lesson.json)
or [AS Hardware](as_hardware/01-input-output-storage/lesson.json) example:

- `course.grade` and `course.subject` match `chapter.json`.
- `section.title` and `section.position` identify either the chapter or a topic.
- `lesson.title` is nonempty. `lesson.position` counts across the whole package,
  starting at 1 with no gaps. The importer assigns positions within each topic.
  Optional `duration_minutes` and `language` metadata are not displayed by the
  current Lesson model.
- `questions` contain sequential `position` values and all fields shown in the
  examples. Use JSON integers for `position`, `points`, and `correct_option`
  (or `null` for an inapplicable `correct_option`), and `true` or `false` for
  `active`. Text fields use strings, including empty strings for unused fields.
  If `student_guidance` is provided, include one line per marking criterion.
- `content.txt` uses the limited lesson format: `##`/`###` headings, paragraphs,
  `Tip:`, and `[diagram:slug]` in its own block with a blank line before and
  after it when adjacent to other content. Review all text and answer keys.

For each diagram, add `{"slug": "...", "file": "images/<slug>.svg", "alt": "..."}`
to the lesson's `images` list, use its marker exactly once in `content.txt`,
and place the reviewed SVG in `courses/static/courses/diagrams/`. Register the
same slug, alt text, and static path in `courses/templatetags/course_content.py`.
The importer checks the registration and file. It does not copy arbitrary SVGs
from a ZIP into the public static directory.

## Import workflow

```powershell
python manage.py import_course_chapter --course-id 1 --package data_transmission
python manage.py import_course_chapter --course-id 1 --package data_transmission --apply
```

The first command validates the package and previews additions without writing.
`--apply` creates the chapter as a draft and adds its topics, lessons, and questions in one transaction,
even when the course is published. Repeating the command skips
identical content; a conflicting title, position, lesson text, or answer key
stops the import without overwriting student history.

Open the chapter in the admin, preview its materials, and select **Chapter
published** when ready. Its topics and lessons follow the chapter status. For
an existing chapter that is already visible to students, pass `--allow-live`
with `--apply` to add materials immediately. A repeat import without additions
keeps the chapter's publication status and needs no extra flag.

The old `import_hardware_lessons` and `import_as_hardware_lessons` commands
remain for their existing chapters. `data_representation` is a legacy text-only
package; its questions are stored in the database and cannot be reconstructed
from those TXT files alone.
