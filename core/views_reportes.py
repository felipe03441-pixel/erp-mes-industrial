import datetime as dt
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views import View
from django.views.generic import ListView, TemplateView

from .mixins import RoleRequiredMixin
from .models import AuditLog, OrdenProduccion, Usuario
from .services import registrar_auditoria
from .services_reportes import (
    generar_calendario_entregas_ics,
    generar_excel_informe_semanal,
    generar_recordatorio_ics,
    obtener_datos_informe_semanal,
)

ROLES_REPORTES = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)
ROLES_AUDITORIA = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
)


def _parsear_rango_semanal(request) -> tuple[dt.date, dt.date, bool]:
    hoy = timezone.localdate()
    lunes = hoy - dt.timedelta(days=hoy.weekday())
    domingo = lunes + dt.timedelta(days=6)

    def _parse(val: str, default: dt.date) -> dt.date:
        try:
            return dt.date.fromisoformat((val or "").strip())
        except ValueError:
            return default

    f_ini = _parse(request.GET.get("fecha_inicio", ""), lunes)
    f_fin = _parse(request.GET.get("fecha_fin", ""), domingo)
    if f_fin < f_ini:
        f_ini, f_fin = f_fin, f_ini
    incluir_activas = request.GET.get("incluir_activas", "1") != "0"
    return f_ini, f_fin, incluir_activas


class InformeSemanalView(RoleRequiredMixin, TemplateView):
    template_name = "core/reportes/informe_semanal.html"
    allowed_roles = ROLES_REPORTES

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        f_ini, f_fin, incluir_activas = _parsear_rango_semanal(self.request)
        user = self.request.user
        puede_ver_finanzas = user.is_superuser or user.rol in ROLES_AUDITORIA

        datos = obtener_datos_informe_semanal(
            fecha_inicio=f_ini,
            fecha_fin=f_fin,
            incluir_activas=incluir_activas,
        )
        ctx.update(
            {
                "datos": datos,
                "fecha_inicio_str": f_ini.isoformat(),
                "fecha_fin_str": f_fin.isoformat(),
                "incluir_activas": incluir_activas,
                "puede_ver_finanzas": puede_ver_finanzas,
            }
        )
        return ctx


class ExportarInformeSemanalExcelView(RoleRequiredMixin, View):
    allowed_roles = ROLES_REPORTES

    def get(self, request):
        f_ini, f_fin, incluir_activas = _parsear_rango_semanal(request)
        puede_ver_finanzas = request.user.is_superuser or request.user.rol in ROLES_AUDITORIA

        datos = obtener_datos_informe_semanal(
            fecha_inicio=f_ini,
            fecha_fin=f_fin,
            incluir_activas=incluir_activas,
        )
        xlsx_bytes = generar_excel_informe_semanal(datos, incluir_finanzas=puede_ver_finanzas)

        registrar_auditoria(
            usuario=request.user,
            modulo="REPORTES",
            accion="EXPORTAR_EXCEL_SEMANAL",
            entidad="InformeSemanal",
            objeto_id=f"{f_ini}_{f_fin}",
            detalle={"ordenes": len(datos["ordenes_resumen"]), "finanzas": puede_ver_finanzas},
        )

        filename = f"Informe_Semanal_ERP_{f_ini.isoformat()}_a_{f_fin.isoformat()}.xlsx"
        resp = HttpResponse(
            xlsx_bytes,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp


class ExportarOrdenICSView(RoleRequiredMixin, View):
    allowed_roles = ROLES_REPORTES

    def get(self, request, pk):
        orden = get_object_or_404(
            OrdenProduccion.objects.select_related("cliente", "destino", "cotizacion"),
            pk=pk,
        )
        ics_str = generar_recordatorio_ics(orden)
        filename = f"Entrega_{orden.codigo_op}_{orden.fecha_compromiso_entrega.strftime('%Y%m%d')}.ics"
        resp = HttpResponse(ics_str.encode("utf-8"), content_type="text/calendar; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp


class ExportarCalendarioActivoICSView(RoleRequiredMixin, View):
    allowed_roles = ROLES_REPORTES

    def get(self, request):
        ordenes = (
            OrdenProduccion.objects.exclude(
                estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA]
            )
            .select_related("cliente", "destino", "cotizacion")
            .order_by("fecha_compromiso_entrega")
        )
        ics_str = generar_calendario_entregas_ics(ordenes)
        hoy = timezone.localdate().strftime("%Y%m%d")
        resp = HttpResponse(ics_str.encode("utf-8"), content_type="text/calendar; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="Calendario_Entregas_ERP_{hoy}.ics"'
        return resp


class AuditLogListView(RoleRequiredMixin, ListView):
    model = AuditLog
    template_name = "core/reportes/auditoria_list.html"
    context_object_name = "logs"
    allowed_roles = ROLES_AUDITORIA

    def get_queryset(self):
        qs = AuditLog.objects.select_related("usuario").order_by("-fecha_hora")
        mod = self.request.GET.get("modulo", "").strip()
        if mod:
            qs = qs.filter(modulo=mod)
        return qs[:200]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["modulos"] = (
            AuditLog.objects.values_list("modulo", flat=True).distinct().order_by("modulo")
        )
        ctx["modulo_sel"] = self.request.GET.get("modulo", "").strip()
        return ctx
