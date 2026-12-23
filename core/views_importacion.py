import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views import View
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from .models import (
    CatalogoMaterial,
    DespieceBOM,
    HomologacionCodigo,
    MovimientoInventario,
)
from .services import normalizar_texto_canonico

PREFIJO_A_CATEGORIA = {
    "MP": CatalogoMaterial.Categoria.MATERIA_PRIMA,
    "TOR": CatalogoMaterial.Categoria.TORNILLERIA,
    "PIN": CatalogoMaterial.Categoria.CONSUMIBLE,
    "CON": CatalogoMaterial.Categoria.CONSUMIBLE,
    "MAT": CatalogoMaterial.Categoria.MATERIA_PRIMA,
    "PT": CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
    "EMP": CatalogoMaterial.Categoria.CONSUMIBLE,
    "SRV": CatalogoMaterial.Categoria.SERVICIO,
}

UNIDADES_VALIDAS = {"MT", "UND", "GAL", "KG", "BTO", "LT", "M2", "JGO"}

TIPOS_ENTRADA_VALIDOS = {
    "ENTRADA_COMPRA": MovimientoInventario.TipoMovimiento.ENTRADA_COMPRA,
    "INVENTARIO_INICIAL": MovimientoInventario.TipoMovimiento.INVENTARIO_INICIAL,
}

CATEGORIAS_INSUMO_BOM = {
    CatalogoMaterial.Categoria.MATERIA_PRIMA,
    CatalogoMaterial.Categoria.TORNILLERIA,
    CatalogoMaterial.Categoria.CONSUMIBLE,
}


def siguiente_codigo_por_prefijo(prefijo: str) -> str:
    pref = prefijo.strip().upper()
    patron = re.compile(rf"^{re.escape(pref)}-(\d+)$")
    codigos = CatalogoMaterial.objects.filter(
        codigo_nuevo__istartswith=f"{pref}-"
    ).values_list("codigo_nuevo", flat=True)
    max_num = 0
    for cod in codigos:
        m = patron.match((cod or "").strip().upper())
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"{pref}-{max_num + 1:03d}"


def parse_decimal_cop(valor, default="0") -> Decimal:
    if valor is None or str(valor).strip() == "":
        return Decimal(default)
    if isinstance(valor, (int, float, Decimal)):
        return Decimal(str(valor))
    s = str(valor).strip().replace("$", "").replace(" ", "")
    if s.startswith("="):
        return Decimal(default)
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
        raise ValueError(f"Valor num?rico inv?lido: '{valor}'")


def parse_fecha(valor) -> date:
    if valor is None or str(valor).strip() == "":
        return timezone.localdate()
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    s = str(valor).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Fecha inv?lida '{valor}' (usa AAAA-MM-DD o DD/MM/AAAA)")


class PermisoImportarInventarioMixin(LoginRequiredMixin, UserPassesTestMixin):
    def test_func(self):
        u = self.request.user
        return u.is_superuser or getattr(u, "rol", "") in ("ADMIN", "SUPERVISOR", "ALMACEN")


class PermisoImportarBOMMixin(LoginRequiredMixin, UserPassesTestMixin):
    def test_func(self):
        u = self.request.user
        return u.is_superuser or getattr(u, "rol", "") in ("ADMIN", "SUPERVISOR")


class DescargarPlantillaCatalogoView(PermisoImportarInventarioMixin, View):
    """Genera plantilla Excel (.xlsx) con desplegables para carga masiva de cat?logo y Kardex."""

    def get(self, request):
        wb = Workbook()
        ws = wb.active
        ws.title = "CARGA_CATALOGO"

        headers = [
            "PREFIJO",
            "CODIGO_EXISTENTE",
            "DESCRIPCION",
            "UNIDAD",
            "PESO_UNITARIO_KG",
            "COSTO_UNITARIO",
            "STOCK_MINIMO",
            "CANTIDAD_ENTRADA_KARDEX",
            "NUMERO_FACTURA_O_DOC",
            "TIPO_ENTRADA",
            "FECHA_MOVIMIENTO",
            "OBSERVACIONES",
        ]
        ws.append(headers)

        header_fill = PatternFill("solid", fgColor="16243B")
        header_font = Font(color="FFFFFF", bold=True, size=10)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        widths = [12, 18, 44, 11, 16, 16, 14, 22, 22, 20, 18, 28]
        for idx, w in enumerate(widths, start=1):
            ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = w
        ws.row_dimensions[1].height = 28
        ws.freeze_panes = "A2"

        dv_pref = DataValidation(type="list", formula1='"MP,TOR,PIN,CON,MAT,PT,EMP,SRV"', allow_blank=True)
        dv_und = DataValidation(type="list", formula1='"MT,UND,GAL,KG,BTO,LT,M2,JGO"', allow_blank=True)
        dv_tipo = DataValidation(type="list", formula1='"ENTRADA_COMPRA,INVENTARIO_INICIAL"', allow_blank=True)
        ws.add_data_validation(dv_pref)
        ws.add_data_validation(dv_und)
        ws.add_data_validation(dv_tipo)
        dv_pref.add("A2:A500")
        dv_und.add("D2:D500")
        dv_tipo.add("J2:J500")

        ws_ej = wb.create_sheet("EJEMPLO_Y_GUIA")
        ws_ej.append(headers)
        ws_ej.append([
            "MP", "", "TUBO ESTRUCTURAL 90X50 CAL 2.5MM X 6M", "UND",
            0, 139084, 5, 10, "FE-1001", "ENTRADA_COMPRA",
            timezone.localdate().isoformat(), "Ejemplo: crea MP consecutivo y entra al Kardex"
        ])
        ws_ej.append([
            "TOR", "", "TORNILLO HEX G2 UNC ZINC 1/4 X 1-1/4", "UND",
            0, 77.22, 200, 1000, "FE-2045", "ENTRADA_COMPRA",
            timezone.localdate().isoformat(), "Ejemplo: acepta decimales en costo unitario"
        ])
        ws_ej.append([
            "", "MP-001", "", "MT",
            0, 5379, 0, 175.45, "FE-3010", "ENTRADA_COMPRA",
            timezone.localdate().isoformat(), "Ejemplo: solo carga compra a un codigo ya existente"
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
        resp["Content-Disposition"] = 'attachment; filename="Plantilla_Carga_Catalogo_Kardex.xlsx"'
        return resp


class ImportarCatalogoExcelView(PermisoImportarInventarioMixin, View):
    template_name = "core/inventario/importar_catalogo.html"

    def get(self, request):
        return render(request, self.template_name, {"resultado": None})

    def _seleccionar_hojas(self, wb, modo_hoja: str, hoja_custom: str):
        nombres = wb.sheetnames
        if modo_hoja == "CUSTOM" and hoja_custom:
            if hoja_custom in nombres:
                return [wb[hoja_custom]]
            raise ValueError(f"La hoja '{hoja_custom}' no existe. Hojas disponibles: {', '.join(nombres)}")
        if modo_hoja == "AMBAS_BOM":
            encontradas = [wb[n] for n in ("1_CATALOGO_PT", "2_CATALOGO_INSUMOS") if n in nombres]
            if not encontradas:
                raise ValueError(
                    f"No se encontraron '1_CATALOGO_PT' ni '2_CATALOGO_INSUMOS'. Disponibles: {', '.join(nombres)}"
                )
            return encontradas
        if modo_hoja in ("1_CATALOGO_PT", "2_CATALOGO_INSUMOS", "CARGA_CATALOGO"):
            if modo_hoja in nombres:
                return [wb[modo_hoja]]
            raise ValueError(f"La hoja '{modo_hoja}' no existe en el archivo. Disponibles: {', '.join(nombres)}")
        if "CARGA_CATALOGO" in nombres:
            return [wb["CARGA_CATALOGO"]]
        ambas = [wb[n] for n in ("1_CATALOGO_PT", "2_CATALOGO_INSUMOS") if n in nombres]
        if ambas:
            return ambas
        return [wb.active]

    def post(self, request):
        archivo = request.FILES.get("archivo_excel")
        modo_hoja = (request.POST.get("modo_hoja") or "AUTO").strip()
        hoja_custom = (request.POST.get("hoja_custom") or "").strip()

        if not archivo or not archivo.name.lower().endswith(".xlsx"):
            messages.error(request, "Debes subir un archivo v?lido con extensi?n .xlsx.")
            return render(request, self.template_name, {"resultado": None})

        try:
            wb = load_workbook(archivo, data_only=True)
            hojas = self._seleccionar_hojas(wb, modo_hoja, hoja_custom)
        except Exception as exc:
            messages.error(request, f"No se pudo leer el archivo Excel: {exc}")
            return render(request, self.template_name, {"resultado": None})

        resumen = {
            "hojas_procesadas": [ws.title for ws in hojas],
            "creados": 0,
            "existentes": 0,
            "movimientos": 0,
            "movimientos_omitidos": 0,
            "errores": [],
            "detalle": [],
        }

        for ws in hojas:
            filas = list(ws.iter_rows(values_only=True))
            if len(filas) < 2:
                continue

            headers = [str(c or "").strip().upper() for c in filas[0]]
            col_map = {h: idx for idx, h in enumerate(headers) if h}

            if "DESCRIPCION" not in col_map and "CODIGO_EXISTENTE" not in col_map:
                resumen["errores"].append(
                    f"Hoja '{ws.title}': no coincide con la plantilla (faltan DESCRIPCION / CODIGO_EXISTENTE)."
                )
                continue

            def get_cell(row, name):
                idx = col_map.get(name)
                if idx is None or idx >= len(row):
                    return None
                return row[idx]

            for num_fila, row in enumerate(filas[1:], start=2):
                if not any(v is not None and str(v).strip() != "" for v in row):
                    continue

                try:
                    with transaction.atomic():
                        prefijo = str(get_cell(row, "PREFIJO") or "").strip().upper()
                        cod_exist = str(get_cell(row, "CODIGO_EXISTENTE") or "").strip().upper()
                        descripcion = str(get_cell(row, "DESCRIPCION") or "").strip()
                        unidad = str(get_cell(row, "UNIDAD") or "UND").strip().upper()
                        peso = parse_decimal_cop(get_cell(row, "PESO_UNITARIO_KG"), "0")
                        costo = parse_decimal_cop(get_cell(row, "COSTO_UNITARIO"), "0")
                        stock_min = parse_decimal_cop(get_cell(row, "STOCK_MINIMO"), "0")
                        cant_ent = parse_decimal_cop(get_cell(row, "CANTIDAD_ENTRADA_KARDEX"), "0")
                        num_doc = str(get_cell(row, "NUMERO_FACTURA_O_DOC") or "").strip()
                        tipo_raw = str(get_cell(row, "TIPO_ENTRADA") or "ENTRADA_COMPRA").strip().upper()
                        fecha_mov = parse_fecha(get_cell(row, "FECHA_MOVIMIENTO"))
                        obs = str(get_cell(row, "OBSERVACIONES") or "").strip()
                        cod_siigo = str(get_cell(row, "CODIGO_ANTERIOR_SIIGO") or "").strip().upper()

                        if unidad not in UNIDADES_VALIDAS:
                            raise ValueError(
                                f"Unidad '{unidad}' no v?lida. Usa: {', '.join(sorted(UNIDADES_VALIDAS))}."
                            )

                        material = None
                        accion_mat = ""

                        if cod_exist:
                            material = CatalogoMaterial.objects.filter(
                                codigo_nuevo__iexact=cod_exist
                            ).first()
                            if not material:
                                raise ValueError(f"El c?digo existente '{cod_exist}' no existe en el cat?logo.")
                            resumen["existentes"] += 1
                            accion_mat = "Existente"
                        else:
                            if not descripcion:
                                raise ValueError("Falta la DESCRIPCION del material.")
                            canon = normalizar_texto_canonico(descripcion)
                            material = CatalogoMaterial.objects.filter(descripcion_canonica=canon).first()
                            if material:
                                if costo > 0 and material.costo_referencia == 0:
                                    material.costo_referencia = costo.quantize(Decimal("0.01"))
                                    material.save(update_fields=["costo_referencia"])
                                resumen["existentes"] += 1
                                accion_mat = "Ya exist?a (reutilizado)"
                            else:
                                if prefijo not in PREFIJO_A_CATEGORIA:
                                    raise ValueError(
                                        f"Prefijo '{prefijo}' no v?lido. Usa: {', '.join(PREFIJO_A_CATEGORIA.keys())}."
                                    )
                                nuevo_cod = siguiente_codigo_por_prefijo(prefijo)
                                material = CatalogoMaterial.objects.create(
                                    codigo_nuevo=nuevo_cod,
                                    descripcion=descripcion,
                                    descripcion_canonica=canon,
                                    categoria=PREFIJO_A_CATEGORIA[prefijo],
                                    unidad_medida=unidad,
                                    peso_unitario_kg=max(peso, Decimal("0")).quantize(Decimal("0.001")),
                                    costo_referencia=max(costo, Decimal("0")).quantize(Decimal("0.01")),
                                    stock_minimo=max(stock_min, Decimal("0")).quantize(Decimal("0.01")),
                                    activo=True,
                                )
                                resumen["creados"] += 1
                                accion_mat = "Creado"

                        if cod_siigo and not HomologacionCodigo.objects.filter(
                            codigo_antiguo__iexact=cod_siigo
                        ).exists():
                            HomologacionCodigo.objects.create(
                                codigo_antiguo=cod_siigo,
                                material=material,
                                origen_documento="Importacion Excel Catalogo",
                            )

                        estado_kardex = "Sin movimiento"
                        if cant_ent > 0:
                            if not num_doc:
                                raise ValueError(
                                    "Si digitas CANTIDAD_ENTRADA_KARDEX > 0, debes llenar NUMERO_FACTURA_O_DOC."
                                )
                            tipo_mov = TIPOS_ENTRADA_VALIDOS.get(tipo_raw)
                            if not tipo_mov:
                                raise ValueError("TIPO_ENTRADA debe ser ENTRADA_COMPRA o INVENTARIO_INICIAL.")

                            ya_existe = MovimientoInventario.objects.filter(
                                numero_documento=num_doc,
                                material=material,
                                tipo_movimiento=tipo_mov,
                            ).exists()
                            if ya_existe:
                                resumen["movimientos_omitidos"] += 1
                                estado_kardex = f"Omitido (ya exist?a {num_doc})"
                            else:
                                costo_mov = (
                                    costo.quantize(Decimal("0.01"))
                                    if costo > 0
                                    else material.costo_referencia
                                )
                                MovimientoInventario.objects.create(
                                    numero_documento=num_doc,
                                    fecha_movimiento=fecha_mov,
                                    material=material,
                                    tipo_movimiento=tipo_mov,
                                    cantidad_entrada=cant_ent.quantize(Decimal("0.0001")),
                                    cantidad_salida=Decimal("0.0000"),
                                    costo_unitario=costo_mov,
                                    registrado_por=request.user,
                                    observaciones=obs or "Carga masiva desde Excel",
                                )
                                resumen["movimientos"] += 1
                                estado_kardex = f"+{cant_ent} {material.unidad_medida} ({num_doc})"

                        resumen["detalle"].append({
                            "hoja": ws.title,
                            "fila": num_fila,
                            "codigo": material.codigo_nuevo,
                            "descripcion": material.descripcion,
                            "unidad": material.unidad_medida,
                            "accion": accion_mat,
                            "kardex": estado_kardex,
                        })
                except Exception as exc:
                    resumen["errores"].append(f"[{ws.title}] Fila {num_fila}: {exc}")

        if resumen["creados"] or resumen["movimientos"]:
            messages.success(
                request,
                f"Importaci?n completada ({', '.join(resumen['hojas_procesadas'])}): "
                f"{resumen['creados']} creados, {resumen['existentes']} reutilizados y "
                f"{resumen['movimientos']} entradas al Kardex.",
            )
        elif resumen["errores"]:
            messages.warning(request, "La importaci?n termin? con observaciones. Revisa el detalle abajo.")
        else:
            messages.info(request, "No se encontraron filas nuevas para importar.")

        return render(request, self.template_name, {"resultado": resumen})


class DescargarPlantillaBOMView(PermisoImportarBOMMixin, View):
    """Genera plantilla Excel (.xlsx) para carga masiva de Despiece (BOM)."""

    def get(self, request):
        wb = Workbook()
        ws = wb.active
        ws.title = "3_DESPIECE_BOM_ERP"

        headers = [
            "PRODUCTO_TERMINADO",
            "CODIGO_PT_ERP",
            "INSUMO_DESCRIPCION",
            "CODIGO_INSUMO_ERP",
            "CODIGO_ANTERIOR_SIIGO",
            "CANT_TRAMOS_X_1_PT",
            "MEDIDA_CORTE_MM",
            "TOTAL_MM_X_1_PT",
            "UNIDAD_INSUMO",
            "CANTIDAD_UNITARIA_ERP",
            "REQUIERE_PROCESO_EXTERNO",
            "ESTADO_REVISION",
            "DETALLE_CORTES_Y_NOTAS",
        ]
        ws.append(headers)

        header_fill = PatternFill("solid", fgColor="198754")
        header_font = Font(color="FFFFFF", bold=True, size=10)
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(1, col_idx)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        widths = [34, 15, 42, 17, 22, 16, 16, 16, 14, 20, 22, 24, 38]
        for idx, w in enumerate(widths, start=1):
            ws.column_dimensions[ws.cell(1, idx).column_letter].width = w
        ws.row_dimensions[1].height = 28
        ws.freeze_panes = "A2"

        dv_und = DataValidation(type="list", formula1='"MT,UND,GAL,KG,BTO,LT,M2,JGO"', allow_blank=True)
        dv_proc = DataValidation(type="list", formula1='"GALVANIZADO,ZINCADO,TEMPLADO"', allow_blank=True)
        ws.add_data_validation(dv_und)
        ws.add_data_validation(dv_proc)
        dv_und.add("I2:I500")
        dv_proc.add("K2:K500")

        ws_ej = wb.create_sheet("EJEMPLO_BOM")
        ws_ej.append(headers)
        ws_ej.append([
            'Barra Tensora 1045 LC 5/8" L=5.50m', "",
            'RDO. 15.88mm SAE 1045 CALIBRADO', "MP-002", "MP-EVCALESP-08-0006",
            1, 5500, 5500, "MT", 5.5, "GALVANIZADO", "OK", "Ejemplo: 1 tramo x 5500 mm = 5.5 MT"
        ])
        for idx, w in enumerate(widths, start=1):
            ws_ej.column_dimensions[ws_ej.cell(1, idx).column_letter].width = w

        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        resp = HttpResponse(
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        resp["Content-Disposition"] = 'attachment; filename="Plantilla_Carga_Despiece_BOM.xlsx"'
        return resp


class ImportarBOMExcelView(PermisoImportarBOMMixin, View):
    template_name = "core/inventario/importar_bom.html"

    def get(self, request):
        return render(request, self.template_name, {"resultado": None})

    def _buscar_producto(self, cod_pt: str, desc_pt: str):
        if cod_pt:
            mat = CatalogoMaterial.objects.filter(codigo_nuevo__iexact=cod_pt).first()
            if mat:
                return mat
            hom = HomologacionCodigo.objects.select_related("material").filter(
                codigo_antiguo__iexact=cod_pt
            ).first()
            if hom:
                return hom.material
        if desc_pt:
            canon = normalizar_texto_canonico(desc_pt)
            mat = CatalogoMaterial.objects.filter(
                descripcion_canonica=canon,
                categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            ).first()
            if mat:
                return mat
            mat = CatalogoMaterial.objects.filter(descripcion_canonica=canon).first()
            if mat:
                return mat
        return None

    def _buscar_insumo(self, cod_ins: str, cod_siigo: str, desc_ins: str):
        for cod in (cod_ins, cod_siigo):
            if not cod:
                continue
            mat = CatalogoMaterial.objects.filter(codigo_nuevo__iexact=cod).first()
            if mat:
                return mat
            hom = HomologacionCodigo.objects.select_related("material").filter(
                codigo_antiguo__iexact=cod
            ).first()
            if hom:
                return hom.material
        if desc_ins:
            canon = normalizar_texto_canonico(desc_ins)
            mat = CatalogoMaterial.objects.filter(descripcion_canonica=canon).first()
            if mat:
                return mat
        return None

    def post(self, request):
        archivo = request.FILES.get("archivo_excel")
        hoja_custom = (request.POST.get("hoja_custom") or "").strip()
        actualizar_existentes = request.POST.get("actualizar_existentes") == "on"
        omitir_revisar = request.POST.get("omitir_revisar") == "on"

        if not archivo or not archivo.name.lower().endswith(".xlsx"):
            messages.error(request, "Debes subir un archivo v?lido con extensi?n .xlsx.")
            return render(request, self.template_name, {"resultado": None})

        try:
            wb = load_workbook(archivo, data_only=True)
            if hoja_custom:
                if hoja_custom not in wb.sheetnames:
                    raise ValueError(
                        f"La hoja '{hoja_custom}' no existe. Disponibles: {', '.join(wb.sheetnames)}"
                    )
                ws = wb[hoja_custom]
            elif "3_DESPIECE_BOM_ERP" in wb.sheetnames:
                ws = wb["3_DESPIECE_BOM_ERP"]
            elif "DESPIECE_BOM" in wb.sheetnames:
                ws = wb["DESPIECE_BOM"]
            else:
                ws = wb.active
        except Exception as exc:
            messages.error(request, f"No se pudo leer el archivo Excel: {exc}")
            return render(request, self.template_name, {"resultado": None})

        filas = list(ws.iter_rows(values_only=True))
        if len(filas) < 2:
            messages.warning(request, f"La hoja '{ws.title}' no tiene filas debajo del encabezado.")
            return render(request, self.template_name, {"resultado": None})

        headers = [str(c or "").strip().upper() for c in filas[0]]
        col_map = {h: idx for idx, h in enumerate(headers) if h}

        if not any(k in col_map for k in ("PRODUCTO_TERMINADO", "CODIGO_PT_ERP")):
            messages.error(
                request,
                f"La hoja '{ws.title}' no tiene formato de BOM (faltan PRODUCTO_TERMINADO / CODIGO_PT_ERP).",
            )
            return render(request, self.template_name, {"resultado": None})

        def get_cell(row, *names):
            for n in names:
                idx = col_map.get(n)
                if idx is not None and idx < len(row):
                    val = row[idx]
                    if val is not None and str(val).strip() != "":
                        return val
            return None

        resumen = {
            "hoja": ws.title,
            "creados": 0,
            "actualizados": 0,
            "omitidos": 0,
            "errores": [],
            "detalle": [],
        }

        for num_fila, row in enumerate(filas[1:], start=2):
            if not any(v is not None and str(v).strip() != "" for v in row):
                continue

            try:
                estado_rev = str(get_cell(row, "ESTADO_REVISION") or "").strip()
                if omitir_revisar and estado_rev.upper().startswith("REVISAR"):
                    resumen["omitidos"] += 1
                    continue

                with transaction.atomic():
                    desc_pt = str(get_cell(row, "PRODUCTO_TERMINADO") or "").strip()
                    cod_pt = str(get_cell(row, "CODIGO_PT_ERP") or "").strip().upper()
                    desc_ins = str(get_cell(row, "INSUMO_DESCRIPCION", "INSUMO") or "").strip()
                    cod_ins = str(get_cell(row, "CODIGO_INSUMO_ERP") or "").strip().upper()
                    cod_siigo = str(get_cell(row, "CODIGO_ANTERIOR_SIIGO") or "").strip().upper()
                    med_mm = parse_decimal_cop(get_cell(row, "MEDIDA_CORTE_MM"), "0")
                    total_mm = parse_decimal_cop(get_cell(row, "TOTAL_MM_X_1_PT"), "0")
                    und_hoja = str(get_cell(row, "UNIDAD_INSUMO") or "").strip().upper()
                    cant_raw = get_cell(row, "CANTIDAD_UNITARIA_ERP", "CANTIDAD_UNITARIA")
                    proc = str(get_cell(row, "REQUIERE_PROCESO_EXTERNO") or "").strip().upper()[:40]

                    pt = self._buscar_producto(cod_pt, desc_pt)
                    if not pt:
                        raise ValueError(
                            f"Producto Terminado no encontrado en Cat?logo ('{cod_pt or desc_pt}'). "
                            f"Sube primero la hoja 1_CATALOGO_PT."
                        )
                    if pt.categoria != CatalogoMaterial.Categoria.PRODUCTO_TERMINADO:
                        raise ValueError(
                            f"'{pt.codigo_nuevo}' no tiene categor?a Producto Terminado."
                        )

                    insumo = self._buscar_insumo(cod_ins, cod_siigo, desc_ins)
                    if not insumo:
                        raise ValueError(
                            f"Insumo no encontrado en Cat?logo ('{cod_ins or cod_siigo or desc_ins}'). "
                            f"Sube primero la hoja 2_CATALOGO_INSUMOS."
                        )
                    if insumo.categoria not in CATEGORIAS_INSUMO_BOM:
                        raise ValueError(
                            f"El insumo '{insumo.codigo_nuevo}' tiene categor?a '{insumo.get_categoria_display()}' "
                            f"(solo se permiten Materia Prima, Torniller?a o Consumible)."
                        )
                    if pt.pk == insumo.pk:
                        raise ValueError("Un producto no puede ser insumo de s? mismo.")

                    cant = parse_decimal_cop(cant_raw, "0")
                    if cant <= 0 and total_mm > 0:
                        u_calc = und_hoja or insumo.unidad_medida
                        divisor = Decimal("6000") if u_calc == "UND" else Decimal("1000")
                        cant = (total_mm / divisor).quantize(Decimal("0.0001"))

                    if cant <= 0:
                        raise ValueError(
                            f"Cantidad unitaria es 0 para {pt.codigo_nuevo} <- {insumo.codigo_nuevo} "
                            f"(completa esta fila en Excel antes de importarla)."
                        )

                    cant_q = cant.quantize(Decimal("0.0001"))
                    med_q = max(med_mm, Decimal("0")).quantize(Decimal("0.01"))

                    existente = DespieceBOM.objects.filter(
                        producto_terminado=pt,
                        insumo=insumo,
                    ).first()

                    if existente:
                        if actualizar_existentes:
                            existente.cantidad_unitaria = cant_q
                            existente.medida_corte_mm = med_q
                            existente.requiere_proceso_externo = proc
                            existente.save()
                            resumen["actualizados"] += 1
                            accion = "Actualizado"
                        else:
                            resumen["omitidos"] += 1
                            accion = "Omitido (ya exist?a)"
                    else:
                        DespieceBOM.objects.create(
                            producto_terminado=pt,
                            insumo=insumo,
                            cantidad_unitaria=cant_q,
                            medida_corte_mm=med_q,
                            requiere_proceso_externo=proc,
                        )
                        resumen["creados"] += 1
                        accion = "Creado"

                    resumen["detalle"].append({
                        "fila": num_fila,
                        "pt": f"{pt.codigo_nuevo} - {pt.descripcion}",
                        "insumo": f"{insumo.codigo_nuevo} - {insumo.descripcion}",
                        "cantidad": f"{cant_q} {insumo.unidad_medida}",
                        "corte": f"{med_q} mm" if med_q > 0 else "-",
                        "proceso": proc or "-",
                        "accion": accion,
                    })
            except Exception as exc:
                resumen["errores"].append(f"Fila {num_fila}: {exc}")

        if resumen["creados"] or resumen["actualizados"]:
            messages.success(
                request,
                f"BOM importado desde '{ws.title}': {resumen['creados']} l?neas creadas, "
                f"{resumen['actualizados']} actualizadas y {resumen['omitidos']} omitidas.",
            )
        elif resumen["errores"]:
            messages.warning(request, "La importaci?n del BOM termin? con filas pendientes por revisar.")
        else:
            messages.info(request, "No se importaron l?neas nuevas de BOM.")

        return render(request, self.template_name, {"resultado": resumen})
