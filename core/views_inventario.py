import json
from decimal import Decimal
from pathlib import Path
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import CreateView, ListView, UpdateView

from .forms_inventario import (
    AjusteConteoFisicoForm,
    AsignarRetalOrdenForm,
    CatalogoMaterialForm,
    DespieceBOMForm,
    DespiecePTFormSet,
    HomologacionCodigoForm,
    MovimientoInventarioForm,
    RegistrarRetalForm,
)
from .mixins import RoleRequiredMixin
from .models import (
    AjusteConteoFisico,
    CatalogoMaterial,
    DespieceBOM,
    HomologacionCodigo,
    MovimientoInventario,
    OrdenProduccion,
    RetalMaterial,
    Usuario,
)
from .services import (
    aplicar_ajuste_conteo_fisico,
    obtener_costo_unitario_bom_producto,
    registrar_auditoria,
    registrar_movimiento_kardex,
)
from .services_retales import (
    asignar_retal_a_orden,
    marcar_retal_merma_chatarra,
    registrar_corte_y_retal,
)
from .templatetags.moneda import formatear_cop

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
ROLES_VER_BOM = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.GERENCIA_COMERCIAL,
)
ROLES_EDICION_BOM = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)
ROLES_MOVIMIENTOS_KARDEX = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.ALMACENISTA,
)
ROLES_OPERACION_RETALES = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)
ROLES_MERMA_RETALES = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.GERENCIA_COMERCIAL,
)


class MaterialListView(RoleRequiredMixin, ListView):
    model = CatalogoMaterial
    template_name = "core/inventario/material_list.html"
    context_object_name = "materiales"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        qs = (
            CatalogoMaterial.objects.con_saldo_kardex()
            .annotate(num_insumos_bom=Count("bom_componentes", distinct=True))
            .prefetch_related("codigos_antiguos")
        )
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
                "puede_ver_bom": user.is_superuser or user.rol in ROLES_VER_BOM,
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
            self.request.user,
            "INVENTARIO",
            "CREAR",
            "CatalogoMaterial",
            self.object.pk,
            {
                "codigo": self.object.codigo_nuevo,
                "tiene_plano": self.object.tiene_plano,
                "version_plano": self.object.version_plano,
            },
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
            self.request.user,
            "INVENTARIO",
            "EDITAR",
            "CatalogoMaterial",
            self.object.pk,
            {
                "codigo": self.object.codigo_nuevo,
                "tiene_plano": self.object.tiene_plano,
                "version_plano": self.object.version_plano,
            },
        )
        messages.success(self.request, f"Material '{self.object.codigo_nuevo}' actualizado.")
        return resp


CONTENT_TYPES_PLANO = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
}


@method_decorator(xframe_options_sameorigin, name="dispatch")
class VerPlanoMaterialView(RoleRequiredMixin, View):
    """Sirve el plano técnico del material autenticado con soporte para modal (sameorigin) o pestaña nueva."""

    allowed_roles = ROLES_TODOS

    def get(self, request, pk):
        material = get_object_or_404(CatalogoMaterial, pk=pk)
        if not material.tiene_plano or not material.plano_tecnico.storage.exists(material.plano_tecnico.name):
            raise Http404("Este material no tiene un plano técnico adjunto.")

        ext = Path(material.plano_tecnico.name).suffix.lower()
        content_type = CONTENT_TYPES_PLANO.get(ext)
        if not content_type:
            raise Http404("Formato de plano no permitido.")

        filename = Path(material.plano_tecnico.name).name
        resp = FileResponse(material.plano_tecnico.open("rb"), content_type=content_type)
        resp["Content-Disposition"] = f'inline; filename="{filename}"'
        resp["X-Content-Type-Options"] = "nosniff"
        return resp


class ProductoTerminadoDespieceView(RoleRequiredMixin, View):
    """Vista estructurada de detalle y edición (inline formset) de la receta técnica de un Producto Terminado."""

    template_name = "core/inventario/pt_despiece_formset.html"
    allowed_roles = ROLES_VER_BOM

    def _build_context(self, request, pt: CatalogoMaterial, formset):
        reglas = list(
            pt.bom_componentes.select_related("insumo").order_by("orden", "insumo__codigo_nuevo")
        )
        costo_total_teorico = sum((r.subtotal_costo for r in reglas), Decimal("0.00")).quantize(Decimal("0.01"))
        insumos_qs = CatalogoMaterial.objects.filter(
            categoria__in=[
                CatalogoMaterial.Categoria.MATERIA_PRIMA,
                CatalogoMaterial.Categoria.TORNILLERIA,
                CatalogoMaterial.Categoria.CONSUMIBLE,
            ],
            activo=True,
        ).exclude(pk=pt.pk)
        insumos_meta = {
            str(m.pk): {
                "costo": float(m.costo_unitario_consumo),
                "unidad": m.unidad_consumo_efectiva,
                "unidad_compra": m.get_unidad_compra_display(),
                "longitud": float(m.longitud_o_cantidad_comercial),
            }
            for m in insumos_qs
        }
        puede_editar = request.user.is_superuser or request.user.rol in ROLES_EDICION_BOM
        return {
            "pt": pt,
            "reglas": reglas,
            "formset": formset,
            "costo_total_teorico": costo_total_teorico,
            "insumos_meta_json": json.dumps(insumos_meta),
            "puede_editar": puede_editar,
        }

    def get(self, request, pk):
        pt = get_object_or_404(CatalogoMaterial, pk=pk)
        if pt.categoria != CatalogoMaterial.Categoria.PRODUCTO_TERMINADO:
            messages.warning(
                request,
                f"El material '{pt.codigo_nuevo}' no pertenece a la categoría Producto Terminado.",
            )
            return redirect("core:material_list")
        formset = DespiecePTFormSet(instance=pt, prefix="bom")
        return render(request, self.template_name, self._build_context(request, pt, formset))

    def post(self, request, pk):
        if not (request.user.is_superuser or request.user.rol in ROLES_EDICION_BOM):
            raise PermissionDenied("Solo Administrador o Supervisor de Producción pueden editar el despiece técnico.")
        pt = get_object_or_404(CatalogoMaterial, pk=pk)
        if pt.categoria != CatalogoMaterial.Categoria.PRODUCTO_TERMINADO:
            messages.error(request, "Solo se puede configurar despiece técnico en Productos Terminados.")
            return redirect("core:material_list")

        formset = DespiecePTFormSet(request.POST, instance=pt, prefix="bom")
        if formset.is_valid():
            try:
                with transaction.atomic():
                    formset.save()
                    nuevo_costo = obtener_costo_unitario_bom_producto(pt)
                    registrar_auditoria(
                        request.user,
                        "INVENTARIO",
                        "EDITAR_DESPIECE_PT",
                        "CatalogoMaterial",
                        pt.pk,
                        {
                            "producto_terminado": pt.codigo_nuevo,
                            "num_insumos": pt.bom_componentes.count(),
                            "costo_teorico_bom": str(nuevo_costo),
                        },
                    )
                messages.success(
                    request,
                    f"Despiece técnico de {pt.codigo_nuevo} guardado. Costo teórico de fabricación: {formatear_cop(nuevo_costo)} "
                    f"(las órdenes ya creadas conservan su snapshot).",
                )
                return redirect("core:material_despiece", pk=pt.pk)
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        return render(request, self.template_name, self._build_context(request, pt, formset))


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
    allowed_roles = ROLES_VER_BOM

    def get_queryset(self):
        qs = DespieceBOM.objects.select_related("producto_terminado", "insumo").order_by(
            "producto_terminado__codigo_nuevo", "orden", "insumo__codigo_nuevo"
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
                "retales_disponibles": RetalMaterial.objects.filter(
                    estado=RetalMaterial.Estado.DISPONIBLE,
                    medida_disponible__gt=Decimal("0.0000"),
                )
                .select_related("material", "orden_origen")
                .order_by("material__codigo_nuevo", "medida_disponible")[:15],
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


class RetalListCreateView(RoleRequiredMixin, ListView):
    """Gestión de retales aprovechables (Remnants) con cálculo de costo proporcional y alertas."""

    model = RetalMaterial
    template_name = "core/inventario/retal_list.html"
    context_object_name = "retales"
    allowed_roles = ROLES_TODOS

    def get_queryset(self):
        qs = RetalMaterial.objects.select_related(
            "material", "orden_origen", "orden_destino", "registrado_por"
        )
        est = self.request.GET.get("estado", "").strip()
        mat_id = self.request.GET.get("material", "").strip()
        if est:
            qs = qs.filter(estado=est)
        if mat_id.isdigit():
            qs = qs.filter(material_id=int(mat_id))
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        es_almacen = not user.is_superuser and user.rol == Usuario.Rol.ALMACENISTA
        disponibles = RetalMaterial.objects.filter(estado=RetalMaterial.Estado.DISPONIBLE)
        ctx.update(
            {
                "estados": RetalMaterial.Estado.choices,
                "estado_sel": self.request.GET.get("estado", "").strip(),
                "mat_sel": self.request.GET.get("material", "").strip(),
                "materiales_filtro": CatalogoMaterial.objects.filter(activo=True).order_by("codigo_nuevo"),
                "ordenes_activas": OrdenProduccion.objects.exclude(
                    estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA]
                ).order_by("fecha_compromiso_entrega"),
                "es_almacen": es_almacen,
                "puede_registrar": user.is_superuser or user.rol in ROLES_OPERACION_RETALES,
                "puede_marcar_merma": user.is_superuser or user.rol in ROLES_MERMA_RETALES,
                "count_disponibles": disponibles.count(),
                "valor_disponibles": None
                if es_almacen
                else sum((r.costo_proporcional for r in disponibles), Decimal("0.00")),
                "form": kwargs.get("form") or RegistrarRetalForm(),
                "asignar_form": AsignarRetalOrdenForm(),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if not (request.user.is_superuser or request.user.rol in ROLES_OPERACION_RETALES):
            raise PermissionDenied("No tienes permisos para registrar retales o sobrantes de corte.")
        form = RegistrarRetalForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                res = registrar_corte_y_retal(
                    material=cd["material"],
                    orden_origen=cd["orden_origen"],
                    medida_sobrante=cd["medida_sobrante"],
                    ubicacion_bodega=cd["ubicacion_bodega"],
                    observaciones=cd["observaciones"],
                    usuario=request.user,
                )
                if res["creado"]:
                    ret = res["retal"]
                    messages.success(
                        request,
                        f"Retal '{ret.codigo_retal}' registrado como DISPONIBLE ({ret.medida_disponible} {ret.unidad_consumo}). "
                        f"Valor acreditado a {ret.orden_origen.codigo_op}: {formatear_cop(res['valor_acreditado'])}.",
                    )
                else:
                    messages.warning(
                        request,
                        f"El sobrante ({cd['medida_sobrante']} {cd['material'].unidad_consumo_efectiva}) es menor al umbral mínimo "
                        f"({cd['material'].umbral_minimo_retal}) y se registró como merma cargada a {cd['orden_origen'].codigo_op}.",
                    )
                return redirect("core:retal_list")
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data(form=form))


class RetalAsignarOrdenView(RoleRequiredMixin, View):
    allowed_roles = ROLES_OPERACION_RETALES

    def post(self, request, pk):
        retal = get_object_or_404(RetalMaterial, pk=pk)
        form = AsignarRetalOrdenForm(request.POST)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                res = asignar_retal_a_orden(
                    retal=retal,
                    orden_destino=cd["orden_destino"],
                    medida_a_consumir=cd["medida_a_consumir"],
                    observaciones=cd["observaciones"],
                    usuario=request.user,
                )
                sub = res["subretal_generado"]
                extra = f" Se generó sub-retal {sub.codigo_retal} ({sub.medida_disponible} {sub.unidad_consumo})." if sub else ""
                messages.success(
                    request,
                    f"Retal {retal.codigo_retal} asignado a {cd['orden_destino'].codigo_op} sin descontar material nuevo del Kardex.{extra}",
                )
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
        else:
            messages.error(request, "Revisa la orden destino o medida a consumir del retal.")
        return redirect(request.POST.get("next") or "core:retal_list")


class RetalMarcarMermaView(RoleRequiredMixin, View):
    allowed_roles = ROLES_MERMA_RETALES

    def post(self, request, pk):
        retal = get_object_or_404(RetalMaterial, pk=pk)
        motivo = (request.POST.get("motivo") or "").strip()
        try:
            marcar_retal_merma_chatarra(retal=retal, motivo=motivo, usuario=request.user)
            messages.warning(
                request,
                f"Retal {retal.codigo_retal} marcado como MERMA / CHATARRA (crédito revertido en {retal.orden_origen.codigo_op}).",
            )
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)
        return redirect("core:retal_list")
