from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("courses", "0013_portable_chapter_source")]

    operations = [
        migrations.AddField(
            model_name="lessonprogress",
            name="last_opened_at",
            field=models.DateTimeField("Last opened", null=True, editable=False),
        ),
        migrations.AddField(
            model_name="portablechaptersource",
            name="approved_paper_ids",
            field=models.JSONField(blank=True, default=list, editable=False),
        ),
    ]
