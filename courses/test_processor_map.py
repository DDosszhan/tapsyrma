"""The chapter map uses the course UI while keeping processor access and marking rules."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Student
from .models import Course, Lesson, LessonProgress, ProcessorAttempt, ProcessorChapter, Section


class ProcessorMapTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = get_user_model().objects.create_user
        cls.teacher = user("owner", is_staff=True)
        cls.student = Student.objects.create(user=user("learner"), name="Test", grade=10,
                                             password_change_required=False)
        course = Course.objects.create(title="AS 9618", grade=10, subject="Computer Science",
                                       published=True, created_by=cls.teacher)
        section = Section.objects.create(course=course, position=4, title="Processor Fundamentals", published=True)
        cls.lessons = {}
        units = []
        for pos, kind, group in ((1, "learn", "4.1"), (2, "practice", "4.1"),
                                 (3, "mastery", "4.2"), (39, "assessment", "chapter")):
            title = f"Topic {pos}"
            key = f"u{pos}"
            previous = [units[-1]["meta"]["id"]] if units else []
            cls.lessons[pos] = Lesson.objects.create(section=section, position=pos, title=title, unit_id=key)
            units.append({
                "position": pos, "questions": [{"id": "task"}], "keys": ["private teaching cue"], "extras": [],
                "meta": {"id": key, "title": title, "type": kind, "section": group,
                         "marks": 1, "prerequisites": previous},
            })
        cls.chapter = ProcessorChapter.objects.create(section=section, revision=10, sha256="a" * 64,
                                                      payload={"units": units})
        cls.url = reverse("processor_overview", args=[cls.chapter.pk])

    def setUp(self):
        self.client.force_login(self.student.user)

    def test_new_learner_sees_only_the_first_link_and_zero_progress(self):
        page = self.client.get(self.url)
        self.assertTemplateUsed(page, "courses/base.html")
        self.assertContains(page, "unit-navigation.css")
        self.assertContains(page, "Chapter map")
        self.assertContains(page, "0 of 4 units completed")
        self.assertContains(page, "Start learning")
        self.assertContains(page, 'data-continue-unit="1"')
        self.assertContains(page, 'aria-disabled="true"', count=3)
        self.assertContains(page, 'title="Complete Unit 01 first"')
        self.assertContains(page, 'href="#unit-lock"', count=3)
        for name in ("analytics", "revision"):
            self.assertContains(page, reverse("processor_" + name, args=[self.chapter.pk]))
        for pos in (2, 3, 39):
            self.assertNotContains(page, reverse("processor_unit", args=[self.chapter.pk, pos]))
        self.assertNotContains(page, "private teaching cue")
        self.assertNotContains(page, "Private marking guides")
        self.assertFalse(LessonProgress.objects.exists())

    def test_resume_respects_progress_and_uses_the_assessment_lobby_before_revision(self):
        LessonProgress.objects.create(student=self.student, lesson=self.lessons[1], completed_at=timezone.now())
        LessonProgress.objects.create(student=self.student, lesson=self.lessons[2])
        page = self.client.get(self.url)
        self.assertContains(page, "Continue learning")
        self.assertContains(page, "1 of 4 units completed")
        self.assertContains(page, 'data-continue-unit="2"')
        self.assertContains(page, "Opened")
        self.assertNotContains(page, reverse("processor_unit", args=[self.chapter.pk, 3]))

        marks = {"part": {"score": 1}}
        ProcessorAttempt.objects.create(chapter=self.chapter, student=self.student, position=2, task="task",
                                        marks=marks, automatic_marks=marks, points=1)
        LessonProgress.objects.filter(lesson=self.lessons[2]).update(completed_at=timezone.now())
        LessonProgress.objects.create(student=self.student, lesson=self.lessons[3], completed_at=timezone.now())
        page = self.client.get(self.url)
        self.assertContains(page, 'data-continue-unit="39"')
        self.assertContains(page, "View assessment")
        self.assertNotContains(page, reverse("processor_form", args=[self.chapter.pk, 39, "A"]))
        LessonProgress.objects.create(student=self.student, lesson=self.lessons[39], completed_at=timezone.now())
        page = self.client.get(self.url)
        self.assertContains(page, "4 of 4 units completed")
        self.assertContains(page, "Review chapter")
        self.assertNotContains(page, "data-continue-unit")

    def test_teacher_preview_keeps_the_tools_and_all_preview_links(self):
        self.client.force_login(self.teacher)
        page = self.client.get(reverse("processor_teacher", args=[self.chapter.pk]))
        self.assertContains(page, "Private marking guides")
        self.assertContains(page, "Marking and access")
        self.assertNotContains(page, "data-continue-unit")
        for pos in self.lessons:
            self.assertContains(page, reverse("processor_preview", args=[self.chapter.pk, pos]))
