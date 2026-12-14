from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import TemplateView

from .services_reportes import obtener_datos_dashboard_ejecutivo


class HomeView(LoginRequiredMixin, TemplateView):
    """Dashboard Ejecutivo consolidado por rol RBAC (Sprint 6)."""

    template_name = "core/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(obtener_datos_dashboard_ejecutivo(self.request.user))
        return ctx
