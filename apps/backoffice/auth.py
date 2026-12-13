"""Connexion back office avec limitation des tentatives (anti force brute),
sans dépendance externe : compteur d'échecs en cache par couple
(adresse IP, identifiant) et par adresse IP seule."""

import hashlib

from django.conf import settings
from django.contrib.auth import views as auth_views
from django.core.cache import cache

LOCKOUT_MESSAGE = "Trop de tentatives de connexion. Réessayez dans quelques minutes."


def _client_ip(request):
    # REMOTE_ADDR uniquement : X-Forwarded-For est falsifiable par le client.
    # Derrière un proxy, configurer celui-ci pour fixer REMOTE_ADDR.
    return request.META.get("REMOTE_ADDR", "")


def _keys(request, username):
    ip = _client_ip(request)
    user_hash = hashlib.sha256((username or "").lower().encode()).hexdigest()[:16]
    return [f"login-fail:ip-user:{ip}:{user_hash}", f"login-fail:ip:{ip}"]


def _limits():
    max_attempts = getattr(settings, "LOGIN_MAX_ATTEMPTS", 5)
    # La limite par IP seule est plus large (plusieurs comptes derrière une
    # même IP), mais bloque le balayage d'identifiants.
    return [max_attempts, max_attempts * 4]


def is_locked(request, username):
    return any((cache.get(k) or 0) >= limit for k, limit in zip(_keys(request, username), _limits()))


def register_failure(request, username):
    timeout = getattr(settings, "LOGIN_LOCKOUT_SECONDS", 900)
    for key in _keys(request, username):
        if cache.add(key, 1, timeout):
            continue
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, timeout)


def reset_failures(request, username):
    cache.delete(_keys(request, username)[0])


class ThrottledLoginView(auth_views.LoginView):
    # Pas de redirect_authenticated_user : un compte connecté mais non staff
    # serait renvoyé en boucle entre le back office et cette page.

    def post(self, request, *args, **kwargs):
        username = request.POST.get("username", "")
        if is_locked(request, username):
            # Formulaire non lié : surtout ne pas valider (ce qui appellerait
            # authenticate() et annulerait le blocage).
            form = self.get_form_class()(request)
            return self.render_to_response(
                self.get_context_data(form=form, lockout_message=LOCKOUT_MESSAGE), status=429
            )
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        register_failure(self.request, self.request.POST.get("username", ""))
        return super().form_invalid(form)

    def form_valid(self, form):
        reset_failures(self.request, form.get_user().get_username())
        return super().form_valid(form)
