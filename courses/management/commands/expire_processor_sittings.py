import time

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections
from django.utils import timezone

from courses.processor.models import ProcessorDraft
from courses.processor.work import expire


class Command(BaseCommand):
    help = "Submit timed Processor Fundamentals drafts whose server deadline passed, including offline learners."

    def add_arguments(self, parser):
        parser.add_argument("--watch", action="store_true", help="Keep checking deadlines in the background.")
        parser.add_argument("--interval", type=int, default=5, help="Seconds between checks in watch mode.")

    def sweep(self):
        # Fetch only due papers. Each learner is rechecked and locked inside expire,
        # the same transaction used by a late save or a teacher visiting the page.
        drafts = ProcessorDraft.objects.filter(
            position=39, deadline_at__lte=timezone.now(), chapter__active=True,
        ).select_related("student").only("student", "chapter_id", "deadline_at").order_by("deadline_at", "pk")
        chapters = {}
        failures = 0
        for draft in drafts.iterator(chunk_size=50):
            try:
                if draft.chapter_id not in chapters:
                    chapters[draft.chapter_id] = draft.chapter
                expire(chapters[draft.chapter_id], draft.student)
            except Exception as exc:
                # A malformed paper cannot keep the other students' windows open.
                # Never log the submission, learner or exception contents.
                failures += 1
                self.stderr.write(f"Deadline check for draft {draft.pk} failed ({type(exc).__name__}).")
        return failures

    def handle(self, *args, **options):
        if options["interval"] < 1:
            raise CommandError("Use an interval of at least one second.")
        if not options["watch"]:
            if self.sweep():
                raise CommandError("Some expired papers could not be submitted.")
            return
        while True:
            close_old_connections()
            try:
                self.sweep()
            except DatabaseError as exc:
                self.stderr.write(f"Retrying processor deadlines after {type(exc).__name__}.")
            time.sleep(options["interval"])
