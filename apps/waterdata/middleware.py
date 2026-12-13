import logging

from django.http import HttpResponse
from django.template.loader import render_to_string

from .duckdb_conn import DatabaseUnavailable

logger = logging.getLogger(__name__)

_MESSAGE = (
    "<!DOCTYPE html><html lang=\"fr\"><head><meta charset=\"utf-8\">"
    "<title>Service momentanément indisponible</title></head><body>"
    "<h1>Service momentanément indisponible</h1>"
    "<p>Les données sont en cours de mise à jour. Merci de réessayer dans quelques minutes.</p>"
    "</body></html>"
)


class DuckDBUnavailableMiddleware:
    """Transforme une base DuckDB verrouillée en réponse 503 propre au lieu
    d'une erreur 500 (et d'une trace complète en mode debug)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, DatabaseUnavailable):
            logger.warning("Base DuckDB indisponible : %s", exception)
            try:
                contenu = render_to_string("503.html")
            except Exception:  # la page d'attente ne doit jamais elle-même planter
                logger.exception("Gabarit 503 indisponible")
                contenu = _MESSAGE
            response = HttpResponse(contenu, status=503)
            response["Retry-After"] = "120"
            return response
        return None
