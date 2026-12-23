from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import (
    AsignacionPlanta,
    CatalogoMaterial,
    Conjunto,
    HistorialCambioItemOrden,
    ItemOrdenProduccion,
    OrdenProduccion,
    ReporteProduccionItem,
)
from .services import (
    obtener_costo_unitario_bom_producto,
    precargar_despiece_item_orden,
    registrar_auditoria,
)


def _validar_orden_editable(orden: OrdenProduccion) -> None:
    if orden.estado in (OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA):
        raise ValidationError(
            f"La orden {orden.codigo_op} está en estado '{orden.get_estado_display()}' y no admite modificaciones."
        )


@transaction.atomic
def explotar_conjunto_en_orden(
    *,
    orden: OrdenProduccion,
    conjunto: Conjunto,
    cantidad_kits: Decimal,
    motivo: str = "",
    usuario,
) -> dict:
    """
    Explota los componentes reales de un Conjunto (plantilla BOM) hacia ItemOrdenProduccion
    sin generar movimientos de Kardex ni duplicar costos. Deja trazabilidad por cada línea.
    """
    _validar_orden_editable(orden)
    if not conjunto.activo:
        raise ValidationError(f"El conjunto '{conjunto.codigo}' está inactivo.")
    if cantidad_kits is None or cantidad_kits <= Decimal("0"):
        raise ValidationError("La cantidad de conjuntos a explotar debe ser mayor que 0.")

    componentes = list(conjunto.componentes.select_related("material").all())
    if not componentes:
        raise ValidationError(f"El conjunto '{conjunto.codigo}' no tiene componentes configurados.")

    motivo_clean = (motivo or "").strip() or f"Explosión de conjunto {conjunto.codigo} ({cantidad_kits}x)"
    motivo_clean = motivo_clean[:250]

    creados = 0
    acumulados = 0
    detalle_lineas = []

    for comp in componentes:
        qty_calc = (comp.cantidad_base * cantidad_kits) + (comp.cantidad_fija or Decimal("0"))
        qty_q = qty_calc.quantize(Decimal("0.01"))
        if qty_q <= Decimal("0.00"):
            continue

        costo_u = obtener_costo_unitario_bom_producto(comp.material)
        item = (
            ItemOrdenProduccion.objects.select_for_update()
            .filter(orden=orden, producto=comp.material)
            .first()
        )
        if item:
            cant_anterior = item.cantidad_ofertada
            item.cantidad_ofertada = (item.cantidad_ofertada + qty_q).quantize(Decimal("0.01"))
            if item.costo_unitario_bom <= Decimal("0.00") and costo_u > Decimal("0.00"):
                item.costo_unitario_bom = costo_u
            item.save()
            acumulados += 1
        else:
            cant_anterior = Decimal("0.00")
            item = ItemOrdenProduccion.objects.create(
                orden=orden,
                producto=comp.material,
                cantidad_ofertada=qty_q,
                costo_unitario_bom=costo_u,
            )
            precargar_despiece_item_orden(item)
            creados += 1

        HistorialCambioItemOrden.objects.create(
            orden=orden,
            item=item,
            producto=comp.material,
            conjunto_origen=conjunto,
            tipo_cambio=HistorialCambioItemOrden.TipoCambio.EXPLOSION_CONJUNTO,
            cantidad_anterior=cant_anterior,
            cantidad_nueva=item.cantidad_ofertada,
            motivo=motivo_clean,
            registrado_por=usuario,
        )
        detalle_lineas.append(
            {
                "material": comp.material.codigo_nuevo,
                "antes": str(cant_anterior),
                "despues": str(item.cantidad_ofertada),
            }
        )

    registrar_auditoria(
        usuario=usuario,
        modulo="COMERCIAL",
        accion="EXPLOTAR_CONJUNTO_OP",
        entidad="OrdenProduccion",
        objeto_id=orden.pk,
        detalle={
            "orden": orden.codigo_op,
            "conjunto": conjunto.codigo,
            "cantidad_kits": str(cantidad_kits),
            "creados": creados,
            "acumulados": acumulados,
            "motivo": motivo_clean,
            "lineas": detalle_lineas,
        },
    )
    return {"creados": creados, "acumulados": acumulados, "total_lineas": creados + acumulados}


@transaction.atomic
def agregar_item_orden(
    *,
    orden: OrdenProduccion,
    producto: CatalogoMaterial,
    cantidad_ofertada: Decimal,
    costo_unitario_bom: Decimal | None = None,
    motivo: str = "",
    usuario,
) -> ItemOrdenProduccion:
    """Agrega un ítem real del catálogo a una OP activa registrando trazabilidad."""
    _validar_orden_editable(orden)
    if cantidad_ofertada is None or cantidad_ofertada <= Decimal("0"):
        raise ValidationError("La cantidad ofertada debe ser mayor que 0.")
    if ItemOrdenProduccion.objects.filter(orden=orden, producto=producto).exists():
        raise ValidationError(
            f"El ítem '{producto.codigo_nuevo}' ya existe en {orden.codigo_op}. Usa 'Ajustar' para modificar su cantidad."
        )

    costo_u = costo_unitario_bom
    if costo_u is None or costo_u <= Decimal("0.00"):
        costo_u = obtener_costo_unitario_bom_producto(producto)

    item = ItemOrdenProduccion(
        orden=orden,
        producto=producto,
        cantidad_ofertada=cantidad_ofertada.quantize(Decimal("0.01")),
        costo_unitario_bom=costo_u.quantize(Decimal("0.01")),
    )
    item.full_clean()
    item.save()
    precargar_despiece_item_orden(item)

    motivo_clean = (motivo or "").strip() or "Adición manual de ítem en OP"
    HistorialCambioItemOrden.objects.create(
        orden=orden,
        item=item,
        producto=producto,
        tipo_cambio=HistorialCambioItemOrden.TipoCambio.AGREGADO,
        cantidad_anterior=Decimal("0.00"),
        cantidad_nueva=item.cantidad_ofertada,
        motivo=motivo_clean[:250],
        registrado_por=usuario,
    )
    registrar_auditoria(
        usuario=usuario,
        modulo="COMERCIAL",
        accion="AGREGAR_ITEM_OP",
        entidad="ItemOrdenProduccion",
        objeto_id=item.pk,
        detalle={
            "orden": orden.codigo_op,
            "producto": producto.codigo_nuevo,
            "cantidad_ofertada": str(item.cantidad_ofertada),
            "motivo": motivo_clean[:250],
        },
    )
    return item


@transaction.atomic
def ajustar_cantidad_item_orden(
    *,
    item: ItemOrdenProduccion,
    nueva_cantidad: Decimal,
    motivo: str,
    usuario,
) -> ItemOrdenProduccion:
    """Ajusta cantidad_ofertada en una OP activa protegiendo lo ya fabricado y dejando trazabilidad."""
    item_locked = (
        ItemOrdenProduccion.objects.select_for_update()
        .select_related("orden", "producto")
        .get(pk=item.pk)
    )
    _validar_orden_editable(item_locked.orden)

    motivo_clean = (motivo or "").strip()
    if not motivo_clean:
        raise ValidationError("Debe registrar un motivo para modificar la cantidad de un ítem en la orden.")

    if nueva_cantidad is None or nueva_cantidad <= Decimal("0"):
        raise ValidationError("La nueva cantidad debe ser mayor a 0 (usa 'Quitar' para eliminar la línea).")

    nueva_q = nueva_cantidad.quantize(Decimal("0.01"))
    if nueva_q < item_locked.cantidad_fabricada:
        raise ValidationError(
            f"No se puede reducir la oferta de {item_locked.producto.codigo_nuevo} a {nueva_q} "
            f"porque ya existen {item_locked.cantidad_fabricada} unidades fabricadas reportadas."
        )
    if nueva_q == item_locked.cantidad_ofertada:
        raise ValidationError("La nueva cantidad ofertada es igual a la actual; no hay cambio que registrar.")

    anterior = item_locked.cantidad_ofertada
    item_locked.cantidad_ofertada = nueva_q
    item_locked.full_clean()
    item_locked.save()

    HistorialCambioItemOrden.objects.create(
        orden=item_locked.orden,
        item=item_locked,
        producto=item_locked.producto,
        tipo_cambio=HistorialCambioItemOrden.TipoCambio.CANTIDAD_AJUSTADA,
        cantidad_anterior=anterior,
        cantidad_nueva=nueva_q,
        motivo=motivo_clean[:250],
        registrado_por=usuario,
    )
    registrar_auditoria(
        usuario=usuario,
        modulo="COMERCIAL",
        accion="AJUSTAR_ITEM_OP",
        entidad="ItemOrdenProduccion",
        objeto_id=item_locked.pk,
        detalle={
            "orden": item_locked.orden.codigo_op,
            "producto": item_locked.producto.codigo_nuevo,
            "cantidad_anterior": str(anterior),
            "cantidad_nueva": str(nueva_q),
            "motivo": motivo_clean[:250],
        },
    )
    return item_locked


@transaction.atomic
def eliminar_item_orden(
    *,
    item: ItemOrdenProduccion,
    motivo: str,
    usuario,
) -> dict:
    """Elimina un ítem sin avance fabricado de una OP activa conservando su trazabilidad histórica."""
    item_locked = (
        ItemOrdenProduccion.objects.select_for_update()
        .select_related("orden", "producto")
        .get(pk=item.pk)
    )
    _validar_orden_editable(item_locked.orden)

    motivo_clean = (motivo or "").strip()
    if not motivo_clean:
        raise ValidationError("Debe indicar un motivo para quitar un ítem de la orden.")

    if item_locked.cantidad_fabricada > Decimal("0.00") or item_locked.reportes_produccion.exists():
        raise ValidationError(
            f"No se puede eliminar '{item_locked.producto.codigo_nuevo}' porque ya tiene "
            f"{item_locked.cantidad_fabricada} unidades fabricadas registradas."
        )

    orden = item_locked.orden
    producto = item_locked.producto
    anterior = item_locked.cantidad_ofertada
    item_id = item_locked.pk

    item_locked.delete()

    HistorialCambioItemOrden.objects.create(
        orden=orden,
        item=None,
        producto=producto,
        tipo_cambio=HistorialCambioItemOrden.TipoCambio.ELIMINADO,
        cantidad_anterior=anterior,
        cantidad_nueva=Decimal("0.00"),
        motivo=motivo_clean[:250],
        registrado_por=usuario,
    )
    registrar_auditoria(
        usuario=usuario,
        modulo="COMERCIAL",
        accion="ELIMINAR_ITEM_OP",
        entidad="ItemOrdenProduccion",
        objeto_id=item_id,
        detalle={
            "orden": orden.codigo_op,
            "producto": producto.codigo_nuevo,
            "cantidad_anterior": str(anterior),
            "motivo": motivo_clean[:250],
        },
    )
    return {"codigo_producto": producto.codigo_nuevo, "cantidad_anterior": anterior}


@transaction.atomic
def registrar_produccion_item(
    *,
    item: ItemOrdenProduccion,
    cantidad_reportada: Decimal,
    fecha_reporte=None,
    asignacion_planta: AsignacionPlanta | None = None,
    confirmar_sobreproduccion: bool = False,
    justificacion_sobreproduccion: str = "",
    observaciones: str = "",
    usuario,
) -> tuple[ReporteProduccionItem, ItemOrdenProduccion]:
    """
    Reporta producción terminada para un ítem de OP:
    - Descuenta contra cantidad_ofertada actualizando cantidad_fabricada (y cantidad_pendiente).
    - Bloquea sobreproducción accidental salvo confirmación explícita + justificación.
    - No duplica salidas de Kardex ni costos en la rentabilidad de la OP.
    """
    item_locked = (
        ItemOrdenProduccion.objects.select_for_update()
        .select_related("orden", "producto")
        .get(pk=item.pk)
    )
    _validar_orden_editable(item_locked.orden)

    if cantidad_reportada is None or cantidad_reportada <= Decimal("0"):
        raise ValidationError("La cantidad reportada como fabricada debe ser mayor que 0.")

    cant_q = cantidad_reportada.quantize(Decimal("0.01"))
    nuevo_total = (item_locked.cantidad_fabricada + cant_q).quantize(Decimal("0.01"))
    excede_oferta = nuevo_total > item_locked.cantidad_ofertada
    justif_clean = (justificacion_sobreproduccion or "").strip()

    if excede_oferta and not confirmar_sobreproduccion:
        pendiente = item_locked.cantidad_pendiente
        exceso = (nuevo_total - item_locked.cantidad_ofertada).quantize(Decimal("0.01"))
        raise ValidationError(
            f"Bloqueo de sobreproducción en {item_locked.producto.codigo_nuevo}: "
            f"ofertado {item_locked.cantidad_ofertada}, fabricado {item_locked.cantidad_fabricada}, "
            f"pendiente {pendiente}. Reportar {cant_q} excedería la oferta en {exceso} unidades. "
            f"Marca la confirmación de sobreproducción e indica una justificación si es intencional."
        )

    if excede_oferta and confirmar_sobreproduccion and not justif_clean:
        raise ValidationError(
            "Para confirmar una sobreproducción debes escribir obligatoriamente la justificación."
        )

    reporte = ReporteProduccionItem(
        item_orden=item_locked,
        asignacion_planta=asignacion_planta,
        fecha_reporte=fecha_reporte or timezone.localdate(),
        cantidad_reportada=cant_q,
        es_sobreproduccion_confirmada=excede_oferta and confirmar_sobreproduccion,
        justificacion_sobreproduccion=justif_clean[:250] if excede_oferta else "",
        registrado_por=usuario,
        observaciones=(observaciones or "").strip(),
    )
    reporte.full_clean()
    reporte.save()

    item_locked.cantidad_fabricada = nuevo_total
    item_locked.save(update_fields=["cantidad_fabricada", "actualizado_en"])

    if item_locked.orden.estado == OrdenProduccion.Estado.PROGRAMADA:
        item_locked.orden.estado = OrdenProduccion.Estado.EN_PROCESO
        item_locked.orden.save(update_fields=["estado", "actualizado_en"])

    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion="REPORTAR_PRODUCCION_ITEM",
        entidad="ReporteProduccionItem",
        objeto_id=reporte.pk,
        detalle={
            "orden": item_locked.orden.codigo_op,
            "producto": item_locked.producto.codigo_nuevo,
            "cantidad_reportada": str(cant_q),
            "cantidad_fabricada_acum": str(item_locked.cantidad_fabricada),
            "cantidad_ofertada": str(item_locked.cantidad_ofertada),
            "cantidad_pendiente": str(item_locked.cantidad_pendiente),
            "sobreproduccion_confirmada": reporte.es_sobreproduccion_confirmada,
            "justificacion_sobreproduccion": reporte.justificacion_sobreproduccion,
        },
    )
    return reporte, item_locked
