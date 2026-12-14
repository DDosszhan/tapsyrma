from courses.management.portable_import import PortableDraftCommand
from courses.portable_chapter import read_portable_archive


class Command(PortableDraftCommand):
    help = "Validate or install the reviewed System Software ZIP as a new chapter and separate draft assessment."
    reader = staticmethod(read_portable_archive)
    summary = "29 objectives; 22 SVG diagrams; 6 simulation specifications; 14 teacher-only original references."
