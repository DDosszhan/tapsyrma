from django import template

from courses.simulations import simulation_context


register = template.Library()


@register.inclusion_tag("courses/simulations/_simulation.html")
def render_simulation(name, params, standalone=False, fallback=None):
    return {**simulation_context(name, params), "standalone": standalone, "fallback": fallback}
