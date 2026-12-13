import math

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


@register.filter
def milliers(n):
    """1234567 -> « 1 234 567 » (espace fine insécable, usage français)."""
    if n is None:
        return "—"
    return f"{n:,}".replace(",", "\u202f")


@register.filter
def nombre(x, decimales=3):
    """Mesure à l'affichage français : 13.1 -> « 13,1 », 0.148 -> « 0,148 »,
    14.0 -> « 14 », 1234.5 -> « 1 234,5 » (au plus `decimales` décimales)."""
    if x is None or x == "":
        return ""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return x
    decimales = int(decimales)
    if 0 < abs(x) < 1:
        # Micropolluants : garder 3 chiffres significatifs (0,0012, pas 0,001).
        decimales = max(decimales, -math.floor(math.log10(abs(x))) + 2)
    texte = f"{x:,.{decimales}f}"
    if "." in texte:
        texte = texte.rstrip("0").rstrip(".")
    if texte in ("-0", ""):
        texte = "0"
    return texte.replace(",", "\u202f").replace(".", ",")


@register.filter
def pourcent(x):
    if x is None:
        return "—"
    return f"{x:.1f}".replace(".", ",") + "\u00a0%"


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
