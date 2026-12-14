from courses.igcse_software import read_igcse_software
from courses.management.portable_import import PortableDraftCommand


class Command(PortableDraftCommand):
    help = "Validate or install IGCSE 0478 Chapter 4 Software as a private Grade 9 draft."
    reader = staticmethod(read_igcse_software)
    summary = "41 objectives, 29 SVG diagrams, 4 simulation specifications and 87 used references."
