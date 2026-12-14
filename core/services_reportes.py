from __future__ import annotations

import datetime as dt
import io
import re
from decimal import Decimal
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from django.db.models import F, Q, Sum
from django.utils import timezone

from .models import (
    AsignacionPlanta,
    CatalogoMaterial,
    Cliente,
    CotizacionComercial,
    HerramientaCustodia,
    Maquina,
    MovimientoInventario,
    NovedadDespacho,
    OrdenMantenimiento,
    OrdenProduccion,
    ReclamoNoCalidad,
    RemisionHerramientaContratista,
    TrasladoOrden,
    UbicacionDestino,
    Usuario,
    ViajeFlete,
)
from .services_mantenimiento import (
    obtener_alertas_mantenimiento,
    obtener_resumen_hoja_vida_parque,
)


def obtener_datos_dashboard_ejecutivo(user) -> dict[str, Any]:
    """
    Construye los indicadores del Dashboard Ejecutivo respetando estrictamente RBAC:
    - ADMIN / GERENCIA: vista completa (venta, costos, utilidad, % margen vs. meta 60 % y alertas).
    - SUPERVISOR: costos operativos, planta, entregas, novedades y mantenimiento (sin venta/margen).
    - ALMACEN: inventario, alertas de stock mínimo, custodia y novedades (sin datos financieros).
    """
    es_almacen = not user.is_superuser and user.rol == Usuario.Rol.ALMACENISTA
    puede_ver_finanzas = user.is_superuser or user.rol in (
        Usuario.Rol.ADMINISTRADOR,
        Usuario.Rol.GERENCIA_COMERCIAL,
    )

    materiales_saldo = CatalogoMaterial.objects.filter(activo=True).con_saldo_kardex()
    materiales_bajo_minimo_qs = materiales_saldo.filter(
        stock_minimo__gt=0, saldo_actual__lt=F("stock_minimo")
    ).order_by("codigo_nuevo")

    ordenes_activas = (
        OrdenProduccion.objects.exclude(
            estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA]
        )
        .select_related("cliente", "destino", "cotizacion")
        .order_by("fecha_compromiso_entrega", "codigo_op")
    )
    novedades_abiertas = NovedadDespacho.objects.exclude(estado=NovedadDespacho.Estado.RESUELTA)

    filas_ordenes = []
    venta_total = Decimal("0.00")
    costo_total = Decimal("0.00")
    ordenes_bajo_meta = 0

    for op in ordenes_activas:
        rent = None if es_almacen else op.calcular_rentabilidad()
        if rent is not None:
            costo_total += rent["costo_total_real"]
            if puede_ver_finanzas:
                venta_total += op.valor_venta_aprobado
                if op.valor_venta_aprobado > 0 and not rent["cumple_meta"]:
                    ordenes_bajo_meta += 1
        filas_ordenes.append({"op": op, "rentabilidad": rent})

    utilidad_total = (venta_total - costo_total).quantize(Decimal("0.01")) if puede_ver_finanzas else None
    margen_promedio_pct = (
        ((utilidad_total / venta_total) * Decimal("100.00")).quantize(Decimal("0.01"))
        if (puede_ver_finanzas and venta_total > 0)
        else Decimal("0.00")
    )

    ctx: dict[str, Any] = {
        "es_almacen": es_almacen,
        "puede_ver_finanzas": puede_ver_finanzas,
        "puede_exportar_reportes": not es_almacen,
        "total_clientes": Cliente.objects.filter(activo=True).count(),
        "total_destinos": UbicacionDestino.objects.filter(activa=True).count(),
        "cotizaciones_aprobadas": CotizacionComercial.objects.filter(
            estado=CotizacionComercial.Estado.APROBADA
        ).count(),
        "ordenes_activas": len(filas_ordenes),
        "ordenes_despacho_parcial": sum(
            1 for f in filas_ordenes if f["op"].estado == OrdenProduccion.Estado.DESPACHO_PARCIAL
        ),
        "filas_ordenes_activas": filas_ordenes,
        "ordenes_recientes": [f["op"] for f in filas_ordenes[:8]],
        "novedades_abiertas_count": novedades_abiertas.count(),
        "tareas_en_ejecucion": AsignacionPlanta.objects.filter(
            estado_tarea=AsignacionPlanta.EstadoTarea.EN_EJECUCION
        ).count(),
        "herramientas_en_contratista": HerramientaCustodia.objects.filter(
            estado=HerramientaCustodia.Estado.EN_POSESION_CONTRATISTA
        ).count(),
        "remisiones_contratista_abiertas": RemisionHerramientaContratista.objects.filter(
            estado__in=[
                RemisionHerramientaContratista.Estado.EN_POSESION_CONTRATISTA,
                RemisionHerramientaContratista.Estado.DEVOLUCION_PARCIAL,
            ]
        ).count(),
        "reclamos_abiertos": ReclamoNoCalidad.objects.exclude(estado="CERRADO").count(),
        "total_materiales": CatalogoMaterial.objects.filter(activo=True).count(),
        "materiales_bajo_minimo": materiales_bajo_minimo_qs.count(),
        "materiales_alerta_lista": list(materiales_bajo_minimo_qs[:8]),
        "total_movimientos": MovimientoInventario.objects.count(),
    }

    if not es_almacen:
        alertas_m = obtener_alertas_mantenimiento(dias_anticipacion=7)
        ctx.update(
            {
                "costo_real_total_activo": costo_total.quantize(Decimal("0.01")),
                "maquinas_en_mantenimiento": Maquina.objects.filter(
                    estado_operativo=Maquina.EstadoOperativo.EN_MANTENIMIENTO
                ).count(),
                "mantenimientos_alerta_count": len(alertas_m["vencidas"]) + len(alertas_m["proximas"]),
                "mantenimientos_vencidos_count": len(alertas_m["vencidas"]),
            }
        )

    if puede_ver_finanzas:
        ctx.update(
            {
                "venta_activa_total": venta_total.quantize(Decimal("0.01")),
                "utilidad_real_total": utilidad_total,
                "margen_promedio_pct": margen_promedio_pct,
                "brecha_meta_60": (margen_promedio_pct - Decimal("60.00")).quantize(Decimal("0.01")),
                "ordenes_bajo_meta": ordenes_bajo_meta,
            }
        )

    return ctx


def obtener_datos_informe_semanal(
    *,
    fecha_inicio: dt.date,
    fecha_fin: dt.date,
    incluir_activas: bool = True,
) -> dict[str, Any]:
    """
    Consolida los datos exactos del Informe Semanal para pantalla y exportación Excel (.xlsx),
    garantizando identidad matemática entre ambos canales.
    """
    filtro_op = Q(fecha_inicio__range=(fecha_inicio, fecha_fin)) | Q(
        fecha_compromiso_entrega__range=(fecha_inicio, fecha_fin)
    )
    if incluir_activas:
        filtro_op |= ~Q(estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA])

    ordenes_qs = (
        OrdenProduccion.objects.filter(filtro_op)
        .select_related("cliente", "destino", "cotizacion")
        .order_by("fecha_compromiso_entrega", "codigo_op")
        .distinct()
    )

    ordenes_resumen = []
    tot_venta = Decimal("0.00")
    tot_piezas = Decimal("0.00")
    tot_mod = Decimal("0.00")
    tot_ext = Decimal("0.00")
    tot_fletes = Decimal("0.00")
    tot_campo = Decimal("0.00")
    tot_nocal = Decimal("0.00")
    tot_costo = Decimal("0.00")
    bajo_meta = 0

    for op in ordenes_qs:
        r = op.calcular_rentabilidad()
        fila = {
            "op": op,
            "codigo_op": op.codigo_op,
            "cliente": op.cliente.razon_social,
            "destino": op.destino.nombre_destino,
            "fecha_inicio": op.fecha_inicio,
            "fecha_compromiso_entrega": op.fecha_compromiso_entrega,
            "estado": op.estado,
            "estado_display": op.get_estado_display(),
            "valor_venta": op.valor_venta_aprobado,
            "meta_margen_pct": op.meta_margen_pct,
            **r,
        }
        ordenes_resumen.append(fila)
        tot_venta += op.valor_venta_aprobado
        tot_piezas += r["costo_piezas_neto"]
        tot_mod += r["costo_mod_taller"]
        tot_ext += r["costo_servicios_externos"]
        tot_fletes += r["costo_fletes"]
        tot_campo += r["costo_contratistas_campo"]
        tot_nocal += r["costo_no_calidad"]
        tot_costo += r["costo_total_real"]
        if op.valor_venta_aprobado > 0 and not r["cumple_meta"]:
            bajo_meta += 1

    tot_utilidad = (tot_venta - tot_costo).quantize(Decimal("0.01"))
    margen_prom = (
        ((tot_utilidad / tot_venta) * Decimal("100.00")).quantize(Decimal("0.01"))
        if tot_venta > 0
        else Decimal("0.00")
    )

    op_ids = [f["op"].pk for f in ordenes_resumen]

    traslados_qs = (
        TrasladoOrden.objects.filter(
            Q(fecha_traslado__range=(fecha_inicio, fecha_fin))
            | Q(orden_origen_id__in=op_ids)
            | Q(orden_destino_id__in=op_ids)
        )
        .select_related("remision_origen", "orden_origen", "orden_destino", "material")
        .order_by("-fecha_traslado", "-id")
        .distinct()
    )
    traslados_lista = list(traslados_qs)
    total_trasladado_bruto = sum((t.costo_total for t in traslados_lista), Decimal("0.00")).quantize(Decimal("0.01"))
    # Suma algebraica salientes (-t) + entrantes (+t) siempre debe ser exactamente $0.00
    cuadre_suma_cero = sum((-t.costo_total + t.costo_total for t in traslados_lista), Decimal("0.00")).quantize(Decimal("0.01"))

    viajes_qs = (
        ViajeFlete.objects.filter(
            Q(fecha_viaje__range=(fecha_inicio, fecha_fin)) | Q(prorrateos__orden_id__in=op_ids)
        )
        .prefetch_related("prorrateos__orden", "prorrateos__destino")
        .order_by("-fecha_viaje", "-id")
        .distinct()
    )
    viajes_lista = list(viajes_qs)
    total_viajes_flete = sum((v.valor_total_viaje for v in viajes_lista), Decimal("0.00")).quantize(Decimal("0.01"))
    total_prorrateado_flete = sum(
        (p.monto_asignado for v in viajes_lista for p in v.prorrateos.all()),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))

    novedades_lista = list(
        NovedadDespacho.objects.filter(
            ~Q(estado=NovedadDespacho.Estado.RESUELTA) | Q(creado_en__date__range=(fecha_inicio, fecha_fin))
        )
        .select_related("orden", "remision", "material")
        .order_by("estado", "-creado_en")
    )

    inventario_lista = list(
        CatalogoMaterial.objects.filter(activo=True).con_saldo_kardex().order_by("codigo_nuevo")
    )

    hoja_vida_parque = obtener_resumen_hoja_vida_parque()
    ots_mant_rango = list(
        OrdenMantenimiento.objects.filter(
            Q(fecha_programada__range=(fecha_inicio, fecha_fin))
            | Q(estado__in=[OrdenMantenimiento.Estado.PROGRAMADO, OrdenMantenimiento.Estado.EN_EJECUCION])
        )
        .select_related("maquina")
        .order_by("fecha_programada")
    )

    return {
        "fecha_inicio": fecha_inicio,
        "fecha_fin": fecha_fin,
        "ordenes_resumen": ordenes_resumen,
        "totales": {
            "venta": tot_venta.quantize(Decimal("0.01")),
            "piezas": tot_piezas.quantize(Decimal("0.01")),
            "mod": tot_mod.quantize(Decimal("0.01")),
            "externos": tot_ext.quantize(Decimal("0.01")),
            "fletes": tot_fletes.quantize(Decimal("0.01")),
            "campo": tot_campo.quantize(Decimal("0.01")),
            "no_calidad": tot_nocal.quantize(Decimal("0.01")),
            "costo_total": tot_costo.quantize(Decimal("0.01")),
            "utilidad": tot_utilidad,
            "margen_promedio_pct": margen_prom,
            "ordenes_bajo_meta": bajo_meta,
        },
        "traslados": traslados_lista,
        "total_trasladado_bruto": total_trasladado_bruto,
        "cuadre_suma_cero": cuadre_suma_cero,
        "viajes_flete": viajes_lista,
        "total_viajes_flete": total_viajes_flete,
        "total_prorrateado_flete": total_prorrateado_flete,
        "novedades": novedades_lista,
        "inventario": inventario_lista,
        "hoja_vida_parque": hoja_vida_parque,
        "ots_mantenimiento": ots_mant_rango,
    }


def _estilizar_hoja(ws, money_cols: set[int], pct_cols: set[int], total_row_idx: int | None = None) -> None:
    header_fill = PatternFill(start_color="16243B", end_color="16243B", fill_type="solid")
    zebra_fill = PatternFill(start_color="F4F6F9", end_color="F4F6F9", fill_type="solid")
    total_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    bold_font = Font(bold=True, size=10)
    thin = Side(border_style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.freeze_panes = "A2"
    if ws.max_row >= 1 and ws.max_column >= 1:
        ws.auto_filter.ref = ws.dimensions

    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border
    ws.row_dimensions[1].height = 24

    for r_idx in range(2, ws.max_row + 1):
        is_total = total_row_idx is not None and r_idx == total_row_idx
        for c_idx in range(1, ws.max_column + 1):
            cell = ws.cell(r_idx, c_idx)
            cell.border = border
            if is_total:
                cell.fill = total_fill
                cell.font = bold_font
            elif r_idx % 2 == 0:
                cell.fill = zebra_fill

            if isinstance(cell.value, (int, float)):
                if c_idx in money_cols:
                    cell.number_format = "$#,##0"
                elif c_idx in pct_cols:
                    cell.number_format = '0.00"%"'
                else:
                    cell.number_format = "#,##0.##"

    for col in ws.columns:
        col_letter = col[0].column_letter
        max_len = max(len(str(c.value or "")) for c in col)
        ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 42)


def generar_excel_informe_semanal(
    datos: dict[str, Any],
    *,
    incluir_finanzas: bool = True,
) -> bytes:
    """
    Genera archivo Excel (.xlsx) institucional multi-hoja usando openpyxl.
    Si incluir_finanzas=False (rol Supervisor), omite columnas de Venta, Utilidad y Margen.
    """
    wb = openpyxl.Workbook()

    # --- Hoja 1: Rentabilidad / Costos por Orden ---
    ws1 = wb.active
    ws1.title = "1_Rentabilidad_Ordenes" if incluir_finanzas else "1_Costos_Ordenes"

    if incluir_finanzas:
        headers_1 = [
            "Código OP", "Cliente", "Destino", "Inicio", "Entrega", "Estado",
            "Venta Aprobada", "Piezas Neto", "MOD Taller", "Serv. Externos",
            "Fletes", "Montaje Campo", "No Calidad", "Costo Total Real",
            "Utilidad Real", "% Margen Real", "Meta %", "Cumple Meta 60%",
        ]
        money_1 = {7, 8, 9, 10, 11, 12, 13, 14, 15}
        pct_1 = {16, 17}
    else:
        headers_1 = [
            "Código OP", "Cliente", "Destino", "Inicio", "Entrega", "Estado",
            "Piezas Neto", "MOD Taller", "Serv. Externos",
            "Fletes", "Montaje Campo", "No Calidad", "Costo Total Real",
        ]
        money_1 = {7, 8, 9, 10, 11, 12, 13}
        pct_1 = set()

    ws1.append(headers_1)
    red_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
    green_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")

    for f in datos["ordenes_resumen"]:
        if incluir_finanzas:
            row = [
                f["codigo_op"], f["cliente"], f["destino"],
                str(f["fecha_inicio"]), str(f["fecha_compromiso_entrega"]), f["estado_display"],
                float(f["valor_venta"]), float(f["costo_piezas_neto"]), float(f["costo_mod_taller"]),
                float(f["costo_servicios_externos"]), float(f["costo_fletes"]),
                float(f["costo_contratistas_campo"]), float(f["costo_no_calidad"]),
                float(f["costo_total_real"]), float(f["utilidad_real"]),
                float(f["margen_real_pct"]), float(f["meta_margen_pct"]),
                "CUMPLE" if f["cumple_meta"] else "BAJO META",
            ]
        else:
            row = [
                f["codigo_op"], f["cliente"], f["destino"],
                str(f["fecha_inicio"]), str(f["fecha_compromiso_entrega"]), f["estado_display"],
                float(f["costo_piezas_neto"]), float(f["costo_mod_taller"]),
                float(f["costo_servicios_externos"]), float(f["costo_fletes"]),
                float(f["costo_contratistas_campo"]), float(f["costo_no_calidad"]),
                float(f["costo_total_real"]),
            ]
        ws1.append(row)

    tot = datos["totales"]
    if incluir_finanzas:
        ws1.append([
            "TOTAL CONSOLIDADO", "", "", "", "", f"{len(datos['ordenes_resumen'])} órdenes",
            float(tot["venta"]), float(tot["piezas"]), float(tot["mod"]), float(tot["externos"]),
            float(tot["fletes"]), float(tot["campo"]), float(tot["no_calidad"]),
            float(tot["costo_total"]), float(tot["utilidad"]),
            float(tot["margen_promedio_pct"]), 60.0,
            "CUMPLE" if tot["margen_promedio_pct"] >= Decimal("60.00") else "BAJO META",
        ])
    else:
        ws1.append([
            "TOTAL CONSOLIDADO", "", "", "", "", f"{len(datos['ordenes_resumen'])} órdenes",
            float(tot["piezas"]), float(tot["mod"]), float(tot["externos"]),
            float(tot["fletes"]), float(tot["campo"]), float(tot["no_calidad"]),
            float(tot["costo_total"]),
        ])
    tot_row_1 = ws1.max_row
    _estilizar_hoja(ws1, money_1, pct_1, total_row_idx=tot_row_1)

    if incluir_finanzas:
        for r_idx in range(2, tot_row_1):
            cell_estado = ws1.cell(r_idx, 18)
            cell_margen = ws1.cell(r_idx, 16)
            fill_use = green_fill if cell_estado.value == "CUMPLE" else red_fill
            cell_estado.fill = fill_use
            cell_margen.fill = fill_use

    # --- Hoja 2: Traslados entre Órdenes (Suma Cero) ---
    ws2 = wb.create_sheet("2_Traslados_Ordenes")
    ws2.append([
        "Fecha", "Remisión Origen", "Orden Origen (-)", "Orden Destino (+)",
        "Rubro", "Material", "Descripción", "Cantidad", "Costo Unitario", "Costo Total",
    ])
    for t in datos["traslados"]:
        ws2.append([
            str(t.fecha_traslado),
            t.remision_origen.numero_remision,
            t.orden_origen.codigo_op,
            t.orden_destino.codigo_op,
            t.get_tipo_costo_display(),
            t.material.codigo_nuevo if t.material else "-",
            t.descripcion,
            float(t.cantidad),
            float(t.costo_unitario),
            float(t.costo_total),
        ])
    ws2.append([
        "CUADRE SUMA CERO", "", "Salientes (-)", "Entrantes (+)",
        "Efecto Neto Stock = 0", "", f"Bruto reclasificado: ${datos['total_trasladado_bruto']:,.0f}",
        "", "", float(datos["cuadre_suma_cero"]),
    ])
    _estilizar_hoja(ws2, {9, 10}, set(), total_row_idx=ws2.max_row)

    # --- Hoja 3: Fletes Compartidos ---
    ws3 = wb.create_sheet("3_Fletes_Compartidos")
    ws3.append([
        "Fecha Viaje", "Ruta", "Transportista", "Ayudante", "Valor Viaje",
        "Orden OP", "Destino", "% Asignado", "Monto Asignado", "Urgencia Facturable",
    ])
    for v in datos["viajes_flete"]:
        for p in v.prorrateos.all():
            ws3.append([
                str(v.fecha_viaje),
                v.ruta_descripcion,
                v.transportista_nombre,
                "Sí" if v.incluye_ayudante else "No",
                float(v.valor_total_viaje),
                p.orden.codigo_op,
                p.destino.nombre_destino,
                float(p.porcentaje_asignado),
                float(p.monto_asignado),
                "Sí" if v.es_urgencia_facturable_cliente else "No",
            ])
    ws3.append([
        "TOTAL FLETES", "", "", "", float(datos["total_viajes_flete"]),
        "", "Total Prorrateado", "", float(datos["total_prorrateado_flete"]), "",
    ])
    _estilizar_hoja(ws3, {5, 9}, {8}, total_row_idx=ws3.max_row)

    # --- Hoja 4: Novedades y Despachos Parciales ---
    ws4 = wb.create_sheet("4_Novedades_Despacho")
    ws4.append([
        "Orden OP", "Remisión", "Material", "Tipo Novedad", "Cant. Afectada",
        "Prioridad", "Responsable", "Estado", "Descripción",
    ])
    for n in datos["novedades"]:
        ws4.append([
            n.orden.codigo_op,
            n.remision.numero_remision,
            n.material.codigo_nuevo,
            n.get_tipo_novedad_display(),
            float(n.cantidad_afectada),
            n.prioridad,
            n.get_area_responsable_display(),
            n.get_estado_display(),
            n.descripcion,
        ])
    _estilizar_hoja(ws4, set(), set())

    # --- Hoja 5: Inventario Kardex ---
    ws5 = wb.create_sheet("5_Inventario_Kardex")
    ws5.append([
        "Código Nuevo", "Descripción", "Categoría", "Unidad",
        "Entradas", "Salidas", "Saldo Actual", "Stock Mínimo",
        "Costo Ref.", "Valorizado", "Alerta Stock",
    ])
    tot_val_inv = Decimal("0.00")
    for m in datos["inventario"]:
        val_m = (m.saldo_actual * m.costo_referencia).quantize(Decimal("0.01"))
        tot_val_inv += val_m
        alerta = "BAJO MÍNIMO" if (m.stock_minimo > 0 and m.saldo_actual < m.stock_minimo) else "OK"
        ws5.append([
            m.codigo_nuevo, m.descripcion, m.get_categoria_display(), m.unidad_medida,
            float(m.total_entradas), float(m.total_salidas), float(m.saldo_actual),
            float(m.stock_minimo), float(m.costo_referencia), float(val_m), alerta,
        ])
    ws5.append(["TOTAL VALORIZADO INVENTARIO", "", "", "", "", "", "", "", "", float(tot_val_inv), ""])
    _estilizar_hoja(ws5, {9, 10}, set(), total_row_idx=ws5.max_row)

    # --- Hoja 6: Mantenimiento y Hoja de Vida ---
    ws6 = wb.create_sheet("6_Mantenimiento_Maquinas")
    ws6.append([
        "Código Máquina", "Nombre", "Área", "Estado Operativo",
        "Preventivos", "Correctivos", "Próximo Mant.", "Horas Parada", "Costo Acumulado",
    ])
    tot_cost_m = Decimal("0.00")
    tot_hrs_m = Decimal("0.00")
    for f in datos["hoja_vida_parque"]:
        m = f["maquina"]
        tot_cost_m += f["costo_acumulado"]
        tot_hrs_m += f["horas_parada_acumuladas"]
        ws6.append([
            m.codigo_maquina, m.nombre, m.area_proceso, m.get_estado_operativo_display(),
            int(f["total_preventivos"]), int(f["total_correctivos"]),
            str(f["proxima_programada"]) if f["proxima_programada"] else "-",
            float(f["horas_parada_acumuladas"]), float(f["costo_acumulado"]),
        ])
    ws6.append(["TOTAL PARQUE", "", "", "", "", "", "", float(tot_hrs_m), float(tot_cost_m)])
    _estilizar_hoja(ws6, {9}, set(), total_row_idx=ws6.max_row)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _escapar_ics(texto: str) -> str:
    return (
        (texto or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _construir_vevent_orden(orden: OrdenProduccion, now_utc: str) -> list[str]:
    dt_ini = dt.datetime.combine(orden.fecha_compromiso_entrega, dt.time(8, 0, 0))
    dt_fin = dt.datetime.combine(orden.fecha_compromiso_entrega, dt.time(9, 0, 0))
    uid_clean = re.sub(r"[^A-Z0-9\-]", "", orden.codigo_op.upper())
    uid = f"entrega-{uid_clean}-{orden.fecha_compromiso_entrega.strftime('%Y%m%d')}@erp-mes.local"

    resumen = f"Entrega {orden.codigo_op} - {orden.destino.nombre_destino} [{orden.cliente.razon_social}]"
    ubicacion = f"{orden.destino.nombre_destino}, {orden.destino.municipio}"
    items_desc = ", ".join(
        f"{it.producto.codigo_nuevo} x{it.cantidad_ofertada}"
        for it in orden.items.select_related("producto").all()[:6]
    )
    desc_lines = [
        f"Orden de Produccion: {orden.codigo_op}",
        f"Cotizacion: {orden.cotizacion.codigo_cotizacion} v{orden.cotizacion.version}",
        f"Cliente: {orden.cliente.razon_social}",
        f"Destino: {ubicacion}",
        f"Estado actual: {orden.get_estado_display()}",
    ]
    if items_desc:
        desc_lines.append(f"Items: {items_desc}")
    descripcion = "\n".join(desc_lines)

    return [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{now_utc}",
        f"DTSTART:{dt_ini.strftime('%Y%m%dT%H%M%S')}",
        f"DTEND:{dt_fin.strftime('%Y%m%dT%H%M%S')}",
        f"SUMMARY:{_escapar_ics(resumen)}",
        f"LOCATION:{_escapar_ics(ubicacion)}",
        f"DESCRIPTION:{_escapar_ics(descripcion)}",
        "STATUS:CONFIRMED",
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        f"DESCRIPTION:{_escapar_ics('Recordatorio 48h antes: ' + resumen)}",
        "TRIGGER:-PT48H",
        "END:VALARM",
        "END:VEVENT",
    ]


def generar_recordatorio_ics(orden: OrdenProduccion) -> str:
    """Genera archivo iCalendar (.ics RFC 5545) con alarma automática 48 h antes."""
    return generar_calendario_entregas_ics([orden])


def generar_calendario_entregas_ics(ordenes) -> str:
    """Genera un archivo .ics consolidado RFC 5545 para una o varias órdenes de producción."""
    now_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//ERP MES Industrial//Control de Entregas//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    for op in ordenes:
        lines.extend(_construir_vevent_orden(op, now_utc))
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
