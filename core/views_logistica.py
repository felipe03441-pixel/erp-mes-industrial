from decimal import Decimal
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import CreateView, DetailView, ListView

from .forms_logistica import (
    ConfirmarEntregaCampoForm,
    DetalleRemisionForm,
    NovedadDespachoForm,
    ProrrateoFleteFormSet,
    RemisionDespachoForm,
    TrasladoConjuntoForm,
    TrasladoMateriaPrimaForm,
    TrasladoOrdenForm,
    TrasladoPiezaOrdenForm,
    TrasladoRetalForm,
    ViajeFleteForm,
)
from .mixins import RoleRequiredMixin
from .models import (
    NovedadDespacho,
    RemisionDespacho,
    TrasladoOrden,
    Usuario,
    ViajeFlete,
)
from .services_logistica import (
    actualizar_estado_novedad,
    agregar_linea_remision,
    confirmar_entrega_campo,
    firmar_salida_remision,
    guardar_viaje_con_prorrateo,
    registrar_novedad_despacho,
    registrar_traslado_entre_ordenes,
    trasladar_conjunto_entre_ordenes,
    trasladar_materia_prima_entre_ordenes,
    trasladar_pieza_entre_ordenes,
    trasladar_retal_entre_ordenes,
)
from .templatetags.moneda import formatear_cop

ROLES_TODOS = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)
ROLES_OPERACION_DESPACHO = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)
ROLES_FIRMA_SALIDA = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)
ROLES_TRASLADO = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.GERENCIA_COMERCIAL,
)
ROLES_FLETES = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.GERENCIA_COMERCIAL,
)


class RemisionListView(RoleRequiredMixin, ListView):
    model = RemisionDespacho
    template_name = "core/logistica/remision_list.html"
    context_object_name = "remisiones"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        qs = RemisionDespacho.objects.select_related("orden", "orden__cliente", "destino", "firmado_supervisor")
        est = self.request.GET.get("estado", "").strip()
        if est:
            qs = qs.filter(estado=est)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "estados": RemisionDespacho.Estado.choices,
                "estado_sel": self.request.GET.get("estado", "").strip(),
                "puede_crear": user.is_superuser or user.rol in ROLES_OPERACION_DESPACHO,
            }
        )
        return ctx


class RemisionCreateView(RoleRequiredMixin, CreateView):
    model = RemisionDespacho
    form_class = RemisionDespachoForm
    template_name = "core/form_generico.html"
    allowed_roles = ROLES_OPERACION_DESPACHO

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": "Nueva Remisión de Despacho", "url_volver": reverse("core:remision_list")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        messages.success(
            self.request,
            f"Remisión '{self.object.numero_remision}' creada en alistamiento. Agrega los ítems a despachar.",
        )
        return resp

    def get_success_url(self):
        return reverse("core:remision_detail", kwargs={"pk": self.object.pk})


class RemisionDetailView(RoleRequiredMixin, DetailView):
    model = RemisionDespacho
    template_name = "core/logistica/remision_detail.html"
    context_object_name = "remision"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        return RemisionDespacho.objects.select_related("orden", "orden__cliente", "destino", "firmado_supervisor")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "detalles": self.object.detalles.select_related("material").order_by("material__codigo_nuevo"),
                "novedades": self.object.novedades.select_related("material", "reportado_por").order_by("-creado_en"),
                "traslados": self.object.traslados_generados.select_related("orden_destino", "material"),
                "puede_editar_lineas": user.is_superuser or user.rol in ROLES_OPERACION_DESPACHO,
                "puede_firmar_salida": user.is_superuser or user.rol in ROLES_FIRMA_SALIDA,
                "es_almacen": not user.is_superuser and user.rol == Usuario.Rol.ALMACENISTA,
                "detalle_form": kwargs.get("detalle_form") or DetalleRemisionForm(),
                "campo_form": kwargs.get("campo_form")
                or ConfirmarEntregaCampoForm(
                    initial={
                        "recibido_por_nombre": self.object.recibido_por_nombre,
                        "recibido_por_identificacion": self.object.recibido_por_identificacion,
                    }
                ),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not (request.user.is_superuser or request.user.rol in ROLES_OPERACION_DESPACHO):
            raise PermissionDenied("No tienes permisos para agregar líneas a esta remisión.")
        form = DetalleRemisionForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                agregar_linea_remision(
                    remision=self.object,
                    material=cd["material"],
                    cantidad_solicitada=cd["cantidad_solicitada"],
                    cantidad_despachada=cd["cantidad_despachada"],
                    observacion_linea=cd["observacion_linea"],
                    usuario=request.user,
                )
                messages.success(request, f"Línea '{cd['material'].codigo_nuevo}' guardada en la remisión.")
                return redirect("core:remision_detail", pk=self.object.pk)
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        return self.render_to_response(self.get_context_data(detalle_form=form))


class RemisionFirmarSalidaView(RoleRequiredMixin, View):
    allowed_roles = ROLES_FIRMA_SALIDA

    def post(self, request, pk):
        remision = get_object_or_404(RemisionDespacho, pk=pk)
        try:
            firmar_salida_remision(remision=remision, supervisor=request.user)
            messages.success(
                request,
                f"Salida firmada por supervisor para {remision.numero_remision} (Estado: {remision.get_estado_display()}).",
            )
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)
        return redirect("core:remision_detail", pk=pk)


class RemisionConfirmarCampoView(RoleRequiredMixin, View):
    allowed_roles = ROLES_OPERACION_DESPACHO

    def post(self, request, pk):
        remision = get_object_or_404(RemisionDespacho, pk=pk)
        form = ConfirmarEntregaCampoForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                _, msg = confirmar_entrega_campo(
                    remision=remision,
                    recibido_por_nombre=cd["recibido_por_nombre"],
                    recibido_por_identificacion=cd["recibido_por_identificacion"],
                    usuario=request.user,
                    intentar_cierre_conforme=cd["intentar_cierre_conforme"],
                )
                messages.success(request, msg)
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        else:
            messages.error(request, "Completa el nombre de quien recibe en campo.")
        return redirect("core:remision_detail", pk=pk)


class NovedadListCreateView(RoleRequiredMixin, ListView):
    model = NovedadDespacho
    template_name = "core/logistica/novedad_list.html"
    context_object_name = "novedades"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        qs = NovedadDespacho.objects.select_related("orden", "remision", "material", "reportado_por")
        est = self.request.GET.get("estado", "").strip()
        if est:
            qs = qs.filter(estado=est)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "estados": NovedadDespacho.Estado.choices,
                "estado_sel": self.request.GET.get("estado", "").strip(),
                "puede_registrar": user.is_superuser or user.rol in ROLES_OPERACION_DESPACHO,
                "form": kwargs.get("form") or NovedadDespachoForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_OPERACION_DESPACHO):
            raise PermissionDenied("No tienes permisos para registrar novedades de despacho.")
        form = NovedadDespachoForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                nov = registrar_novedad_despacho(
                    remision=cd["remision"],
                    material=cd["material"],
                    tipo_novedad=cd["tipo_novedad"],
                    cantidad_afectada=cd["cantidad_afectada"],
                    prioridad=cd["prioridad"],
                    area_responsable=cd["area_responsable"],
                    descripcion=cd["descripcion"],
                    reportado_por=request.user,
                )
                messages.warning(
                    request,
                    f"Novedad #{nov.pk} registrada en {nov.orden.codigo_op}. La orden queda bloqueada en DESPACHO_PARCIAL.",
                )
                return redirect("core:novedad_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class NovedadCambiarEstadoView(RoleRequiredMixin, View):
    allowed_roles = ROLES_OPERACION_DESPACHO

    def post(self, request, pk):
        novedad = get_object_or_404(NovedadDespacho, pk=pk)
        nuevo_est = request.POST.get("estado", "").strip()
        try:
            actualizar_estado_novedad(novedad=novedad, nuevo_estado=nuevo_est, usuario=request.user)
            messages.success(request, f"Novedad #{novedad.pk} actualizada a '{novedad.get_estado_display()}'.")
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)
        return redirect(request.POST.get("next") or "core:novedad_list")


class TrasladoListCreateView(RoleRequiredMixin, ListView):
    model = TrasladoOrden
    template_name = "core/logistica/traslado_list.html"
    context_object_name = "traslados"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        return TrasladoOrden.objects.select_related(
            "remision_origen",
            "orden_origen",
            "orden_destino",
            "material",
            "retal",
            "conjunto_origen",
            "registrado_por",
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        es_almacen = not user.is_superuser and user.rol == Usuario.Rol.ALMACENISTA
        total_trasladado = (
            TrasladoOrden.objects.aggregate(s=Sum("costo_total"))["s"] or Decimal("0.00")
            if not es_almacen
            else None
        )
        ctx.update(
            {
                "es_almacen": es_almacen,
                "total_trasladado": total_trasladado,
                "puede_registrar": user.is_superuser or user.rol in ROLES_TRASLADO,
                "tab_activo": kwargs.get("tab_activo") or self.request.GET.get("tab", "pieza"),
                "form": kwargs.get("form") or TrasladoOrdenForm(),
                "form_pieza": kwargs.get("form_pieza") or TrasladoPiezaOrdenForm(),
                "form_mp": kwargs.get("form_mp") or TrasladoMateriaPrimaForm(),
                "form_retal": kwargs.get("form_retal") or TrasladoRetalForm(),
                "form_conjunto": kwargs.get("form_conjunto") or TrasladoConjuntoForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_TRASLADO):
            raise PermissionDenied("No tienes permisos para registrar traslados entre órdenes.")

        tipo_form = (request.POST.get("tipo_formulario") or "remision").strip()

        if tipo_form == "pieza":
            form_pieza = TrasladoPiezaOrdenForm(request.POST)
            if form_pieza.is_valid():
                cd = form_pieza.cleaned_data
                try:
                    tr = trasladar_pieza_entre_ordenes(
                        fecha_traslado=cd["fecha_traslado"],
                        item_origen=cd["item_origen"],
                        orden_destino=cd["orden_destino"],
                        cantidad=cd["cantidad"],
                        cantidad_fabricada_a_trasladar=cd.get("cantidad_fabricada_a_trasladar") or Decimal("0.00"),
                        registrado_por=request.user,
                        observaciones=cd["observaciones"],
                    )
                    messages.success(
                        request,
                        f"Traslado de pieza #{tr.pk} aplicado ({tr.orden_origen.codigo_op} → {tr.orden_destino.codigo_op}: {formatear_cop(tr.costo_total)}) sin duplicar Kardex.",
                    )
                    return redirect("core:traslado_list")
                except ValidationError as exc:
                    for msg in exc.messages:
                        messages.error(request, msg)
            self.object_list = self.get_queryset()
            return self.render_to_response(self.get_context_data(form_pieza=form_pieza, tab_activo="pieza"))

        if tipo_form == "materia_prima":
            form_mp = TrasladoMateriaPrimaForm(request.POST)
            if form_mp.is_valid():
                cd = form_mp.cleaned_data
                try:
                    tr = trasladar_materia_prima_entre_ordenes(
                        fecha_traslado=cd["fecha_traslado"],
                        orden_origen=cd["orden_origen"],
                        orden_destino=cd["orden_destino"],
                        material=cd["material"],
                        cantidad=cd["cantidad"],
                        costo_unitario=cd.get("costo_unitario"),
                        registrado_por=request.user,
                        observaciones=cd["observaciones"],
                    )
                    messages.success(
                        request,
                        f"Traslado de materia prima #{tr.pk} aplicado ({tr.orden_origen.codigo_op} → {tr.orden_destino.codigo_op}: {formatear_cop(tr.costo_total)}) sin duplicar Kardex.",
                    )
                    return redirect("core:traslado_list")
                except ValidationError as exc:
                    for msg in exc.messages:
                        messages.error(request, msg)
            self.object_list = self.get_queryset()
            return self.render_to_response(self.get_context_data(form_mp=form_mp, tab_activo="materia_prima"))

        if tipo_form == "retal":
            form_retal = TrasladoRetalForm(request.POST)
            if form_retal.is_valid():
                cd = form_retal.cleaned_data
                try:
                    tr = trasladar_retal_entre_ordenes(
                        fecha_traslado=cd["fecha_traslado"],
                        retal=cd["retal"],
                        orden_destino=cd["orden_destino"],
                        registrado_por=request.user,
                        observaciones=cd["observaciones"],
                    )
                    messages.success(
                        request,
                        f"Traslado de retal #{tr.pk} aplicado ({tr.orden_origen.codigo_op} → {tr.orden_destino.codigo_op}: {formatear_cop(tr.costo_total)}) sin duplicar Kardex.",
                    )
                    return redirect("core:traslado_list")
                except ValidationError as exc:
                    for msg in exc.messages:
                        messages.error(request, msg)
            self.object_list = self.get_queryset()
            return self.render_to_response(self.get_context_data(form_retal=form_retal, tab_activo="retal"))

        if tipo_form == "conjunto":
            form_conj = TrasladoConjuntoForm(request.POST)
            if form_conj.is_valid():
                cd = form_conj.cleaned_data
                try:
                    trs = trasladar_conjunto_entre_ordenes(
                        fecha_traslado=cd["fecha_traslado"],
                        orden_origen=cd["orden_origen"],
                        orden_destino=cd["orden_destino"],
                        conjunto=cd["conjunto"],
                        cantidad_kits=cd["cantidad_kits"],
                        incluir_fabricadas=cd["incluir_fabricadas"],
                        registrado_por=request.user,
                        observaciones=cd["observaciones"],
                    )
                    total_conj = sum((t.costo_total for t in trs), Decimal("0.00"))
                    messages.success(
                        request,
                        f"Traslado de conjunto '{cd['conjunto'].codigo}' aplicado ({len(trs)} componentes, {formatear_cop(total_conj)}) sin duplicar Kardex.",
                    )
                    return redirect("core:traslado_list")
                except ValidationError as exc:
                    for msg in exc.messages:
                        messages.error(request, msg)
            self.object_list = self.get_queryset()
            return self.render_to_response(self.get_context_data(form_conjunto=form_conj, tab_activo="conjunto"))

        form = TrasladoOrdenForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                tr = registrar_traslado_entre_ordenes(
                    fecha_traslado=cd["fecha_traslado"],
                    remision_origen=cd["remision_origen"],
                    orden_destino=cd["orden_destino"],
                    tipo_costo=cd["tipo_costo"],
                    descripcion=cd["descripcion"],
                    cantidad=cd["cantidad"],
                    costo_unitario=cd["costo_unitario"],
                    registrado_por=request.user,
                    material=cd["material"],
                    observaciones=cd["observaciones"],
                )
                messages.success(
                    request,
                    f"Traslado #{tr.pk} aplicado ({tr.orden_origen.codigo_op} → {tr.orden_destino.codigo_op}: {formatear_cop(tr.costo_total)}) sin duplicar salidas de inventario.",
                )
                return redirect("core:traslado_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form, tab_activo="remision"))


class FleteListView(RoleRequiredMixin, ListView):
    model = ViajeFlete
    template_name = "core/logistica/flete_list.html"
    context_object_name = "viajes"
    allowed_roles = ROLES_FLETES

    def get_queryset(self):
        return ViajeFlete.objects.prefetch_related("prorrateos__orden", "prorrateos__destino")


class FleteCreateView(RoleRequiredMixin, View):
    allowed_roles = ROLES_FLETES
    template_name = "core/logistica/flete_form.html"

    def _render(self, request, viaje_form, formset, titulo="Registrar Viaje y Prorrateo de Flete"):
        from django.shortcuts import render

        return render(
            request,
            self.template_name,
            {
                "titulo": titulo,
                "viaje_form": viaje_form,
                "formset": formset,
                "url_volver": reverse("core:flete_list"),
            },
        )

    def get(self, request):
        return self._render(request, ViajeFleteForm(), ProrrateoFleteFormSet(prefix="prorrateo"))

    def post(self, request):
        viaje_form = ViajeFleteForm(request.POST)
        formset = ProrrateoFleteFormSet(request.POST, prefix="prorrateo")
        if viaje_form.is_valid() and formset.is_valid():
            filas = [
                f.cleaned_data
                for f in formset
                if f.cleaned_data and not f.cleaned_data.get("DELETE", False)
            ]
            viaje = viaje_form.save(commit=False)
            try:
                viaje, alertas = guardar_viaje_con_prorrateo(
                    viaje=viaje, filas_prorrateo=filas, usuario=request.user
                )
                messages.success(
                    request,
                    f"Viaje registrado (${viaje.valor_total_viaje:,.0f}) y prorrateado entre {len(filas)} orden(es).",
                )
                for a in alertas:
                    messages.warning(request, a)
                return redirect("core:flete_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        return self._render(request, viaje_form, formset)


class FleteUpdateProrrateoView(RoleRequiredMixin, View):
    allowed_roles = ROLES_FLETES
    template_name = "core/logistica/flete_form.html"

    def _render(self, request, viaje, viaje_form, formset):
        from django.shortcuts import render

        return render(
            request,
            self.template_name,
            {
                "titulo": f"Editar Viaje y Prorrateo #{viaje.pk}",
                "viaje": viaje,
                "viaje_form": viaje_form,
                "formset": formset,
                "url_volver": reverse("core:flete_list"),
            },
        )

    def get(self, request, pk):
        viaje = get_object_or_404(ViajeFlete.objects.prefetch_related("prorrateos"), pk=pk)
        initial_rows = [
            {
                "orden": p.orden,
                "destino": p.destino,
                "porcentaje_asignado": p.porcentaje_asignado,
                "monto_asignado": p.monto_asignado,
            }
            for p in viaje.prorrateos.all()
        ]
        viaje_form = ViajeFleteForm(instance=viaje)
        formset = ProrrateoFleteFormSet(initial=initial_rows, prefix="prorrateo")
        return self._render(request, viaje, viaje_form, formset)

    def post(self, request, pk):
        viaje = get_object_or_404(ViajeFlete, pk=pk)
        viaje_form = ViajeFleteForm(request.POST, instance=viaje)
        formset = ProrrateoFleteFormSet(request.POST, prefix="prorrateo")
        if viaje_form.is_valid() and formset.is_valid():
            filas = [
                f.cleaned_data
                for f in formset
                if f.cleaned_data and not f.cleaned_data.get("DELETE", False)
            ]
            viaje_obj = viaje_form.save(commit=False)
            try:
                viaje_obj, alertas = guardar_viaje_con_prorrateo(
                    viaje=viaje_obj, filas_prorrateo=filas, usuario=request.user
                )
                messages.success(request, f"Prorrateo del viaje #{viaje_obj.pk} actualizado correctamente.")
                for a in alertas:
                    messages.warning(request, a)
                return redirect("core:flete_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        return self._render(request, viaje, viaje_form, formset)
