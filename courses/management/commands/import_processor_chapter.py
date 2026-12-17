from zipfile import BadZipFile

from django.core.management.base import BaseCommand, CommandError

from courses.processor.importer import install, read_package


class Command(BaseCommand):
    help = "Validate Processor Fundamentals and stage a private draft. Defaults to a transaction rolled back."

    def add_arguments(self, parser):
        parser.add_argument("--course-id", required=True, type=int)
        parser.add_argument("--archive", required=True)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        try:
            data, payload = read_package(options["archive"])
        except (OSError, KeyError, ValueError, BadZipFile, RuntimeError) as exc:
            raise CommandError("Unreadable or incomplete private package.") from exc
        chapter, created = install(options["course_id"], data, payload, apply=options["apply"])
        status = ("Draft created" if created else "Unchanged") if options["apply"] else "Dry run passed"
        self.stdout.write(f"{status}. Revision {chapter.revision}. 39 units, 177 groups, 492 marks. "
                          "Separate retake 11 groups / 45 marks. 68 ungraded extras, 56 diagrams, 8 labs.")
        if options["apply"]:
            self.stdout.write(f"Teacher preview /courses/processor/{chapter.pk}/teacher/")
