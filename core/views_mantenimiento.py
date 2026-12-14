from decimal import Decimal
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, TemplateView, UpdateView

from .forms_mantenimiento import CambiarEstadoMantenimientoForm, OrdenMantenimientoForm
from .mixins import RoleRequiredMixin
from .models import Maquina, OrdenMantenimiento, Usuario
from .services_mantenimiento import (
    actualizar_orden_mantenimiento,
    crear_orden_mantenimiento,
    obtener_alertas_mantenimiento,
    obtener_hoja_vida_maquina,
    obtener_resumen_hoja_vida_parque,
)

# RBAC Módulo Mantenimiento: Almacenista DENEGADO (403); Gerencia solo lectura; Admin y Supervisor CRUD
ROLES_VER_MANTENIMIENTO = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.GERENCIA_COMERCIAL,
)
ROLES_EDITAR_MANTENIMIENTO = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)


class MantenimientoListView(RoleRequiredMixin, ListView):
    model = OrdenMantenimiento
    template_name = "core/mantenimiento/mantenimiento_list.html"
    context_object_name = "ordenes"
    allowed_roles = ROLES_VER_MANTENIMIENTO

    def get_queryset(self):
        qs = OrdenMantenimiento.objects.select_related("maquina", "registrado_por")
        maq_id = self.request.GET.get("maquina", "").strip()
        tipo = self.request.GET.get("tipo", "").strip()
        est = self.request.GET.get("estado", "").strip()
        if maq_id.isdigit():
            qs = qs.filter(maquina_id=int(maq_id))
        if tipo:
            qs = qs.filter(tipo=tipo)
        if est:
            qs = qs.filter(estado=est)
        return qs.order_by("-fecha_programada", "-id")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        alertas = obtener_alertas_mantenimiento(dias_anticipacion=7)
        validas = OrdenMantenimiento.objects.exclude(estado=OrdenMantenimiento.Estado.CANCELADO)
        agg = validas.aggregate(
            costo_total=Sum("costo_intervencion"),
            horas_total=Sum("horas_parada"),
        )
        ctx.update(
            {
                "maquinas": Maquina.objects.all().order_by("codigo_maquina"),
                "tipos": OrdenMantenimiento.Tipo.choices,
                "estados": OrdenMantenimiento.Estado.choices,
                "maq_sel": self.request.GET.get("maquina", "").strip(),
                "tipo_sel": self.request.GET.get("tipo", "").strip(),
                "estado_sel": self.request.GET.get("estado", "").strip(),
                "alertas": alertas,
                "costo_acumulado_parque": agg["costo_total"] or Decimal("0.00"),
                "horas_parada_parque": agg["horas_total"] or Decimal("0.00"),
                "puede_editar": user.is_superuser or user.rol in ROLES_EDITAR_MANTENIMIENTO,
            }
        )
        return ctx


class MantenimientoCreateView(RoleRequiredMixin, CreateView):
    model = OrdenMantenimiento
    form_class = OrdenMantenimientoForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:mantenimiento_list")
    allowed_roles = ROLES_EDITAR_MANTENIMIENTO

    def get_initial(self):
        initial = super().get_initial()
        maq_id = self.request.GET.get("maquina", "").strip()
        if maq_id.isdigit():
            initial["maquina"] = int(maq_id)
        return initial

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "titulo": "Nueva Orden de Mantenimiento (Preventivo / Correctivo)",
                "url_volver": reverse("core:mantenimiento_list"),
            }
        )
        return ctx

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            ot = crear_orden_mantenimiento(
                codigo_ot=cd["codigo_ot"],
                maquina=cd["maquina"],
                tipo=cd["tipo"],
                fecha_programada=cd["fecha_programada"],
                fecha_ejecucion=cd.get("fecha_ejecucion"),
                descripcion_trabajos=cd["descripcion_trabajos"],
                repuestos_utilizados=cd.get("repuestos_utilizados", ""),
                costo_intervencion=cd.get("costo_intervencion", Decimal("0.00")),
                responsable_tecnico=cd["responsable_tecnico"],
                horas_parada=cd.get("horas_parada", Decimal("0.00")),
                estado=cd["estado"],
                registrado_por=self.request.user,
            )
            messages.success(
                self.request,
                f"OT '{ot.codigo_ot}' registrada para {ot.maquina.codigo_maquina} (Estado máquina: {ot.maquina.get_estado_operativo_display()}).",
            )
            return redirect(self.success_url)
        except ValidationError as exc:
            for msg in exc.messages:
                form.add_error(None, msg)
            return self.form_invalid(form)


class MantenimientoUpdateView(RoleRequiredMixin, UpdateView):
    model = OrdenMantenimiento
    form_class = OrdenMantenimientoForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:mantenimiento_list")
    allowed_roles = ROLES_EDITAR_MANTENIMIENTO

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "titulo": f"Editar Orden de Mantenimiento — {self.object.codigo_ot}",
                "url_volver": reverse("core:mantenimiento_list"),
            }
        )
        return ctx

    def form_valid(self, form):
        cd = form.cleaned_data
        ot = self.get_object()
        ot.codigo_ot = cd["codigo_ot"]
        ot.maquina = cd["maquina"]
        ot.tipo = cd["tipo"]
        ot.fecha_programada = cd["fecha_programada"]
        try:
            actualizar_orden_mantenimiento(
                ot=ot,
                usuario=self.request.user,
                estado=cd["estado"],
                fecha_ejecucion=cd.get("fecha_ejecucion"),
                costo_intervencion=cd.get("costo_intervencion"),
                horas_parada=cd.get("horas_parada"),
                repuestos_utilizados=cd.get("repuestos_utilizados"),
                descripcion_trabajos=cd.get("descripcion_trabajos"),
                responsable_tecnico=cd.get("responsable_tecnico"),
            )
            messages.success(
                self.request,
                f"OT '{ot.codigo_ot}' actualizada (Estado máquina: {ot.maquina.get_estado_operativo_display()}).",
            )
            return redirect(self.success_url)
        except ValidationError as exc:
            for msg in exc.messages:
                form.add_error(None, msg)
            return self.form_invalid(form)


class MantenimientoCambiarEstadoView(RoleRequiredMixin, View):
    allowed_roles = ROLES_EDITAR_MANTENIMIENTO

    def post(self, request, pk):
        ot = get_object_or_404(OrdenMantenimiento.objects.select_related("maquina"), pk=pk)
        form = CambiarEstadoMantenimientoForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                actualizar_orden_mantenimiento(
                    ot=ot,
                    usuario=request.user,
                    estado=cd["estado"],
                    fecha_ejecucion=cd.get("fecha_ejecucion"),
                    costo_intervencion=cd.get("costo_intervencion"),
                    horas_parada=cd.get("horas_parada"),
                )
                messages.success(
                    request,
                    f"OT '{ot.codigo_ot}' pasó a '{ot.get_estado_display()}'. "
                    f"Estado actual de {ot.maquina.codigo_maquina}: {ot.maquina.get_estado_operativo_display()}.",
                )
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        else:
            messages.error(request, "Estado de mantenimiento inválido.")
        return redirect(request.POST.get("next") or "core:mantenimiento_list")


class HojaVidaParqueListView(RoleRequiredMixin, TemplateView):
    template_name = "core/mantenimiento/hoja_vida_list.html"
    allowed_roles = ROLES_VER_MANTENIMIENTO

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        filas = obtener_resumen_hoja_vida_parque()
        user = self.request.user
        ctx.update(
            {
                "filas_parque": filas,
                "total_maquinas": len(filas),
                "total_en_mantenimiento": sum(
                    1 for f in filas if f["maquina"].estado_operativo == Maquina.EstadoOperativo.EN_MANTENIMIENTO
                ),
                "costo_total_parque": sum((f["costo_acumulado"] for f in filas), Decimal("0.00")),
                "horas_parada_total": sum((f["horas_parada_acumuladas"] for f in filas), Decimal("0.00")),
                "puede_editar": user.is_superuser or user.rol in ROLES_EDITAR_MANTENIMIENTO,
            }
        )
        return ctx


class HojaVidaMaquinaDetailView(RoleRequiredMixin, DetailView):
    model = Maquina
    template_name = "core/mantenimiento/hoja_vida_detail.html"
    context_object_name = "maquina"
    allowed_roles = ROLES_VER_MANTENIMIENTO

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(obtener_hoja_vida_maquina(self.object))
        ctx["puede_editar"] = user.is_superuser or user.rol in ROLES_EDITAR_MANTENIMIENTO
        ctx["estados_ot"] = OrdenMantenimiento.Estado.choices
        return ctx
