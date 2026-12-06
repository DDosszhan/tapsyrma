from django.db import migrations, models


def publish_existing_chapters(apps, schema_editor):
    Section = apps.get_model("courses", "Section")
    Section.objects.using(schema_editor.connection.alias).filter(parent__isnull=True).update(published=True)


class Migration(migrations.Migration):
    dependencies = [("courses", "0007_remove_course_course_grade_9_or_10_and_more")]

    operations = [
        migrations.AddField(
            model_name="section",
            name="published",
            field=models.BooleanField(
                "Chapter published", default=False,
                help_text="Topics and lessons inherit publication from their chapter.",
            ),
        ),
        migrations.RunPython(publish_existing_chapters, migrations.RunPython.noop),
    ]
