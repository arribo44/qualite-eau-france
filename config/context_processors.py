from config import __version__


def version(request):
    """Expose la version de l'application aux gabarits ({{ app_version }})."""
    return {"app_version": __version__}
