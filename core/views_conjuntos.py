import re
from collections import OrderedDict
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from .forms_conjuntos import ComponenteConjuntoForm, ConjuntoForm
from .mixins import RoleRequiredMixin
from .models import (
    AsignacionPlanta,
    CatalogoMaterial,
    ComponenteConjunto,
    Conjunto,
    DetalleRemisionDespacho,
    ItemOrdenProduccion,
    OrdenProduccion,
    RemisionDespacho,
    Usuario,
)
from .services import obtener_costo_unitario_bom_producto, registrar_auditoria
from .services_produccion import (
    ajustar_cantidad_item_orden,
    eliminar_item_orden,
    explotar_conjunto_en_orden,
    registrar_produccion_item,
)

ROLES_TODOS = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.GERENCIA_COMERCIAL,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)
ROLES_GESTION_CONJUNTOS = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)
ROLES_MODIFICAR_OP = (Usuario.Rol.ADMINISTRADOR,)
ROLES_REPORTAR_PRODUCCION = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
)
ROLES_EXPLOTAR_REMISION = (
    Usuario.Rol.ADMINISTRADOR,
    Usuario.Rol.SUPERVISOR_PRODUCCION,
    Usuario.Rol.ALMACENISTA,
)


def parse_decimal_seguro(valor, default="0") -> Decimal:
    if valor is None or str(valor).strip() == "":
        return Decimal(default)
    if isinstance(valor, (int, float, Decimal)):
        return Decimal(str(valor))
    s = str(valor).strip().replace("$", "").replace(" ", "")
    if "." in s and "," in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        return Decimal(s)
    except InvalidOperation:
        raise ValueError(f"Cantidad numérica inválida: '{valor}'")


def calcular_costo_unitario_producto(material: CatalogoMaterial) -> Decimal:
    return obtener_costo_unitario_bom_producto(material)


class PermisoVerConjuntosMixin(RoleRequiredMixin):
    allowed_roles = ROLES_TODOS


class PermisoGestionarConjuntosMixin(RoleRequiredMixin):
    allowed_roles = ROLES_GESTION_CONJUNTOS


class PermisoModificarOrdenMixin(RoleRequiredMixin):
    """Solo el Administrador puede modificar la OP (explotar conjuntos, ajustar o quitar ítems)."""

    allowed_roles = ROLES_MODIFICAR_OP


class PermisoReportarProduccionMixin(RoleRequiredMixin):
    """Supervisor de Producción y Administrador pueden reportar avance de fabricación."""

    allowed_roles = ROLES_REPORTAR_PRODUCCION


class PermisoExplotarRemisionMixin(RoleRequiredMixin):
    allowed_roles = ROLES_EXPLOTAR_REMISION


class ConjuntoListView(PermisoVerConjuntosMixin, ListView):
    model = Conjunto
    template_name = "core/inventario/conjunto_list.html"
    context_object_name = "conjuntos"

    def get_queryset(self):
        return Conjunto.objects.annotate(num_componentes=Count("componentes")).order_by("codigo")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        u = self.request.user
        ctx["puede_gestionar"] = u.is_superuser or u.rol in ROLES_GESTION_CONJUNTOS
        return ctx


class ConjuntoCreateView(PermisoGestionarConjuntosMixin, CreateView):
    model = Conjunto
    form_class = ConjuntoForm
    template_name = "core/form_generico.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["titulo"] = "Nuevo Conjunto (Kit / Plantilla BOM)"
        ctx["url_volver"] = reverse_lazy("core:conjunto_list")
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(
            self.request.user,
            "INVENTARIO",
            "CREAR_CONJUNTO",
            "Conjunto",
            self.object.pk,
            {"codigo": self.object.codigo, "nombre": self.object.nombre},
        )
        messages.success(
            self.request,
            f"Conjunto '{self.object.codigo} - {self.object.nombre}' creado. Agrega ahora sus componentes del catálogo.",
        )
        return resp

    def get_success_url(self):
        return reverse("core:conjunto_detail", kwargs={"pk": self.object.pk})


class ConjuntoUpdateView(PermisoGestionarConjuntosMixin, UpdateView):
    model = Conjunto
    form_class = ConjuntoForm
    template_name = "core/form_generico.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["titulo"] = f"Editar Conjunto — {self.object.codigo}"
        ctx["url_volver"] = reverse("core:conjunto_detail", kwargs={"pk": self.object.pk})
        return ctx

    def form_valid(self, form):
        resp = super().form_valid(form)
        registrar_auditoria(
            self.request.user,
            "INVENTARIO",
            "EDITAR_CONJUNTO",
            "Conjunto",
            self.object.pk,
            {"codigo": self.object.codigo, "activo": self.object.activo},
        )
        messages.success(self.request, f"Conjunto '{self.object.codigo}' actualizado.")
        return resp

    def get_success_url(self):
        return reverse("core:conjunto_detail", kwargs={"pk": self.object.pk})


class ConjuntoDetailView(PermisoVerConjuntosMixin, DetailView):
    model = Conjunto
    template_name = "core/inventario/conjunto_detail.html"
    context_object_name = "conjunto"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        u = self.request.user
        ctx["puede_gestionar"] = u.is_superuser or u.rol in ROLES_GESTION_CONJUNTOS
        ctx["componentes"] = (
            self.object.componentes.select_related("material").order_by("material__codigo_nuevo")
        )
        ctx["form_componente"] = kwargs.get("form_componente") or ComponenteConjuntoForm()
        return ctx

    def post(self, request, *args, **kwargs):
        u = request.user
        if not (u.is_superuser or u.rol in ROLES_GESTION_CONJUNTOS):
            raise PermissionDenied("No tienes permisos para modificar los componentes del conjunto.")

        self.object = self.get_object()
        form = ComponenteConjuntoForm(request.POST)
        if form.is_valid():
            mat = form.cleaned_data["material"]
            comp, created = ComponenteConjunto.objects.update_or_create(
                conjunto=self.object,
                material=mat,
                defaults={
                    "cantidad_base": form.cleaned_data["cantidad_base"],
                    "cantidad_fija": form.cleaned_data["cantidad_fija"],
                    "observaciones": form.cleaned_data["observaciones"],
                },
            )
            accion = "agregado" if created else "actualizado"
            registrar_auditoria(
                request.user,
                "INVENTARIO",
                "GUARDAR_COMPONENTE_CONJUNTO",
                "ComponenteConjunto",
                comp.pk,
                {
                    "conjunto": self.object.codigo,
                    "material": mat.codigo_nuevo,
                    "cantidad_base": str(comp.cantidad_base),
                    "cantidad_fija": str(comp.cantidad_fija),
                },
            )
            messages.success(request, f"Componente {mat.codigo_nuevo} {accion} en {self.object.codigo}.")
            return redirect("core:conjunto_detail", pk=self.object.pk)

        return self.render_to_response(self.get_context_data(form_componente=form))


class ComponenteConjuntoDeleteView(PermisoGestionarConjuntosMixin, View):
    def post(self, request, pk, comp_pk):
        conjunto = get_object_or_404(Conjunto, pk=pk)
        comp = get_object_or_404(ComponenteConjunto, pk=comp_pk, conjunto=conjunto)
        cod_mat = comp.material.codigo_nuevo
        comp_id = comp.pk
        comp.delete()
        registrar_auditoria(
            request.user,
            "INVENTARIO",
            "ELIMINAR_COMPONENTE_CONJUNTO",
            "ComponenteConjunto",
            comp_id,
            {"conjunto": conjunto.codigo, "material": cod_mat},
        )
        messages.info(request, f"Componente {cod_mat} retirado de {conjunto.codigo}.")
        return redirect("core:conjunto_detail", pk=conjunto.pk)


class ExplotarConjuntoOrdenView(PermisoModificarOrdenMixin, View):
    """Explota un Conjunto maestro en ítems reales de la OP (solo Administrador)."""

    def post(self, request, pk):
        orden = get_object_or_404(OrdenProduccion, pk=pk)
        conjunto_id = request.POST.get("conjunto")
        cantidad_raw = request.POST.get("cantidad") or "1"
        motivo = (request.POST.get("motivo") or "").strip()

        if not conjunto_id:
            messages.error(request, "Debes seleccionar un Conjunto para explotar.")
            return redirect("core:orden_detail", pk=orden.pk)

        conjunto = get_object_or_404(Conjunto, pk=conjunto_id, activo=True)
        try:
            cantidad_kits = parse_decimal_seguro(cantidad_raw, "0")
            res = explotar_conjunto_en_orden(
                orden=orden,
                conjunto=conjunto,
                cantidad_kits=cantidad_kits,
                motivo=motivo,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Explosión completada: {cantidad_kits} × '{conjunto.codigo} - {conjunto.nombre}' -> "
                f"{res['creados']} ítems agregados y {res['acumulados']} acumulados en {orden.codigo_op} "
                f"(sin duplicar salidas de Kardex ni costos).",
            )
        except (ValueError, ValidationError) as exc:
            msgs = exc.messages if isinstance(exc, ValidationError) else [str(exc)]
            for msg in msgs:
                messages.error(request, msg)
        return redirect("core:orden_detail", pk=orden.pk)


class ItemOrdenAjustarView(PermisoModificarOrdenMixin, View):
    """Ajusta cantidad ofertada de un ítem en una OP activa con motivo y trazabilidad (solo Administrador)."""

    def post(self, request, pk, item_pk):
        orden = get_object_or_404(OrdenProduccion, pk=pk)
        item = get_object_or_404(ItemOrdenProduccion, pk=item_pk, orden=orden)
        motivo = (request.POST.get("motivo") or "").strip()
        try:
            nueva_cant = parse_decimal_seguro(request.POST.get("cantidad_ofertada"), "0")
            item_actualizado = ajustar_cantidad_item_orden(
                item=item,
                nueva_cantidad=nueva_cant,
                motivo=motivo,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Cantidad ofertada de {item_actualizado.producto.codigo_nuevo} ajustada a "
                f"{item_actualizado.cantidad_ofertada} en {orden.codigo_op} (pendiente: {item_actualizado.cantidad_pendiente}).",
            )
        except (ValueError, ValidationError) as exc:
            msgs = exc.messages if isinstance(exc, ValidationError) else [str(exc)]
            for msg in msgs:
                messages.error(request, msg)
        return redirect("core:orden_detail", pk=orden.pk)


class ItemOrdenEliminarView(PermisoModificarOrdenMixin, View):
    """Quita un ítem sin fabricación de una OP activa dejando trazabilidad (solo Administrador)."""

    def post(self, request, pk, item_pk):
        orden = get_object_or_404(OrdenProduccion, pk=pk)
        item = get_object_or_404(ItemOrdenProduccion, pk=item_pk, orden=orden)
        motivo = (request.POST.get("motivo") or "").strip()
        try:
            info = eliminar_item_orden(item=item, motivo=motivo, usuario=request.user)
            messages.info(
                request,
                f"Ítem {info['codigo_producto']} eliminado de {orden.codigo_op} (cambio registrado en historial).",
            )
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)
        return redirect("core:orden_detail", pk=orden.pk)


class ItemOrdenReportarProduccionView(PermisoReportarProduccionMixin, View):
    """Registra avance de fabricación terminada contra la oferta con bloqueo de sobreproducción."""

    def post(self, request, pk, item_pk):
        orden = get_object_or_404(OrdenProduccion, pk=pk)
        item = get_object_or_404(ItemOrdenProduccion, pk=item_pk, orden=orden)

        fecha_raw = (request.POST.get("fecha_reporte") or "").strip()
        asig_id = (request.POST.get("asignacion_planta") or "").strip()
        confirmar_sobre = request.POST.get("confirmar_sobreproduccion") in ("on", "1", "true", "True", "si")
        justif_sobre = (request.POST.get("justificacion_sobreproduccion") or "").strip()
        observaciones = (request.POST.get("observaciones") or "").strip()

        fecha_reporte = None
        if fecha_raw:
            try:
                fecha_reporte = date.fromisoformat(fecha_raw)
            except ValueError:
                messages.error(request, "Fecha de reporte inválida.")
                return redirect("core:orden_detail", pk=orden.pk)

        asignacion = None
        if asig_id.isdigit():
            asignacion = get_object_or_404(AsignacionPlanta, pk=int(asig_id), orden=orden)

        try:
            cant = parse_decimal_seguro(request.POST.get("cantidad_reportada"), "0")
            reporte, item_actualizado = registrar_produccion_item(
                item=item,
                cantidad_reportada=cant,
                fecha_reporte=fecha_reporte,
                asignacion_planta=asignacion,
                confirmar_sobreproduccion=confirmar_sobre,
                justificacion_sobreproduccion=justif_sobre,
                observaciones=observaciones,
                usuario=request.user,
            )
            aviso_sobre = " [Sobreproducción confirmada]" if reporte.es_sobreproduccion_confirmada else ""
            messages.success(
                request,
                f"Producción reportada para {item_actualizado.producto.codigo_nuevo}: +{reporte.cantidad_reportada} "
                f"(Fabricado: {item_actualizado.cantidad_fabricada} / Ofertado: {item_actualizado.cantidad_ofertada} / "
                f"Pendiente: {item_actualizado.cantidad_pendiente}){aviso_sobre}.",
            )
        except (ValueError, ValidationError) as exc:
            msgs = exc.messages if isinstance(exc, ValidationError) else [str(exc)]
            for msg in msgs:
                messages.error(request, msg)
        return redirect("core:orden_detail", pk=orden.pk)


class ExplotarConjuntoRemisionView(PermisoExplotarRemisionMixin, View):
    def post(self, request, pk):
        remision = get_object_or_404(RemisionDespacho, pk=pk)
        if remision.estado not in ("ALISTAMIENTO", "DESPACHO_PARCIAL"):
            messages.error(
                request,
                f"La remisión {remision.numero_remision} está '{remision.get_estado_display()}' y no admite explosión.",
            )
            return redirect("core:remision_detail", pk=remision.pk)

        conjunto_id = request.POST.get("conjunto")
        cantidad_raw = request.POST.get("cantidad") or "1"
        if not conjunto_id:
            messages.error(request, "Debes seleccionar un Conjunto para explotar.")
            return redirect("core:remision_detail", pk=remision.pk)

        conjunto = get_object_or_404(Conjunto, pk=conjunto_id, activo=True)
        try:
            cantidad_kits = parse_decimal_seguro(cantidad_raw, "0")
            if cantidad_kits <= 0:
                raise ValueError("La cantidad debe ser mayor que 0.")
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("core:remision_detail", pk=remision.pk)

        componentes = list(conjunto.componentes.select_related("material").all())
        if not componentes:
            messages.warning(request, f"El conjunto '{conjunto.codigo}' no tiene componentes.")
            return redirect("core:remision_detail", pk=remision.pk)

        creados = 0
        acumulados = 0
        with transaction.atomic():
            for comp in componentes:
                qty_calc = (comp.cantidad_base * cantidad_kits) + (comp.cantidad_fija or Decimal("0"))
                qty_q = qty_calc.quantize(Decimal("0.01"))
                if qty_q <= 0:
                    continue

                det = DetalleRemisionDespacho.objects.filter(
                    remision=remision, material=comp.material
                ).first()
                if det:
                    det.cantidad_solicitada = (det.cantidad_solicitada + qty_q).quantize(Decimal("0.01"))
                    det.save(update_fields=["cantidad_solicitada"])
                    acumulados += 1
                else:
                    DetalleRemisionDespacho.objects.create(
                        remision=remision,
                        material=comp.material,
                        cantidad_solicitada=qty_q,
                        cantidad_despachada=Decimal("0.00"),
                        observacion_linea=f"Explotado de {conjunto.codigo} ({cantidad_kits}x)"[:200],
                    )
                    creados += 1

            registrar_auditoria(
                request.user,
                "LOGISTICA",
                "EXPLOTAR_CONJUNTO_REMISION",
                "RemisionDespacho",
                remision.pk,
                {
                    "remision": remision.numero_remision,
                    "conjunto": conjunto.codigo,
                    "cantidad_kits": str(cantidad_kits),
                    "creados": creados,
                    "acumulados": acumulados,
                },
            )

        messages.success(
            request,
            f"Conjunto '{conjunto.codigo}' ({cantidad_kits}x) explotado en remisión {remision.numero_remision}: "
            f"{creados} líneas agregadas y {acumulados} acumuladas.",
        )
        return redirect("core:remision_detail", pk=remision.pk)


class DescargarPlantillaConjuntosView(PermisoGestionarConjuntosMixin, View):
    def get(self, request):
        wb = Workbook()
        ws = wb.active
        ws.title = "CONJUNTOS"

        headers = [
            "codigo_conjunto",
            "nombre_conjunto",
            "codigo_material",
            "cantidad",
            "cantidad_fija",
            "descripcion_conjunto",
            "observaciones_componente",
        ]
        ws.append(headers)

        header_fill = PatternFill("solid", fgColor="16243B")
        header_font = Font(color="FFFFFF", bold=True, size=10)
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=1, column=col_idx)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        widths = [18, 42, 18, 13, 14, 34, 34]
        for idx, w in enumerate(widths, start=1):
            ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = w
        ws.row_dimensions[1].height = 28
        ws.freeze_panes = "A2"

        ws_ej = wb.create_sheet("EJEMPLO_Y_REGLAS")
        ws_ej.append(headers)
        ws_ej.append([
            "KIT-001", "ANCLAJE ESTRUCTURAL TIPO A", "PT-001", 2, 0,
            "Kit genérico de anclaje estructural", "Barras tensoras"
        ])
        ws_ej.append([
            "KIT-001", "ANCLAJE ESTRUCTURAL TIPO A", "PT-002", 4, 0,
            "", "Placas base"
        ])
        ws_ej.append([
            "KIT-001", "ANCLAJE ESTRUCTURAL TIPO A", "PT-003", 2, 1,
            "", "Soporte de cierre (+1 fijo)"
        ])
        for idx, w in enumerate(widths, start=1):
            ws_ej.column_dimensions[ws_ej.cell(row=1, column=idx).column_letter].width = w

        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        resp = HttpResponse(
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = 'attachment; filename="Plantilla_Conjuntos_Kits.xlsx"'
        return resp


class ImportarConjuntosExcelView(PermisoGestionarConjuntosMixin, View):
    template_name = "core/inventario/importar_conjuntos.html"

    def get(self, request):
        return render(request, self.template_name, {"resultado": None})

    def post(self, request):
        archivo = request.FILES.get("archivo_excel")
        hoja_custom = (request.POST.get("hoja_custom") or "").strip()
        reemplazar_receta = request.POST.get("reemplazar_receta") == "on"

        if not archivo or not archivo.name.lower().endswith(".xlsx"):
            messages.error(request, "Debes subir un archivo válido con extensión .xlsx.")
            return render(request, self.template_name, {"resultado": None})

        try:
            wb = load_workbook(archivo, data_only=True)
            if hoja_custom:
                if hoja_custom not in wb.sheetnames:
                    raise ValueError(
                        f"La hoja '{hoja_custom}' no existe. Disponibles: {', '.join(wb.sheetnames)}"
                    )
                ws = wb[hoja_custom]
            elif "CONJUNTOS" in wb.sheetnames:
                ws = wb["CONJUNTOS"]
            else:
                ws = wb.active
        except Exception as exc:
            messages.error(request, f"No se pudo leer el archivo Excel: {exc}")
            return render(request, self.template_name, {"resultado": None})

        filas = list(ws.iter_rows(values_only=True))
        if len(filas) < 2:
            messages.warning(request, f"La hoja '{ws.title}' no tiene filas debajo del encabezado.")
            return render(request, self.template_name, {"resultado": None})

        headers = [str(c or "").strip().lower() for c in filas[0]]
        col_map = {h: idx for idx, h in enumerate(headers) if h}
        requeridas = ("codigo_conjunto", "nombre_conjunto", "codigo_material", "cantidad")
        faltan_cols = [c for c in requeridas if c not in col_map]
        if faltan_cols:
            messages.error(
                request,
                f"Faltan columnas obligatorias en '{ws.title}': {', '.join(faltan_cols)}.",
            )
            return render(request, self.template_name, {"resultado": None})

        def get_cell(row, name):
            idx = col_map.get(name)
            if idx is None or idx >= len(row):
                return None
            return row[idx]

        # Cruce ESTRICTO contra Catálogo existente (NUNCA crea materiales nuevos)
        catalogo_por_codigo = {
            m.codigo_nuevo.strip().upper(): m
            for m in CatalogoMaterial.objects.all()
        }

        grupos = OrderedDict()
        errores_globales = []

        for num_fila, row in enumerate(filas[1:], start=2):
            if not any(v is not None and str(v).strip() != "" for v in row):
                continue

            cod_conj = str(get_cell(row, "codigo_conjunto") or "").strip().upper()
            nom_conj = str(get_cell(row, "nombre_conjunto") or "").strip()
            cod_mat = str(get_cell(row, "codigo_material") or "").strip().upper()
            cant_raw = get_cell(row, "cantidad")
            fija_raw = get_cell(row, "cantidad_fija")
            desc_conj = str(get_cell(row, "descripcion_conjunto") or "").strip()
            obs_comp = str(get_cell(row, "observaciones_componente") or "").strip()[:200]
            elem_ref = str(get_cell(row, "elemento_en_excel") or "").strip()

            if not cod_conj:
                errores_globales.append(f"Fila {num_fila}: falta 'codigo_conjunto'.")
                continue

            if cod_conj not in grupos:
                grupos[cod_conj] = {
                    "codigo": cod_conj,
                    "nombre": nom_conj,
                    "descripcion": desc_conj,
                    "componentes": [],
                    "seen_mats": set(),
                    "errores": [],
                }
            g = grupos[cod_conj]
            if nom_conj and not g["nombre"]:
                g["nombre"] = nom_conj
            if desc_conj and not g["descripcion"]:
                g["descripcion"] = desc_conj

            if not g["nombre"]:
                g["errores"].append(f"Fila {num_fila} [{cod_conj}]: falta 'nombre_conjunto'.")

            if not cod_mat:
                extra = f" ({elem_ref})" if elem_ref else ""
                g["errores"].append(
                    f"Fila {num_fila} [{cod_conj}]: falta 'codigo_material'{extra}. "
                    f"Crea el material en el Catálogo o asigna su SKU existente."
                )
                continue

            material = catalogo_por_codigo.get(cod_mat)
            if not material:
                extra = f" ({elem_ref})" if elem_ref else ""
                g["errores"].append(
                    f"Fila {num_fila} [{cod_conj}]: el código '{cod_mat}'{extra} NO existe en el Catálogo de Materiales."
                )
                continue

            if cod_mat in g["seen_mats"]:
                g["errores"].append(
                    f"Fila {num_fila} [{cod_conj}]: el código '{cod_mat}' está repetido en el mismo conjunto."
                )
                continue

            try:
                cant = parse_decimal_seguro(cant_raw, "0")
                if cant <= 0:
                    raise ValueError(f"cantidad debe ser mayor a 0 (valor: '{cant_raw}').")
                cant_fija = parse_decimal_seguro(fija_raw, "0")
                if cant_fija < 0:
                    raise ValueError("cantidad_fija no puede ser negativa.")
            except ValueError as exc:
                g["errores"].append(f"Fila {num_fila} [{cod_conj}] ({cod_mat}): {exc}")
                continue

            g["seen_mats"].add(cod_mat)
            g["componentes"].append({
                "fila": num_fila,
                "material": material,
                "cantidad_base": cant.quantize(Decimal("0.0001")),
                "cantidad_fija": cant_fija.quantize(Decimal("0.0001")),
                "observaciones": obs_comp,
            })

        resumen = {
            "hoja": ws.title,
            "conjuntos_creados": 0,
            "conjuntos_actualizados": 0,
            "conjuntos_rechazados": 0,
            "componentes_guardados": 0,
            "errores": list(errores_globales),
            "detalle": [],
        }

        for cod_conj, g in grupos.items():
            if g["errores"] or not g["componentes"]:
                resumen["conjuntos_rechazados"] += 1
                if not g["componentes"] and not g["errores"]:
                    resumen["errores"].append(f"[{cod_conj}]: no tiene componentes válidos.")
                else:
                    resumen["errores"].extend(g["errores"])
                continue

            try:
                with transaction.atomic():
                    conjunto = Conjunto.objects.filter(codigo__iexact=cod_conj).first()
                    if conjunto:
                        conjunto.nombre = g["nombre"]
                        if g["descripcion"]:
                            conjunto.descripcion = g["descripcion"]
                        conjunto.activo = True
                        conjunto.save()
                        if reemplazar_receta:
                            conjunto.componentes.all().delete()
                        resumen["conjuntos_actualizados"] += 1
                        accion = "Actualizado"
                    else:
                        conjunto = Conjunto.objects.create(
                            codigo=cod_conj,
                            nombre=g["nombre"],
                            descripcion=g["descripcion"],
                            activo=True,
                        )
                        resumen["conjuntos_creados"] += 1
                        accion = "Creado"

                    for cdata in g["componentes"]:
                        ComponenteConjunto.objects.update_or_create(
                            conjunto=conjunto,
                            material=cdata["material"],
                            defaults={
                                "cantidad_base": cdata["cantidad_base"],
                                "cantidad_fija": cdata["cantidad_fija"],
                                "observaciones": cdata["observaciones"],
                            },
                        )
                        resumen["componentes_guardados"] += 1

                    resumen["detalle"].append({
                        "codigo": conjunto.codigo,
                        "nombre": conjunto.nombre,
                        "num_componentes": len(g["componentes"]),
                        "accion": accion,
                    })
            except Exception as exc:
                resumen["conjuntos_rechazados"] += 1
                resumen["errores"].append(f"[{cod_conj}]: error al guardar ({exc}).")

        if resumen["conjuntos_creados"] or resumen["conjuntos_actualizados"]:
            registrar_auditoria(
                request.user,
                "INVENTARIO",
                "IMPORTAR_CONJUNTOS_EXCEL",
                "Conjunto",
                "BULK",
                {
                    "hoja": ws.title,
                    "creados": resumen["conjuntos_creados"],
                    "actualizados": resumen["conjuntos_actualizados"],
                    "componentes": resumen["componentes_guardados"],
                },
            )
            messages.success(
                request,
                f"Importación completada: {resumen['conjuntos_creados']} conjuntos creados, "
                f"{resumen['conjuntos_actualizados']} actualizados ({resumen['componentes_guardados']} componentes) "
                f"y {resumen['conjuntos_rechazados']} rechazados por códigos faltantes o errores.",
            )
        elif resumen["errores"]:
            messages.warning(
                request,
                "Ningún conjunto se guardó porque todos tienen códigos faltantes en el Catálogo o errores. Revisa el detalle abajo.",
            )
        else:
            messages.info(request, "No se encontraron conjuntos para importar.")

        return render(request, self.template_name, {"resultado": resumen})
