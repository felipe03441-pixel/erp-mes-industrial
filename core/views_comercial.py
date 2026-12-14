from decimal import Decimal
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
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
    UbicacionDestino,
    Usuario,
)
from .services import (
    calcular_explosion_bom_orden,
    obtener_costo_unitario_bom_producto,
    registrar_auditoria,
)

ROLES_GESTION_COMERCIAL = (Usuario.Rol.ADMINISTRADOR, Usuario.Rol.GERENCIA_COMERCIAL)
ROLES_LECTURA_COMERCIAL = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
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
    model = OrdenProduccion
    form_class = OrdenProduccionForm
    template_name = "core/form_generico.html"
    allowed_roles = ROLES_LECTURA_COMERCIAL

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        # El Supervisor de Producción puede actualizar estado/observaciones, no el valor de venta
        if not self.request.user.is_superuser and self.request.user.rol == Usuario.Rol.SUPERVISOR_PRODUCCION:
            for f_name in ("cotizacion", "cliente", "destino", "valor_venta_aprobado", "meta_margen_pct"):
                if f_name in form.fields:
                    form.fields[f_name].disabled = True
        return form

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
        puede_editar_items = user.is_superuser or user.rol in ROLES_LECTURA_COMERCIAL

        ctx.update(
            {
                "items": self.object.items.select_related("producto").order_by("producto__codigo_nuevo"),
                "explosion_bom": calcular_explosion_bom_orden(self.object),
                "es_almacen": es_almacen,
                "puede_ver_finanzas": puede_ver_finanzas,
                "puede_editar_items": puede_editar_items,
                "item_form": kwargs.get("item_form") or ItemOrdenProduccionForm(),
                "rentabilidad": None if es_almacen else self.object.calcular_rentabilidad(),
                "remisiones_op": self.object.remisiones.select_related("destino", "firmado_supervisor").order_by("-fecha_despacho"),
                "novedades_op": self.object.novedades_despacho.select_related("remision", "material").order_by("-creado_en"),
                "traslados_sal": self.object.traslados_salientes.select_related("orden_destino", "remision_origen"),
                "traslados_ent": self.object.traslados_entrantes.select_related("orden_origen", "remision_origen"),
                "prorrateos_op": self.object.prorrateos_flete.select_related("viaje", "destino"),
                "asignaciones_op": self.object.asignaciones_planta.select_related("operario", "maquina"),
                "servicios_ext_op": self.object.servicios_externos.all(),
                "costos_montaje_op": self.object.costos_montaje.select_related("contratista"),
                "reclamos_op": self.object.reclamos_no_calidad.select_related("pieza", "contratista_reporta"),
                "remisiones_contr_op": self.object.remisiones_contratistas.select_related("contratista"),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not (request.user.is_superuser or request.user.rol in ROLES_LECTURA_COMERCIAL):
            raise PermissionDenied("No tienes permisos para modificar los ítems de esta orden.")

        form = ItemOrdenProduccionForm(request.POST)
        if form.is_valid():
            item = form.save(commit=False)
            item.orden = self.object
            if not item.costo_unitario_bom or item.costo_unitario_bom <= Decimal("0.00"):
                item.costo_unitario_bom = obtener_costo_unitario_bom_producto(item.producto)
            try:
                item.full_clean()
                item.save()
                registrar_auditoria(
                    request.user,
                    "COMERCIAL",
                    "AGREGAR_ITEM_OP",
                    "ItemOrdenProduccion",
                    item.pk,
                    {"orden": self.object.codigo_op, "producto": item.producto.codigo_nuevo, "cant": str(item.cantidad_ofertada)},
                )
                messages.success(request, f"Ítem '{item.producto.codigo_nuevo}' agregado a {self.object.codigo_op}.")
                return redirect("core:orden_detail", pk=self.object.pk)
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        return self.render_to_response(self.get_context_data(item_form=form))
