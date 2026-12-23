from decimal import Decimal
import unicodedata
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum

from .models import (
    AjusteConteoFisico,
    AuditLog,
    CatalogoMaterial,
    DespieceBOM,
    DespieceItemOrden,
    ItemOrdenProduccion,
    MovimientoInventario,
    OrdenProduccion,
)

TIPOS_ENTRADA = {
    MovimientoInventario.TipoMovimiento.INVENTARIO_INICIAL,
    MovimientoInventario.TipoMovimiento.ENTRADA_COMPRA,
    MovimientoInventario.TipoMovimiento.ENTRADA_FABRICACION,
    MovimientoInventario.TipoMovimiento.REINGRESO_TERCERO,
    MovimientoInventario.TipoMovimiento.DEVOLUCION_CAMPO,
    MovimientoInventario.TipoMovimiento.AJUSTE_CONTEO_ENTRADA,
}

TIPOS_SALIDA = {
    MovimientoInventario.TipoMovimiento.SALIDA_FABRICACION,
    MovimientoInventario.TipoMovimiento.SALIDA_TERCERO,
    MovimientoInventario.TipoMovimiento.SALIDA_DESPACHO,
    MovimientoInventario.TipoMovimiento.AJUSTE_CONTEO_SALIDA,
    MovimientoInventario.TipoMovimiento.CONSUMO_REPROCESO,
}


def normalizar_texto_canonico(texto: str) -> str:
    """Normaliza descripciones en mayúsculas sin tildes ni espacios repetidos."""
    s = unicodedata.normalize("NFKD", (texto or "").strip())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " ".join(s.upper().split())


def registrar_auditoria(
    usuario,
    modulo: str,
    accion: str,
    entidad: str,
    objeto_id,
    detalle: dict | None = None,
) -> AuditLog:
    return AuditLog.objects.create(
        usuario=usuario if getattr(usuario, "is_authenticated", False) else None,
        modulo=modulo,
        accion=accion,
        entidad=entidad,
        objeto_id=str(objeto_id),
        detalle=detalle or {},
    )


def obtener_saldo_material(material: CatalogoMaterial) -> Decimal:
    agg = MovimientoInventario.objects.filter(material=material).aggregate(
        ent=Sum("cantidad_entrada"),
        sal=Sum("cantidad_salida"),
    )
    ent = agg["ent"] or Decimal("0.0000")
    sal = agg["sal"] or Decimal("0.0000")
    return (ent - sal).quantize(Decimal("0.0001"))


@transaction.atomic
def registrar_movimiento_kardex(
    *,
    numero_documento: str,
    fecha_movimiento,
    material: CatalogoMaterial,
    tipo_movimiento: str,
    cantidad: Decimal,
    costo_unitario: Decimal,
    registrado_por,
    orden: OrdenProduccion | None = None,
    observaciones: str = "",
    permitir_negativo: bool = False,
) -> MovimientoInventario:
    """
    Registra un movimiento inmutable en el Kardex garantizando:
    - Exclusividad entrada/salida (XOR).
    - Bloqueo de saldo negativo en salidas (salvo bandera explícita).
    - Idempotencia por (numero_documento, material, tipo_movimiento).
    """
    if cantidad is None or cantidad <= Decimal("0"):
        raise ValidationError("La cantidad del movimiento debe ser mayor a 0.")

    doc_clean = numero_documento.strip().upper()
    if not doc_clean:
        raise ValidationError("El número de documento es obligatorio.")

    if tipo_movimiento in TIPOS_ENTRADA:
        cant_ent = cantidad
        cant_sal = Decimal("0.0000")
    elif tipo_movimiento in TIPOS_SALIDA:
        cant_ent = Decimal("0.0000")
        cant_sal = cantidad
        saldo_actual = obtener_saldo_material(material)
        if not permitir_negativo and saldo_actual < cantidad:
            raise ValidationError(
                f"Stock insuficiente para {material.codigo_nuevo}: saldo actual {saldo_actual} {material.unidad_medida}, salida solicitada {cantidad}."
            )
    else:
        raise ValidationError(f"Tipo de movimiento no reconocido: {tipo_movimiento}")

    mov = MovimientoInventario(
        numero_documento=doc_clean,
        fecha_movimiento=fecha_movimiento,
        material=material,
        tipo_movimiento=tipo_movimiento,
        cantidad_entrada=cant_ent,
        cantidad_salida=cant_sal,
        costo_unitario=costo_unitario if costo_unitario is not None else material.costo_referencia,
        orden=orden,
        registrado_por=registrado_por,
        observaciones=observaciones.strip(),
    )
    mov.full_clean()
    try:
        mov.save()
    except IntegrityError as exc:
        raise ValidationError(
            f"Movimiento duplicado bloqueado por idempotencia ({doc_clean} | {material.codigo_nuevo} | {tipo_movimiento})."
        ) from exc

    registrar_auditoria(
        usuario=registrado_por,
        modulo="INVENTARIO",
        accion=tipo_movimiento,
        entidad="MovimientoInventario",
        objeto_id=mov.pk,
        detalle={
            "documento": doc_clean,
            "material": material.codigo_nuevo,
            "entrada": str(cant_ent),
            "salida": str(cant_sal),
            "orden": orden.codigo_op if orden else None,
        },
    )
    return mov


@transaction.atomic
def aplicar_ajuste_conteo_fisico(
    *,
    codigo_acta: str,
    fecha_conteo,
    material: CatalogoMaterial,
    cantidad_fisica_contada: Decimal,
    motivo: str,
    registrado_por,
) -> AjusteConteoFisico:
    """
    Aplica un ajuste por conteo físico sin borrar ningún movimiento previo del Kardex.
    Genera automáticamente un movimiento AJUSTE_CONTEO_ENTRADA o AJUSTE_CONTEO_SALIDA
    si existe diferencia respecto al saldo calculado en BD.
    """
    acta_clean = codigo_acta.strip().upper()
    if not acta_clean:
        raise ValidationError("El código de acta es obligatorio.")
    if cantidad_fisica_contada < Decimal("0"):
        raise ValidationError("La cantidad física contada no puede ser negativa.")
    if not motivo.strip():
        raise ValidationError("Debe documentar el motivo del ajuste físico.")

    saldo_previo = obtener_saldo_material(material)
    diferencia = (cantidad_fisica_contada - saldo_previo).quantize(Decimal("0.0001"))

    mov_generado = None
    if diferencia > Decimal("0"):
        mov_generado = registrar_movimiento_kardex(
            numero_documento=acta_clean,
            fecha_movimiento=fecha_conteo,
            material=material,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.AJUSTE_CONTEO_ENTRADA,
            cantidad=diferencia,
            costo_unitario=material.costo_referencia,
            registrado_por=registrado_por,
            observaciones=f"Ajuste conteo físico (+): {motivo.strip()}",
            permitir_negativo=True,
        )
    elif diferencia < Decimal("0"):
        mov_generado = registrar_movimiento_kardex(
            numero_documento=acta_clean,
            fecha_movimiento=fecha_conteo,
            material=material,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.AJUSTE_CONTEO_SALIDA,
            cantidad=abs(diferencia),
            costo_unitario=material.costo_referencia,
            registrado_por=registrado_por,
            observaciones=f"Ajuste conteo físico (-): {motivo.strip()}",
            permitir_negativo=True,
        )

    acta = AjusteConteoFisico(
        codigo_acta=acta_clean,
        fecha_conteo=fecha_conteo,
        material=material,
        saldo_sistema_previo=saldo_previo,
        cantidad_fisica_contada=cantidad_fisica_contada,
        diferencia_aplicada=diferencia,
        motivo=motivo.strip(),
        movimiento_generado=mov_generado,
        registrado_por=registrado_por,
    )
    acta.full_clean()
    try:
        acta.save()
    except IntegrityError as exc:
        raise ValidationError(f"Ya existe un acta de conteo físico con código '{acta_clean}'.") from exc

    registrar_auditoria(
        usuario=registrado_por,
        modulo="INVENTARIO",
        accion="CONTEO_FISICO",
        entidad="AjusteConteoFisico",
        objeto_id=acta.pk,
        detalle={
            "acta": acta_clean,
            "material": material.codigo_nuevo,
            "saldo_previo": str(saldo_previo),
            "contado": str(cantidad_fisica_contada),
            "diferencia": str(diferencia),
        },
    )
    return acta


def obtener_costo_unitario_bom_producto(producto: CatalogoMaterial) -> Decimal:
    """Calcula el costo unitario BOM de un PT usando el costo proporcional real de cada insumo."""
    reglas = DespieceBOM.objects.filter(producto_terminado=producto).select_related("insumo")
    if not reglas.exists():
        return (producto.costo_referencia or Decimal("0.00")).quantize(Decimal("0.01"))
    total = sum((r.subtotal_costo for r in reglas), Decimal("0.00"))
    return total.quantize(Decimal("0.01"))


@transaction.atomic
def precargar_despiece_item_orden(item: ItemOrdenProduccion) -> int:
    """
    Congela un snapshot inmutable del despiece técnico (DespieceBOM) del PT dentro de DespieceItemOrden.
    Editar la receta maestra posteriormente NO alterará esta orden.
    """
    if item.despiece_snapshot.exists():
        return 0
    reglas = list(
        DespieceBOM.objects.filter(producto_terminado=item.producto)
        .select_related("insumo")
        .order_by("orden", "insumo__codigo_nuevo")
    )
    if not reglas:
        return 0
    snapshots = [
        DespieceItemOrden(
            item_orden=item,
            insumo=r.insumo,
            orden_secuencia=r.orden,
            cantidad_unitaria=r.cantidad_unitaria,
            unidad_consumo=r.unidad_consumo_efectiva,
            medida_corte_mm=r.medida_corte_mm,
            costo_unitario_insumo=r.costo_unitario_proporcional,
            requiere_proceso_externo=r.requiere_proceso_externo,
            observacion=r.observacion,
        )
        for r in reglas
    ]
    DespieceItemOrden.objects.bulk_create(snapshots)
    return len(snapshots)


def calcular_explosion_bom_orden(orden: OrdenProduccion) -> list[dict]:
    """
    Explota el BOM de todos los ítems ofertados de una Orden de Producción y lo cruza
    contra el saldo real actual en Kardex para identificar faltantes de compra.
    Prioriza el snapshot inmutable (DespieceItemOrden) y hace fallback a DespieceBOM para órdenes previas.
    """
    items = list(
        orden.items.select_related("producto").prefetch_related("despiece_snapshot__insumo").all()
    )
    if not items:
        return []

    productos_sin_snapshot = [
        it.producto_id for it in items if not list(it.despiece_snapshot.all())
    ]
    reglas_por_pt: dict[int, list[DespieceBOM]] = {}
    if productos_sin_snapshot:
        reglas = DespieceBOM.objects.filter(producto_terminado_id__in=productos_sin_snapshot).select_related(
            "producto_terminado", "insumo"
        )
        for r in reglas:
            reglas_por_pt.setdefault(r.producto_terminado_id, []).append(r)

    acumulado: dict[int, dict] = {}
    for it in items:
        snaps = list(it.despiece_snapshot.all())
        fuente = snaps if snaps else reglas_por_pt.get(it.producto_id, [])
        for r in fuente:
            req = (it.cantidad_ofertada * r.cantidad_unitaria).quantize(Decimal("0.0001"))
            entry = acumulado.setdefault(
                r.insumo_id,
                {
                    "insumo": r.insumo,
                    "requerido": Decimal("0.0000"),
                    "procesos_externos": set(),
                },
            )
            entry["requerido"] += req
            if r.requiere_proceso_externo:
                entry["procesos_externos"].add(r.requiere_proceso_externo)

    if not acumulado:
        return []

    saldos_qs = CatalogoMaterial.objects.filter(id__in=acumulado.keys()).con_saldo_kardex()
    saldos_map = {m.id: m.saldo_actual for m in saldos_qs}

    resultado = []
    for insumo_id, data in sorted(acumulado.items(), key=lambda kv: kv[1]["insumo"].codigo_nuevo):
        saldo = saldos_map.get(insumo_id, Decimal("0.0000"))
        req = data["requerido"].quantize(Decimal("0.01"))
        faltante = max(Decimal("0.00"), (req - saldo).quantize(Decimal("0.01")))
        resultado.append(
            {
                "insumo": data["insumo"],
                "requerido": req,
                "saldo_actual": saldo.quantize(Decimal("0.01")),
                "faltante": faltante,
                "procesos_externos": ", ".join(sorted(data["procesos_externos"])) or "-",
            }
        )
    return resultado
