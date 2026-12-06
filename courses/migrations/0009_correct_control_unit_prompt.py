from django.db import migrations


OLD_PROMPT = "Write the three-letter abbreviation for the control unit."
CORRECTED_PROMPT = "Write the abbreviation for the control unit."


def correct_control_unit_prompt(apps, schema_editor):
    LessonQuestion = apps.get_model("courses", "LessonQuestion")
    # This is a wording correction only. Historical answers still use the same key.
    LessonQuestion.objects.using(schema_editor.connection.alias).filter(
        lesson__section__course__grade=9,
        lesson__section__course__subject__iexact="Computer Science",
        lesson__section__title="3.1 Computer architecture",
        lesson__title="Inside the CPU: ALU, CU and Von Neumann Architecture",
        kind="short", position=3, accepted_answers="CU", prompt=OLD_PROMPT,
    ).update(prompt=CORRECTED_PROMPT)


class Migration(migrations.Migration):
    dependencies = [("courses", "0008_section_published")]

    operations = [migrations.RunPython(correct_control_unit_prompt, migrations.RunPython.noop)]
