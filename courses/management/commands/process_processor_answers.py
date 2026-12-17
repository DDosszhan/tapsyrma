import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from courses.processor.mark_jobs import claim_job, process_job, retry_after_error


class Command(BaseCommand):
    help = "Grade newly submitted open parts in Processor Fundamentals."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Drain currently ready jobs and exit.")

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            job = claim_job()
            if not job:
                if options["once"]:
                    return
                time.sleep(2)
                continue
            try:
                process_job(job)
            except Exception as exc:
                self.stderr.write(f"Processor marking job {job.pk} failed ({type(exc).__name__}).")
                retry_after_error(job)
