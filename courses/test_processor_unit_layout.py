"""Learner unit navigation should reflect submissions, without changing any work."""
import os
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Student
from .models import Course, LessonProgress, ProcessorAttempt, ProcessorDraft, Section
from .processor.importer import install, read_package


FIXTURE = os.environ.get("TAPSYRMA_PROCESSOR_FIXTURE")


@skipUnless(FIXTURE, "Supply the reviewed Processor Fundamentals archive")
class ProcessorUnitLayoutTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        create = get_user_model().objects.create_user
        cls.owner = create("owner", is_staff=True)
        cls.student = Student.objects.create(user=create("learner"), name="Test", grade=10,
                                             password_change_required=False)
        course = Course.objects.create(title="AS 9618", grade=10, subject="Computer Science",
                                       created_by=cls.owner, published=True)
        cls.chapter, _ = install(course.pk, *read_package(FIXTURE), apply=True)
        Section.objects.filter(pk=cls.chapter.section_id).update(published=True)

    def test_learn_navigation_counts_only_confirmed_submissions(self):
        self.client.force_login(self.student.user)
        url = reverse("processor_unit", args=[self.chapter.pk, 1])
        page = self.client.get(url)
        self.assertContains(page, 'class="unit-header"')
        self.assertContains(page, 'class="unit-emblem"')
        self.assertContains(page, 'href="#unit-theory"')
        self.assertContains(page, 'href="#pf-labs"')
        self.assertContains(page, "0 of 3 submitted")
        first, second, _ = self.chapter.unit(1)["questions"]
        scope = {"student": self.student, "chapter": self.chapter, "position": 1}
        ProcessorDraft.objects.create(**scope, task=second["id"], version=1)
        ProcessorAttempt.objects.create(**scope, task=first["id"], marks={}, automatic_marks={}, points=1)
        page = self.client.get(url)
        self.assertContains(page, "1 of 3 submitted")
        self.assertContains(page, 'data-state="submitted"', count=1)
        self.assertContains(page, 'aria-label="Question 1 · Submitted"')
        self.assertFalse(LessonProgress.objects.filter(completed_at__isnull=False).exists())
        self.assertEqual(ProcessorDraft.objects.get().version, 1)

    def test_mastery_still_uses_one_form_and_no_per_task_status(self):
        self.client.force_login(self.student.user)
        LessonProgress.objects.create(student=self.student, completed_at=timezone.now(),
                                      lesson=self.chapter.section.lessons.get(position=12))
        self.client.post(reverse("processor_start_mastery", args=[self.chapter.pk, 13]))
        page = self.client.get(reverse("processor_unit", args=[self.chapter.pk, 13]))
        self.assertContains(page, 'href="#unit-mastery"')
        self.assertContains(page, 'data-pf-work=""', count=1)
        self.assertContains(page, 'data-wire="submit"', count=1)
        self.assertNotContains(page, 'href="' + reverse("processor_overview", args=[self.chapter.pk]) + '"')
        self.assertNotContains(page, 'aria-label="Questions submitted"')
        self.assertNotContains(page, 'data-state="submitted"')
        self.assertFalse(ProcessorAttempt.objects.exists())

    def test_teacher_preview_has_no_submission_controls(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("processor_preview", args=[self.chapter.pk, 2]))
        self.assertContains(page, 'href="#unit-practice"')
        self.assertContains(page, "Teacher preview · read only")
        self.assertNotContains(page, "processor-sessions")
        self.assertNotContains(page, 'data-wire="submit"')
        self.assertNotContains(page, 'aria-label="Questions submitted"')
