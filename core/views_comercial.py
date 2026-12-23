from decimal import Decimal
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from .forms_comercial import (
    ClienteForm,
    CotizacionComercialForm,
    ItemOrdenProduccionForm,
    OrdenProduccionForm,
    UbicacionDestinoForm,
)
from .mixins import RoleRequiredMixin
from .models import (
    Cliente,
    CotizacionComercial,
    ItemOrdenProduccion,
    OrdenProduccion,
    ReporteProduccionItem,
    UbicacionDestino,
    Usuario,
)
from .services import (
    calcular_explosion_bom_orden,
    registrar_auditoria,
)
from .services_produccion import agregar_item_orden
from .services_retales import obtener_alertas_retales_orden

ROLES_SOLO_ADMIN = (Usuario.Rol.ADMINISTRADOR,)
ROLES_GESTION_COMERCIAL = (Usuario.Rol.ADMINISTRADOR, Usuario.Rol.GERENCIA_COMERCIAL)
ROLES_LECTURA_COMERCIAL = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)
ROLES_REPORTE_PRODUCCION = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)
ROLES_TODOS = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)


class ClienteListView(RoleRequiredMixin, ListView):
    model = Cliente
    template_name = "core/comercial/cliente_list.html"
    context_object_name = "clientes"
    allowed_roles = ROLES_LECTURA_COMERCIAL

    def get_queryset(self):
        qs = Cliente.objects.all()
        q = self.request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(razon_social__icontains=q) | qs.filter(codigo__icontains=q)
        return qs.order_by("razon_social")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["q"] = self.request.GET.get("q", "").strip()
        ctx["puede_editar"] = self.request.user.is_superuser or self.request.user.rol in ROLES_GESTION_COMERCIAL
        return ctx


class ClienteCreateView(RoleRequiredMixin, CreateView):
    model = Cliente
    form_class = ClienteForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:cliente_list")
    allowed_roles = ROLES_GESTION_COMERCIAL

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": "Nuevo Cliente", "url_volver": reverse("core:cliente_list")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(self.request.user, "COMERCIAL", "CREAR", "Cliente", self.object.pk, {"codigo": self.object.codigo})
        messages.success(self.request, f"Cliente '{self.object.razon_social}' registrado correctamente.")
        return resp


class ClienteUpdateView(RoleRequiredMixin, UpdateView):
    model = Cliente
    form_class = ClienteForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:cliente_list")
    allowed_roles = ROLES_GESTION_COMERCIAL

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": f"Editar Cliente — {self.object.codigo}", "url_volver": reverse("core:cliente_list")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(self.request.user, "COMERCIAL", "EDITAR", "Cliente", self.object.pk, {"codigo": self.object.codigo})
        messages.success(self.request, f"Cliente '{self.object.razon_social}' actualizado.")
        return resp


class UbicacionListView(RoleRequiredMixin, ListView):
    model = UbicacionDestino
    template_name = "core/comercial/ubicacion_list.html"
    context_object_name = "ubicaciones"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        return UbicacionDestino.objects.select_related("cliente").order_by("cliente__razon_social", "nombre_destino")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["puede_editar"] = self.request.user.is_superuser or self.request.user.rol in ROLES_GESTION_COMERCIAL
        return ctx


class UbicacionCreateView(RoleRequiredMixin, CreateView):
    model = UbicacionDestino
    form_class = UbicacionDestinoForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:ubicacion_list")
    allowed_roles = ROLES_GESTION_COMERCIAL

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": "Nueva Ubicación / Destino", "url_volver": reverse("core:ubicacion_list")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(self.request.user, "COMERCIAL", "CREAR", "UbicacionDestino", self.object.pk)
        messages.success(self.request, f"Ubicación '{self.object.nombre_destino}' registrada.")
        return resp


class UbicacionUpdateView(RoleRequiredMixin, UpdateView):
    model = UbicacionDestino
    form_class = UbicacionDestinoForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:ubicacion_list")
    allowed_roles = ROLES_GESTION_COMERCIAL

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": f"Editar Destino — {self.object.codigo_ubicacion}", "url_volver": reverse("core:ubicacion_list")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(self.request.user, "COMERCIAL", "EDITAR", "UbicacionDestino", self.object.pk)
        messages.success(self.request, f"Ubicación '{self.object.nombre_destino}' actualizada.")
        return resp


class CotizacionListView(RoleRequiredMixin, ListView):
    model = CotizacionComercial
    template_name = "core/comercial/cotizacion_list.html"
    context_object_name = "cotizaciones"
    allowed_roles = ROLES_LECTURA_COMERCIAL

    def get_queryset(self):
        qs = CotizacionComercial.objects.select_related("cliente", "destino", "creado_por")
        est = self.request.GET.get("estado", "").strip()
        if est:
            qs = qs.filter(estado=est)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["estados"] = CotizacionComercial.Estado.choices
        ctx["estado_sel"] = self.request.GET.get("estado", "").strip()
        ctx["puede_editar"] = self.request.user.is_superuser or self.request.user.rol in ROLES_GESTION_COMERCIAL
        return ctx


class CotizacionCreateView(RoleRequiredMixin, CreateView):
    model = CotizacionComercial
    form_class = CotizacionComercialForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:cotizacion_list")
    allowed_roles = ROLES_GESTION_COMERCIAL

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": "Nueva Cotización Comercial", "url_volver": reverse("core:cotizacion_list")})
        return ctx

    def form_valid(self, form):
        form.instance.creado_por = self.request.user
        resp = super().form_valid(form)
        registrar_auditoria(
            self.request.user,
            "COMERCIAL",
            "CREAR",
            "CotizacionComercial",
            self.object.pk,
            {"codigo": self.object.codigo_cotizacion, "version": self.object.version, "estado": self.object.estado},
        )
        messages.success(self.request, f"Cotización '{self.object.codigo_cotizacion} v{self.object.version}' creada.")
        return resp


class CotizacionUpdateView(RoleRequiredMixin, UpdateView):
    model = CotizacionComercial
    form_class = CotizacionComercialForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:cotizacion_list")
    allowed_roles = ROLES_GESTION_COMERCIAL

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "titulo": f"Editar Cotización — {self.object.codigo_cotizacion} v{self.object.version}",
                "url_volver": reverse("core:cotizacion_list"),
            }
        )
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(
            self.request.user,
            "COMERCIAL",
            "EDITAR",
            "CotizacionComercial",
            self.object.pk,
            {"estado": self.object.estado},
        )
        messages.success(self.request, f"Cotización '{self.object.codigo_cotizacion} v{self.object.version}' actualizada.")
        return resp


class OrdenListView(RoleRequiredMixin, ListView):
    model = OrdenProduccion
    template_name = "core/comercial/orden_list.html"
    context_object_name = "ordenes"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        qs = OrdenProduccion.objects.select_related("cliente", "destino", "cotizacion")
        est = self.request.GET.get("estado", "").strip()
        if est:
            qs = qs.filter(estado=est)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        es_almacen = not user.is_superuser and user.rol == Usuario.Rol.ALMACENISTA
        puede_ver_finanzas = user.is_superuser or user.rol in ROLES_GESTION_COMERCIAL

        filas = []
        for op in ctx["ordenes"]:
            fila = {"op": op, "rentabilidad": None}
            if not es_almacen:
                fila["rentabilidad"] = op.calcular_rentabilidad()
            filas.append(fila)

        ctx.update(
            {
                "filas_ordenes": filas,
                "estados": OrdenProduccion.Estado.choices,
                "estado_sel": self.request.GET.get("estado", "").strip(),
                "es_almacen": es_almacen,
                "puede_ver_finanzas": puede_ver_finanzas,
                "puede_crear_op": user.is_superuser or user.rol in ROLES_GESTION_COMERCIAL,
            }
        )
        return ctx


class OrdenCreateView(RoleRequiredMixin, CreateView):
    model = OrdenProduccion
    form_class = OrdenProduccionForm
    template_name = "core/form_generico.html"
    allowed_roles = ROLES_GESTION_COMERCIAL

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": "Nueva Orden de Producción", "url_volver": reverse("core:orden_list")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(
            self.request.user,
            "COMERCIAL",
            "CREAR",
            "OrdenProduccion",
            self.object.pk,
            {"codigo_op": self.object.codigo_op},
        )
        messages.success(self.request, f"Orden de Producción '{self.object.codigo_op}' creada.")
        return resp

    def get_success_url(self):
        return reverse("core:orden_detail", kwargs={"pk": self.object.pk})


class OrdenUpdateView(RoleRequiredMixin, UpdateView):
    """Solo el Administrador puede modificar una Orden de Producción."""

    model = OrdenProduccion
    form_class = OrdenProduccionForm
    template_name = "core/form_generico.html"
    allowed_roles = ROLES_SOLO_ADMIN

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "titulo": f"Editar Orden — {self.object.codigo_op}",
                "url_volver": reverse("core:orden_detail", kwargs={"pk": self.object.pk}),
            }
        )
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(
            self.request.user,
            "COMERCIAL",
            "EDITAR",
            "OrdenProduccion",
            self.object.pk,
            {"codigo_op": self.object.codigo_op, "estado": self.object.estado},
        )
        messages.success(self.request, f"Orden '{self.object.codigo_op}' actualizada.")
        return resp

    def get_success_url(self):
        return reverse("core:orden_detail", kwargs={"pk": self.object.pk})


class OrdenDetailView(RoleRequiredMixin, DetailView):
    model = OrdenProduccion
    template_name = "core/comercial/orden_detail.html"
    context_object_name = "orden"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        return OrdenProduccion.objects.select_related("cliente", "destino", "cotizacion")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        es_almacen = not user.is_superuser and user.rol == Usuario.Rol.ALMACENISTA
        puede_ver_finanzas = user.is_superuser or user.rol in ROLES_GESTION_COMERCIAL
        orden_activa = self.object.estado not in (
            OrdenProduccion.Estado.CERRADA,
            OrdenProduccion.Estado.ANULADA,
        )
        # Solo el Administrador puede modificar la OP y sus ítems
        puede_modificar_op = user.is_superuser or user.rol in ROLES_SOLO_ADMIN
        puede_editar_items = puede_modificar_op and orden_activa
        puede_reportar_produccion = (
            (user.is_superuser or user.rol in ROLES_REPORTE_PRODUCCION) and orden_activa
        )

        items = list(self.object.items.select_related("producto").order_by("producto__codigo_nuevo"))
        total_ofertado = sum((it.cantidad_ofertada for it in items), Decimal("0.00"))
        total_fabricado = sum((it.cantidad_fabricada for it in items), Decimal("0.00"))
        total_pendiente = sum((it.cantidad_pendiente for it in items), Decimal("0.00"))
        pct_avance = (
            min(Decimal("100.00"), ((total_fabricado / total_ofertado) * Decimal("100.00")).quantize(Decimal("0.01")))
            if total_ofertado > Decimal("0.00")
            else Decimal("0.00")
        )

        explosion_bom = calcular_explosion_bom_orden(self.object)
        alertas_retales = obtener_alertas_retales_orden(self.object, explosion_bom)
        puede_asignar_retal = (
            user.is_superuser
            or user.rol
            in (
                Usuario.Rol.ADMINISTRADOR,
                Usuario.Rol.SUPERVISOR_PRODUCCION,
                Usuario.Rol.ALMACENISTA,
            )
        ) and orden_activa
        puede_ver_bom = user.is_superuser or user.rol in ROLES_LECTURA_COMERCIAL

        ctx.update(
            {
                "items": items,
                "resumen_avance": {
                    "ofertado": total_ofertado,
                    "fabricado": total_fabricado,
                    "pendiente": total_pendiente,
                    "porcentaje": pct_avance,
                },
                "explosion_bom": explosion_bom,
                "alertas_retales": alertas_retales,
                "puede_asignar_retal": puede_asignar_retal,
                "puede_ver_bom": puede_ver_bom,
                "es_almacen": es_almacen,
                "puede_ver_finanzas": puede_ver_finanzas,
                "puede_modificar_op": puede_modificar_op,
                "puede_editar_items": puede_editar_items,
                "puede_reportar_produccion": puede_reportar_produccion,
                "hoy_iso": timezone.localdate().isoformat(),
                "item_form": kwargs.get("item_form") or ItemOrdenProduccionForm(),
                "rentabilidad": None if es_almacen else self.object.calcular_rentabilidad(),
                "historial_cambios_bom": self.object.historial_cambios_bom.select_related(
                    "producto", "conjunto_origen", "registrado_por"
                )[:40],
                "reportes_produccion_op": ReporteProduccionItem.objects.filter(
                    item_orden__orden=self.object
                ).select_related("item_orden__producto", "asignacion_planta__maquina", "registrado_por")[:40],
                "remisiones_op": self.object.remisiones.select_related("destino", "firmado_supervisor").order_by("-fecha_despacho"),
                "novedades_op": self.object.novedades_despacho.select_related("remision", "material").order_by("-creado_en"),
                "traslados_sal": self.object.traslados_salientes.select_related("orden_destino", "remision_origen"),
                "traslados_ent": self.object.traslados_entrantes.select_related("orden_origen", "remision_origen"),
                "prorrateos_op": self.object.prorrateos_flete.select_related("viaje", "destino"),
                "asignaciones_op": self.object.asignaciones_planta.select_related("operario", "maquina", "item_orden__producto"),
                "servicios_ext_op": self.object.servicios_externos.all(),
                "costos_montaje_op": self.object.costos_montaje.select_related("contratista"),
                "reclamos_op": self.object.reclamos_no_calidad.select_related("pieza", "contratista_reporta"),
                "remisiones_contr_op": self.object.remisiones_contratistas.select_related("contratista"),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not (request.user.is_superuser or request.user.rol in ROLES_SOLO_ADMIN):
            raise PermissionDenied("Solo el Administrador puede modificar los ítems de una Orden de Producción.")

        form = ItemOrdenProduccionForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                item = agregar_item_orden(
                    orden=self.object,
                    producto=cd["producto"],
                    cantidad_ofertada=cd["cantidad_ofertada"],
                    costo_unitario_bom=cd.get("costo_unitario_bom"),
                    motivo=cd.get("motivo") or "",
                    usuario=request.user,
                )
                messages.success(request, f"Ítem '{item.producto.codigo_nuevo}' agregado a {self.object.codigo_op}.")
                return redirect("core:orden_detail", pk=self.object.pk)
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        return self.render_to_response(self.get_context_data(item_form=form))
