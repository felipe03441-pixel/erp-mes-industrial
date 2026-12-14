from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F, Q
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.views.generic import CreateView, ListView, UpdateView

from .forms_inventario import (
    AjusteConteoFisicoForm,
    CatalogoMaterialForm,
    DespieceBOMForm,
    HomologacionCodigoForm,
    MovimientoInventarioForm,
)
from .mixins import RoleRequiredMixin
from .models import (
    AjusteConteoFisico,
    CatalogoMaterial,
    DespieceBOM,
    HomologacionCodigo,
    MovimientoInventario,
    Usuario,
)
from .services import (
    aplicar_ajuste_conteo_fisico,
    registrar_auditoria,
    registrar_movimiento_kardex,
)

ROLES_TODOS = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)
ROLES_EDICION_CATALOGO = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)
ROLES_EDICION_BOM = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)
ROLES_MOVIMIENTOS_KARDEX = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.ALMACENISTA,
)


class MaterialListView(RoleRequiredMixin, ListView):
    model = CatalogoMaterial
    template_name = "core/inventario/material_list.html"
    context_object_name = "materiales"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        qs = CatalogoMaterial.objects.con_saldo_kardex().prefetch_related("codigos_antiguos")
        cat = self.request.GET.get("categoria", "").strip()
        q = self.request.GET.get("q", "").strip()
        solo_alerta = self.request.GET.get("solo_alerta") == "1"

        if cat:
            qs = qs.filter(categoria=cat)
        if q:
            qs = qs.filter(
                Q(codigo_nuevo__icontains=q)
                | Q(descripcion__icontains=q)
                | Q(codigos_antiguos__codigo_antiguo__icontains=q)
            ).distinct()
        if solo_alerta:
            qs = qs.filter(stock_minimo__gt=0, saldo_actual__lt=F("stock_minimo"))
        return qs.order_by("codigo_nuevo")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "categorias": CatalogoMaterial.Categoria.choices,
                "categoria_sel": self.request.GET.get("categoria", "").strip(),
                "q": self.request.GET.get("q", "").strip(),
                "solo_alerta": self.request.GET.get("solo_alerta") == "1",
                "puede_editar": user.is_superuser or user.rol in ROLES_EDICION_CATALOGO,
                "ver_costos": user.is_superuser or user.rol != Usuario.Rol.ALMACENISTA,
            }
        )
        return ctx


class MaterialCreateView(RoleRequiredMixin, CreateView):
    model = CatalogoMaterial
    form_class = CatalogoMaterialForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:material_list")
    allowed_roles = ROLES_EDICION_CATALOGO

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update({"titulo": "Nuevo Material / Producto en Catálogo", "url_volver": reverse("core:material_list")})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(
            self.request.user, "INVENTARIO", "CREAR", "CatalogoMaterial", self.object.pk, {"codigo": self.object.codigo_nuevo}
        )
        messages.success(self.request, f"Material '{self.object.codigo_nuevo}' creado correctamente.")
        return resp


class MaterialUpdateView(RoleRequiredMixin, UpdateView):
    model = CatalogoMaterial
    form_class = CatalogoMaterialForm
    template_name = "core/form_generico.html"
    success_url = reverse_lazy("core:material_list")
    allowed_roles = ROLES_EDICION_CATALOGO

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "titulo": f"Editar Material — {self.object.codigo_nuevo}",
                "url_volver": reverse("core:material_list"),
            }
        )
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(
            self.request.user, "INVENTARIO", "EDITAR", "CatalogoMaterial", self.object.pk, {"codigo": self.object.codigo_nuevo}
        )
        messages.success(self.request, f"Material '{self.object.codigo_nuevo}' actualizado.")
        return resp


class HomologacionListCreateView(RoleRequiredMixin, ListView):
    model = HomologacionCodigo
    template_name = "core/inventario/homologacion_list.html"
    context_object_name = "homologaciones"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        qs = HomologacionCodigo.objects.select_related("material").order_by("codigo_antiguo")
        q = self.request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(codigo_antiguo__icontains=q)
                | Q(material__codigo_nuevo__icontains=q)
                | Q(material__descripcion__icontains=q)
            )
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "q": self.request.GET.get("q", "").strip(),
                "puede_editar": user.is_superuser or user.rol in ROLES_EDICION_CATALOGO,
                "form": kwargs.get("form") or HomologacionCodigoForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_EDICION_CATALOGO):
            raise PermissionDenied("No tienes permisos para registrar homologaciones de códigos.")
        form = HomologacionCodigoForm(request.POST)
        if form.is_valid():
            obj = form.save()
            registrar_auditoria(
                request.user,
                "INVENTARIO",
                "HOMOLOGAR_CODIGO",
                "HomologacionCodigo",
                obj.pk,
                {"antiguo": obj.codigo_antiguo, "nuevo": obj.material.codigo_nuevo},
            )
            messages.success(request, f"Código '{obj.codigo_antiguo}' homologado a '{obj.material.codigo_nuevo}'.")
            return redirect("core:homologacion_list")
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class BOMListCreateView(RoleRequiredMixin, ListView):
    model = DespieceBOM
    template_name = "core/inventario/bom_list.html"
    context_object_name = "reglas_bom"
    allowed_roles = (
        Usuario.Rol.ADMINISTRADOR,
        Usuario.Rol.SUPERVISOR_PRODUCCION,
        Usuario.Rol.GERENCIA_COMERCIAL,
    )

    def get_queryset(self):
        qs = DespieceBOM.objects.select_related("producto_terminado", "insumo").order_by(
            "producto_terminado__codigo_nuevo", "insumo__codigo_nuevo"
        )
        pt_id = self.request.GET.get("pt", "").strip()
        if pt_id.isdigit():
            qs = qs.filter(producto_terminado_id=int(pt_id))
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "productos_pt": CatalogoMaterial.objects.filter(
                    categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO, activo=True
                ).order_by("codigo_nuevo"),
                "pt_sel": self.request.GET.get("pt", "").strip(),
                "puede_editar": user.is_superuser or user.rol in ROLES_EDICION_BOM,
                "form": kwargs.get("form") or DespieceBOMForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_EDICION_BOM):
            raise PermissionDenied("Solo Administrador o Supervisor de Producción pueden editar el BOM.")
        form = DespieceBOMForm(request.POST)
        if form.is_valid():
            obj = form.save()
            registrar_auditoria(
                request.user,
                "INVENTARIO",
                "CREAR_BOM",
                "DespieceBOM",
                obj.pk,
                {"pt": obj.producto_terminado.codigo_nuevo, "insumo": obj.insumo.codigo_nuevo},
            )
            messages.success(
                request,
                f"Regla BOM agregada: {obj.producto_terminado.codigo_nuevo} <- {obj.insumo.codigo_nuevo}.",
            )
            return redirect("core:bom_list")
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class KardexListCreateView(RoleRequiredMixin, ListView):
    model = MovimientoInventario
    template_name = "core/inventario/kardex_list.html"
    context_object_name = "movimientos"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        qs = MovimientoInventario.objects.select_related("material", "orden", "registrado_por")
        mat_id = self.request.GET.get("material", "").strip()
        tipo = self.request.GET.get("tipo", "").strip()
        if mat_id.isdigit():
            qs = qs.filter(material_id=int(mat_id))
        if tipo:
            qs = qs.filter(tipo_movimiento=tipo)
        return qs[:200]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "materiales_filtro": CatalogoMaterial.objects.filter(activo=True).order_by("codigo_nuevo"),
                "tipos_movimiento": MovimientoInventario.TipoMovimiento.choices,
                "mat_sel": self.request.GET.get("material", "").strip(),
                "tipo_sel": self.request.GET.get("tipo", "").strip(),
                "puede_registrar": user.is_superuser or user.rol in ROLES_MOVIMIENTOS_KARDEX,
                "ver_costos": user.is_superuser or user.rol != Usuario.Rol.ALMACENISTA,
                "form": kwargs.get("form") or MovimientoInventarioForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_MOVIMIENTOS_KARDEX):
            raise PermissionDenied("Solo Almacenista o Administrador pueden registrar movimientos de Kardex.")
        form = MovimientoInventarioForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                mov = registrar_movimiento_kardex(
                    numero_documento=cd["numero_documento"],
                    fecha_movimiento=cd["fecha_movimiento"],
                    material=cd["material"],
                    tipo_movimiento=cd["tipo_movimiento"],
                    cantidad=cd["cantidad"],
                    costo_unitario=cd["costo_unitario"] if cd["costo_unitario"] is not None else cd["material"].costo_referencia,
                    registrado_por=request.user,
                    orden=cd["orden"],
                    observaciones=cd["observaciones"],
                )
                messages.success(
                    request,
                    f"Movimiento '{mov.numero_documento}' registrado en Kardex para {mov.material.codigo_nuevo}.",
                )
                return redirect("core:kardex_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class ConteoFisicoListCreateView(RoleRequiredMixin, ListView):
    model = AjusteConteoFisico
    template_name = "core/inventario/conteo_list.html"
    context_object_name = "actas"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        return AjusteConteoFisico.objects.select_related(
            "material", "movimiento_generado", "registrado_por"
        ).order_by("-fecha_conteo", "-id")[:100]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx.update(
            {
                "puede_registrar": user.is_superuser or user.rol in ROLES_MOVIMIENTOS_KARDEX,
                "form": kwargs.get("form") or AjusteConteoFisicoForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_MOVIMIENTOS_KARDEX):
            raise PermissionDenied("Solo Almacenista o Administrador pueden aplicar ajustes por conteo físico.")
        form = AjusteConteoFisicoForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                acta = aplicar_ajuste_conteo_fisico(
                    codigo_acta=cd["codigo_acta"],
                    fecha_conteo=cd["fecha_conteo"],
                    material=cd["material"],
                    cantidad_fisica_contada=cd["cantidad_fisica_contada"],
                    motivo=cd["motivo"],
                    registrado_por=request.user,
                )
                messages.success(
                    request,
                    f"Acta '{acta.codigo_acta}' aplicada: saldo previo {acta.saldo_sistema_previo} -> contado {acta.cantidad_fisica_contada} (diferencia {acta.diferencia_aplicada:+}).",
                )
                return redirect("core:conteo_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))
