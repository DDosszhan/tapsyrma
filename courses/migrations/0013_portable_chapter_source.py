from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("courses", "0012_adaptive_review"),
        ("exams", "0017_exam_reference_text_exam_student_instructions"),
    ]

    operations = [
        migrations.AddField(
            model_name="section",
            name="assessment",
            field=models.ForeignKey(
                blank=True, editable=False, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name="course_chapters", to="exams.exam",
            ),
        ),
        migrations.CreateModel(
            name="PortableChapterSource",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("sha256", models.CharField(max_length=64)),
                ("metadata", models.JSONField(default=dict)),
                ("section", models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE, related_name="portable_source", to="courses.section",
                )),
            ],
        ),
    ]
