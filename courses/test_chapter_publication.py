from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exams.models import Student

from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section


class ChapterPublicationTests(TestCase):
    def assert_catalog_progress(self, *, sections, lessons, opened, completed):
        home = self.client.get(reverse("enter"))
        self.assertEqual(home.status_code, 200)
        home_course = home.context["courses"][0]
        self.assertEqual((home_course.lesson_count, home_course.opened_count), (lessons, opened))

        catalog = self.client.get(reverse("course_list"))
        self.assertEqual(catalog.status_code, 200)
        course = catalog.context["courses"][0]
        self.assertEqual(
            (course.section_count, course.lesson_count, course.opened_count, course.completed_count),
            (sections, lessons, opened, completed),
        )

    def test_draft_chapter_visibility_and_student_history_across_publication(self):
        users = get_user_model().objects
        teacher = users.create_user("teacher@example.invalid")
        student_user = users.create_user("student@example.invalid")
        student = Student.objects.create(
            user=student_user, name="Test student", grade=9, password_change_required=False,
        )
        self.client.force_login(student_user)
        course = Course.objects.create(
            title="Computing", subject="Computer Science", grade=9, published=True, created_by=teacher,
        )
        live = Section.objects.create(course=course, position=1, title="Data Representation", published=True)
        Lesson.objects.create(section=live, title="Binary numbers")
        chapter = Section.objects.create(course=course, position=2, title="Data Transmission")
        direct = Lesson.objects.create(section=chapter, title="Introduction to transmission")
        topic = Section.objects.create(course=course, parent=chapter, title="Error detection")
        lesson = Lesson.objects.create(section=topic, title="Parity bits")
        question = LessonQuestion.objects.create(
            lesson=lesson, kind=LessonQuestion.Kind.SHORT, prompt="How many bits are added?", accepted_answers="1",
        )

        course_url = reverse("course_detail", args=[course.pk])
        chapter_url = reverse("section_detail", args=[course.pk, chapter.pk])
        topic_url = reverse("section_detail", args=[course.pk, topic.pk])
        direct_url = reverse("lesson_detail", args=[course.pk, chapter.pk, direct.pk])
        lesson_args = [course.pk, topic.pk, lesson.pk]
        lesson_url = reverse("lesson_detail", args=lesson_args)
        answer_url = reverse("lesson_answer", args=[*lesson_args, question.pk])
        submission = {"answer": "1", "revision": question.revision}

        self.assert_catalog_progress(sections=1, lessons=1, opened=0, completed=0)
        overview = self.client.get(course_url)
        self.assertContains(overview, live.title)
        self.assertNotContains(overview, chapter.title)
        for url in (chapter_url, topic_url, direct_url, lesson_url):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(answer_url, submission).status_code, 404)
        self.assertFalse(LessonProgress.objects.filter(student=student).exists())
        self.assertFalse(LessonAnswer.objects.filter(student=student).exists())

        chapter.published = True
        chapter.save(update_fields=["published"])
        self.assertContains(self.client.get(course_url), chapter.title)
        self.assertContains(self.client.get(chapter_url), topic.title)
        self.assertContains(self.client.get(topic_url), lesson.title)
        self.assertContains(self.client.get(direct_url), direct.title)
        self.assertContains(self.client.get(lesson_url), question.prompt)
        self.assertEqual(self.client.post(answer_url, submission).status_code, 302)
        answer = LessonAnswer.objects.get(student=student, question=question)
        self.assertEqual(answer.score, 1)
        progress = LessonProgress.objects.get(student=student, lesson=lesson)
        self.assertIsNotNone(progress.completed_at)
        self.assert_catalog_progress(sections=2, lessons=3, opened=2, completed=1)

        chapter.published = False
        chapter.save(update_fields=["published"])
        self.assertNotContains(self.client.get(course_url), chapter.title)
        self.assert_catalog_progress(sections=1, lessons=1, opened=0, completed=0)
        self.assertEqual(self.client.get(lesson_url).status_code, 404)
        self.assertEqual(
            self.client.post(answer_url, {**submission, "previous_answer_id": answer.pk}).status_code, 404,
        )
        explain_url = reverse("lesson_explain", args=[*lesson_args, question.pk, answer.pk])
        self.assertEqual(self.client.post(explain_url).status_code, 404)
        self.assertEqual(LessonAnswer.objects.filter(student=student, question=question).count(), 1)

        chapter.published = True
        chapter.save(update_fields=["published"])
        self.assertContains(self.client.get(lesson_url), "Your answer:")
        self.assert_catalog_progress(sections=2, lessons=3, opened=2, completed=1)
        saved_progress = LessonProgress.objects.get(student=student, lesson=lesson)
        self.assertEqual(
            (saved_progress.pk, saved_progress.opened_at, saved_progress.completed_at),
            (progress.pk, progress.opened_at, progress.completed_at),
        )
        self.assertEqual(LessonAnswer.objects.get(student=student, question=question).pk, answer.pk)
