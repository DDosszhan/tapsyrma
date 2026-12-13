"""Version course assets so cached scripts stay compatible with their templates."""

from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static


register = template.Library()


@register.simple_tag
@lru_cache(maxsize=32)
def course_asset(path):
    url = static(path)
    source = finders.find(path)
    if source is None:
        return url
    version = sha256(Path(source).read_bytes()).hexdigest()[:16]
    return f"{url}?v={version}"
