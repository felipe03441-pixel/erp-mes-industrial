from decimal import Decimal
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Case, IntegerField, Sum, When
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, TemplateView, UpdateView

from .forms_planta import (
    AgregarHerramientaContratistaForm,
    AsignacionPlantaForm,
    AutorizarMaterialReprocesoForm,
    CerrarRemisionContratistaForm,
    ContratistaForm,
    CostoMontajeForm,
    HerramientaCustodiaForm,
    MaquinaForm,
    MovimientoHerramientaForm,
    OperarioForm,
    ReclamoNoCalidadForm,
    RemisionContratistaForm,
    ServicioExternoForm,
)
from .mixins import RoleRequiredMixin
from .models import (
    AsignacionPlanta,
    Contratista,
    CostoMontajeContratista,
    DetalleRemisionContratista,
    HerramientaCustodia,
    Maquina,
    MovimientoHerramientaCustodia,
    Operario,
    ReclamoNoCalidad,
    RemisionHerramientaContratista,
    ServicioExternoOrden,
    Usuario,
)
from .services import registrar_auditoria
from .services_planta import (
    actualizar_asignacion_planta,
    agregar_herramienta_remision_contratista,
    autorizar_material_extra_reproceso,
    cerrar_remision_contratista,
    marcar_reingreso_servicio_externo,
    mover_herramienta_custodia,
    registrar_asignacion_planta,
    registrar_costo_montaje,
    registrar_reclamo_no_calidad,
    registrar_servicio_externo,
    resolver_item_remision_contratista,
)

ROLES_TODOS = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)
ROLES_PLANTA_EDIT = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)
ROLES_CUSTODIA_OP = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)
ROLES_COSTOS_CAMPO = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.GERENCIA_COMERCIAL,
)
ROLES_AUTORIZACION = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
)


class RecursosPlantaListView(RoleRequiredMixin, TemplateView):
    template_name = "core/planta/recursos_list.html"
    allowed_roles = ROLES_TODOS

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "operarios": Operario.objects.all().order_by("codigo_operario"),
                "maquinas": Maquina.objects.all().order_by("codigo_maquina"),
                "puede_editar": user.is_superuser or user.rol in ROLES_PLANTA_EDIT,
                "ver_tarifas": user.is_superuser or user.rol != Usuario.Rol.ALMACENISTA,
            }
        )
        return ctx


class OperarioCreateView(RoleRequiredMixin, CreateView):
    model = Operario
    form_class = OperarioForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:recursos_planta")
    allowed_roles = ROLES_PLANTA_EDIT

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": "Nuevo Operario de Planta", "url_volver": reverse("core:recursos_planta")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(self.request.user, "PLANTA", "CREAR", "Operario", self.object.pk)
        messages.success(self.request, f"Operario '{self.object.nombre_completo}' registrado.")
        return resp


class MaquinaCreateView(RoleRequiredMixin, CreateView):
    model = Maquina
    form_class = MaquinaForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:recursos_planta")
    allowed_roles = ROLES_PLANTA_EDIT

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": "Nueva Máquina / Estación", "url_volver": reverse("core:recursos_planta")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(self.request.user, "PLANTA", "CREAR", "Maquina", self.object.pk)
        messages.success(self.request, f"Máquina '{self.object.codigo_maquina}' registrada.")
        return resp


class MaquinaUpdateView(RoleRequiredMixin, UpdateView):
    model = Maquina
    form_class = MaquinaForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:recursos_planta")
    allowed_roles = ROLES_PLANTA_EDIT

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "titulo": f"Editar Máquina — {self.object.codigo_maquina}",
                "url_volver": reverse("core:recursos_planta"),
            }
        )
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(self.request.user, "PLANTA", "EDITAR", "Maquina", self.object.pk)
        messages.success(self.request, f"Máquina '{self.object.codigo_maquina}' actualizada.")
        return resp


class AsignacionPlantaListCreateView(RoleRequiredMixin, ListView):
    model = AsignacionPlanta
    template_name = "core/planta/asignacion_list.html"
    context_object_name = "asignaciones"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        # Priorización automática: 1) cronograma (fecha entrega OP) 2) complejidad (ALTA > MEDIA > BAJA)
        qs = (
            AsignacionPlanta.objects.select_related("orden", "item_orden__producto", "operario", "maquina")
            .annotate(
                prioridad_complejidad=Case(
                    When(complejidad=AsignacionPlanta.Complejidad.ALTA, then=1),
                    When(complejidad=AsignacionPlanta.Complejidad.MEDIA, then=2),
                    default=3,
                    output_field=IntegerField(),
                )
            )
            .order_by("orden__fecha_compromiso_entrega", "prioridad_complejidad", "-fecha_trabajo")
        )
        est = self.request.GET.get("estado", "").strip()
        if est:
            qs = qs.filter(estado_tarea=est)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "estados": AsignacionPlanta.EstadoTarea.choices,
                "estado_sel": self.request.GET.get("estado", "").strip(),
                "puede_editar": user.is_superuser or user.rol in ROLES_PLANTA_EDIT,
                "ver_costos": user.is_superuser or user.rol != Usuario.Rol.ALMACENISTA,
                "form": kwargs.get("form") or AsignacionPlantaForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_PLANTA_EDIT):
            raise PermissionDenied("Solo Supervisor de Producción o Administrador pueden programar planta.")
        form = AsignacionPlantaForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                asig = registrar_asignacion_planta(
                    orden=cd["orden"],
                    item_orden=cd.get("item_orden"),
                    operario=cd["operario"],
                    maquina=cd["maquina"],
                    fecha_trabajo=cd["fecha_trabajo"],
                    complejidad=cd["complejidad"],
                    actividad=cd["actividad"],
                    horas_invertidas=cd["horas_invertidas"],
                    cantidad_producida=cd["cantidad_producida"],
                    estado_tarea=cd["estado_tarea"],
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"Asignación #{asig.pk} registrada en {asig.orden.codigo_op} ({asig.maquina.codigo_maquina}).",
                )
                return redirect("core:asignacion_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class AsignacionCambiarEstadoView(RoleRequiredMixin, View):
    allowed_roles = ROLES_PLANTA_EDIT

    def post(self, request, pk):
        asig = get_object_or_404(AsignacionPlanta, pk=pk)
        nuevo_est = request.POST.get("estado_tarea", "").strip()
        try:
            actualizar_asignacion_planta(asignacion=asig, estado_tarea=nuevo_est, usuario=request.user)
            messages.success(request, f"Tarea #{asig.pk} actualizada a '{asig.get_estado_tarea_display()}'.")
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)
        return redirect("core:asignacion_list")


class ServicioExternoListCreateView(RoleRequiredMixin, ListView):
    model = ServicioExternoOrden
    template_name = "core/planta/servicio_externo_list.html"
    context_object_name = "servicios"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        return ServicioExternoOrden.objects.select_related("orden").order_by("-fecha_envio", "-id")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "puede_editar": user.is_superuser or user.rol in ROLES_PLANTA_EDIT,
                "ver_costos": user.is_superuser or user.rol != Usuario.Rol.ALMACENISTA,
                "form": kwargs.get("form") or ServicioExternoForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_PLANTA_EDIT):
            raise PermissionDenied("Solo Supervisor de Producción o Administrador pueden registrar envíos a terceros.")
        form = ServicioExternoForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                srv = registrar_servicio_externo(
                    orden=cd["orden"],
                    numero_remision_tercero=cd["numero_remision_tercero"],
                    proveedor_servicio=cd["proveedor_servicio"],
                    tipo_proceso=cd["tipo_proceso"],
                    fecha_envio=cd["fecha_envio"],
                    peso_total_kg=cd["peso_total_kg"],
                    costo_total=cd["costo_total"],
                    usuario=request.user,
                )
                messages.success(request, f"Servicio externo '{srv.numero_remision_tercero}' registrado.")
                return redirect("core:servicio_externo_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class ServicioExternoReingresoView(RoleRequiredMixin, View):
    allowed_roles = ROLES_PLANTA_EDIT

    def post(self, request, pk):
        srv = get_object_or_404(ServicioExternoOrden, pk=pk)
        marcar_reingreso_servicio_externo(servicio=srv, usuario=request.user)
        messages.success(request, f"Reingreso confirmado para '{srv.numero_remision_tercero}'.")
        return redirect("core:servicio_externo_list")


class CustodiaHerramientaListView(RoleRequiredMixin, ListView):
    model = HerramientaCustodia
    template_name = "core/planta/custodia_list.html"
    context_object_name = "herramientas"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        qs = HerramientaCustodia.objects.select_related("operario_custodio", "contratista_custodio")
        est = self.request.GET.get("estado", "").strip()
        if est:
            qs = qs.filter(estado=est)
        return qs.order_by("codigo_activo")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "estados": HerramientaCustodia.Estado.choices,
                "estado_sel": self.request.GET.get("estado", "").strip(),
                "puede_crear": user.is_superuser or user.rol in ROLES_CUSTODIA_OP,
                "puede_mover": user.is_superuser or user.rol in ROLES_TODOS,
                "puede_baja_extravio": user.is_superuser or user.rol in ROLES_AUTORIZACION,
                "movimientos_recientes": MovimientoHerramientaCustodia.objects.select_related(
                    "herramienta", "registrado_por"
                )[:15],
                "mov_form": kwargs.get("mov_form") or MovimientoHerramientaForm(),
            }
        )
        return ctx


class HerramientaCreateView(RoleRequiredMixin, CreateView):
    model = HerramientaCustodia
    form_class = HerramientaCustodiaForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:custodia_list")
    allowed_roles = ROLES_CUSTODIA_OP

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": "Registrar Herramienta Retornable en Custodia", "url_volver": reverse("core:custodia_list")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        MovimientoHerramientaCustodia.objects.create(
            herramienta=self.object,
            tipo_evento="ALTA",
            registrado_por=self.request.user,
            observacion="Alta inicial en custodia",
        )
        registrar_auditoria(self.request.user, "PLANTA", "CREAR", "HerramientaCustodia", self.object.pk)
        messages.success(self.request, f"Herramienta '{self.object.codigo_activo}' agregada a custodia.")
        return resp


class HerramientaMovimientoView(RoleRequiredMixin, View):
    allowed_roles = ROLES_TODOS

    def post(self, request):
        form = MovimientoHerramientaForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            accion = cd["accion"]
            # Gerencia solo puede ejecutar BAJA o EXTRAVIO; movimientos operativos son de ADMIN/SUPERVISOR/ALMACEN
            if accion not in ("EXTRAVIO", "BAJA") and not (
                request.user.is_superuser or request.user.rol in ROLES_CUSTODIA_OP
            ):
                raise PermissionDenied("Tu rol no puede ejecutar entregas/devoluciones operativas de herramientas.")
            try:
                herr = mover_herramienta_custodia(
                    herramienta=cd["herramienta"],
                    accion=accion,
                    usuario=request.user,
                    operario=cd["operario"],
                    observacion=cd["observacion"],
                )
                messages.success(
                    request,
                    f"Herramienta '{herr.codigo_activo}' actualizada a estado '{herr.get_estado_display()}'.",
                )
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        else:
            messages.error(request, "Revisa los datos del movimiento de herramienta.")
        return redirect("core:custodia_list")


class ContratistaListCreateView(RoleRequiredMixin, ListView):
    model = Contratista
    template_name = "core/planta/contratista_list.html"
    context_object_name = "contratistas"
    allowed_roles = ROLES_TODOS

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "puede_editar": user.is_superuser or user.rol in ROLES_PLANTA_EDIT,
                "form": kwargs.get("form") or ContratistaForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_PLANTA_EDIT):
            raise PermissionDenied("Solo Supervisor de Producción o Administrador pueden crear contratistas.")
        form = ContratistaForm(request.POST)
        if form.is_valid():
            obj = form.save()
            registrar_auditoria(request.user, "PLANTA", "CREAR", "Contratista", obj.pk)
            messages.success(request, f"Contratista '{obj.nombre_razon_social}' registrado.")
            return redirect("core:contratista_list")
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class RemisionContratistaListView(RoleRequiredMixin, ListView):
    model = RemisionHerramientaContratista
    template_name = "core/planta/remision_contratista_list.html"
    context_object_name = "remisiones"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        return RemisionHerramientaContratista.objects.select_related(
            "contratista", "orden", "autorizado_por"
        ).prefetch_related("detalles__herramienta")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx["puede_crear"] = user.is_superuser or user.rol in ROLES_CUSTODIA_OP
        return ctx


class RemisionContratistaCreateView(RoleRequiredMixin, CreateView):
    model = RemisionHerramientaContratista
    form_class = RemisionContratistaForm
    template_name = "core/form_generico.html"
    allowed_roles = ROLES_CUSTODIA_OP

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "titulo": "Nueva Remisión de Herramientas a Contratista",
                "url_volver": reverse("core:remision_contratista_list"),
            }
        )
        return ctx

    def form_valid(self, form):
        form.instance.autorizado_por = self.request.user
        resp = super().form_valid(form)
        registrar_auditoria(self.request.user, "PLANTA", "CREAR", "RemisionHerramientaContratista", self.object.pk)
        messages.success(self.request, f"Remisión '{self.object.numero_remision}' creada. Agrega las herramientas prestadas.")
        return resp

    def get_success_url(self):
        return reverse("core:remision_contratista_detail", kwargs={"pk": self.object.pk})


class RemisionContratistaDetailView(RoleRequiredMixin, DetailView):
    model = RemisionHerramientaContratista
    template_name = "core/planta/remision_contratista_detail.html"
    context_object_name = "remision"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        return RemisionHerramientaContratista.objects.select_related("contratista", "orden", "autorizado_por")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "detalles": self.object.detalles.select_related("herramienta"),
                "puede_operar": user.is_superuser or user.rol in ROLES_CUSTODIA_OP,
                "puede_cerrar": user.is_superuser or user.rol in ROLES_PLANTA_EDIT,
                "add_form": kwargs.get("add_form") or AgregarHerramientaContratistaForm(),
                "close_form": kwargs.get("close_form") or CerrarRemisionContratistaForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not (request.user.is_superuser or request.user.rol in ROLES_CUSTODIA_OP):
            raise PermissionDenied("No tienes permisos para asignar herramientas en esta remisión.")
        form = AgregarHerramientaContratistaForm(request.POST)
        if form.is_valid():
            try:
                agregar_herramienta_remision_contratista(
                    remision=self.object,
                    herramienta=form.cleaned_data["herramienta"],
                    observacion=form.cleaned_data["observacion"],
                    usuario=request.user,
                )
                messages.success(request, "Herramienta entregada en estado EN_POSESION_CONTRATISTA.")
                return redirect("core:remision_contratista_detail", pk=self.object.pk)
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        return self.render_to_response(self.get_context_data(add_form=form))


class RemisionContratistaResolverItemView(RoleRequiredMixin, View):
    allowed_roles = ROLES_CUSTODIA_OP

    def post(self, request, pk):
        detalle = get_object_or_404(DetalleRemisionContratista.objects.select_related("remision", "herramienta"), pk=pk)
        nuevo_est = request.POST.get("estado_item", "").strip()
        obs = request.POST.get("observacion", "").strip()
        try:
            resolver_item_remision_contratista(
                detalle=detalle,
                nuevo_estado_item=nuevo_est,
                observacion=obs,
                usuario=request.user,
            )
            messages.success(request, f"Herramienta {detalle.herramienta.codigo_activo} marcada como {nuevo_est}.")
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)
        return redirect("core:remision_contratista_detail", pk=detalle.remision_id)


class RemisionContratistaCerrarView(RoleRequiredMixin, View):
    allowed_roles = ROLES_PLANTA_EDIT

    def post(self, request, pk):
        remision = get_object_or_404(RemisionHerramientaContratista, pk=pk)
        form = CerrarRemisionContratistaForm(request.POST)
        if form.is_valid():
            try:
                cerrar_remision_contratista(
                    remision=remision,
                    numero_acta_cierre=form.cleaned_data["numero_acta_cierre"],
                    usuario=request.user,
                )
                messages.success(request, f"Remisión {remision.numero_remision} cerrada con acta {remision.numero_acta_cierre}.")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        else:
            messages.error(request, "Ingresa un número de acta válido.")
        return redirect("core:remision_contratista_detail", pk=pk)


class CostoMontajeListCreateView(RoleRequiredMixin, ListView):
    model = CostoMontajeContratista
    template_name = "core/planta/costo_montaje_list.html"
    context_object_name = "costos_montaje"
    allowed_roles = ROLES_COSTOS_CAMPO

    def get_queryset(self):
        return CostoMontajeContratista.objects.select_related("orden", "contratista", "registrado_por")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "total_montaje": CostoMontajeContratista.objects.aggregate(s=Sum("costo_mano_obra"))["s"] or Decimal("0.00"),
                "puede_registrar": user.is_superuser or user.rol in ROLES_PLANTA_EDIT,
                "form": kwargs.get("form") or CostoMontajeForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_PLANTA_EDIT):
            raise PermissionDenied("Solo Supervisor de Producción o Administrador pueden registrar costos de montaje.")
        form = CostoMontajeForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                c = registrar_costo_montaje(
                    orden=cd["orden"],
                    contratista=cd["contratista"],
                    fecha_actividad=cd["fecha_actividad"],
                    concepto=cd["concepto"],
                    costo_mano_obra=cd["costo_mano_obra"],
                    documento_soporte=cd["documento_soporte"],
                    registrado_por=request.user,
                )
                messages.success(
                    request,
                    f"Costo de montaje (${c.costo_mano_obra:,.0f}) imputado automáticamente a {c.orden.codigo_op}.",
                )
                return redirect("core:costo_montaje_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class ReclamoNoCalidadListCreateView(RoleRequiredMixin, ListView):
    model = ReclamoNoCalidad
    template_name = "core/planta/reclamo_list.html"
    context_object_name = "reclamos"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        return ReclamoNoCalidad.objects.select_related(
            "orden", "pieza", "contratista_reporta", "autorizado_material_por", "movimiento_material_extra"
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "puede_registrar": user.is_superuser or user.rol in ROLES_PLANTA_EDIT,
                "puede_autorizar_mp": user.is_superuser or user.rol in ROLES_AUTORIZACION,
                "ver_costos": user.is_superuser or user.rol != Usuario.Rol.ALMACENISTA,
                "form": kwargs.get("form") or ReclamoNoCalidadForm(),
                "auth_mp_form": kwargs.get("auth_mp_form") or AutorizarMaterialReprocesoForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_PLANTA_EDIT):
            raise PermissionDenied("Solo Supervisor de Producción o Administrador pueden registrar reclamos de no calidad.")
        form = ReclamoNoCalidadForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                rec = registrar_reclamo_no_calidad(
                    orden=cd["orden"],
                    fecha_reclamo=cd["fecha_reclamo"],
                    descripcion_defecto=cd["descripcion_defecto"],
                    costo_mano_obra_reproceso=cd["costo_mano_obra_reproceso"],
                    requiere_material_extra=False,
                    usuario=request.user,
                    pieza=cd["pieza"],
                    contratista_reporta=cd["contratista_reporta"],
                )
                messages.warning(
                    request,
                    f"Reclamo #{rec.pk} registrado en {rec.orden.codigo_op} (Costo reproceso: ${rec.costo_total_reproceso:,.0f}).",
                )
                return redirect("core:reclamo_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class ReclamoAutorizarMaterialView(RoleRequiredMixin, View):
    allowed_roles = ROLES_AUTORIZACION

    def post(self, request, pk):
        reclamo = get_object_or_404(ReclamoNoCalidad, pk=pk)
        form = AutorizarMaterialReprocesoForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                autorizar_material_extra_reproceso(
                    reclamo=reclamo,
                    material_insumo=cd["material_insumo"],
                    cantidad=cd["cantidad"],
                    numero_nota_descuento=cd["numero_nota_descuento"],
                    autorizado_por=request.user,
                    observaciones=cd["observaciones"],
                )
                messages.success(
                    request,
                    f"Material adicional autorizado y descontado del Kardex para el reclamo #{reclamo.pk}.",
                )
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        else:
            messages.error(request, "Revisa los campos de la nota de descuento de material.")
        return redirect("core:reclamo_list")


class ReclamoCambiarEstadoView(RoleRequiredMixin, View):
    allowed_roles = ROLES_COSTOS_CAMPO

    def post(self, request, pk):
        reclamo = get_object_or_404(ReclamoNoCalidad, pk=pk)
        nuevo_est = request.POST.get("estado", "").strip()
        if nuevo_est in ("ABIERTO", "EN_REPROCESO", "CERRADO"):
            reclamo.estado = nuevo_est
            reclamo.save(update_fields=["estado", "actualizado_en"])
            registrar_auditoria(
                request.user, "PLANTA", "ACTUALIZAR_RECLAMO", "ReclamoNoCalidad", reclamo.pk, {"estado": nuevo_est}
            )
            messages.success(request, f"Reclamo #{reclamo.pk} actualizado a '{reclamo.get_estado_display()}'.")
        return redirect("core:reclamo_list")
