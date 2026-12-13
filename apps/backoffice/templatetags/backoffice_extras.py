from django import template

register = template.Library()


@register.filter
def get_item(d, key):
    return d.get(key, "")


@register.filter
def taille(n):
    """Taille lisible en Mo / Go."""
    if not n:
        return ""
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} Go".replace(".", ",")
    return f"{n / 1024 ** 2:.0f} Mo"


@register.simple_tag(takes_context=True)
def query_transform(context, **kwargs):
    """Build the current GET querystring with `kwargs` merged in/removed.

    Passing a value of None drops that key. Used to build sort/pagination
    links that keep the active column filters.
    """
    request = context["request"]
    updated = request.GET.copy()
    for key, value in kwargs.items():
        if value is None:
            updated.pop(key, None)
        else:
            updated[key] = value
    return updated.urlencode()
