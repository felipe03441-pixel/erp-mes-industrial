from __future__ import annotations

import math
import re
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction

from .models import CatalogoMaterial, OrdenProduccion, RetalMaterial
from .services import registrar_auditoria

ESTADOS_OP_BLOQUEADOS = (
    OrdenProduccion.Estado.CERRADA,
    OrdenProduccion.Estado.ANULADA,
)


def calcular_rendimiento_material(
    *,
    material: CatalogoMaterial,
    medida_pieza: Decimal,
    cantidad_piezas: int | Decimal = 1,
    kerf_override: Decimal | None = None,
) -> dict:
    """
    Calcula rendimiento de corte de una unidad comercial (ej. tubo de 6.00 m) frente a una medida parcial
    (ej. 3.00 m), contemplando opcionalmente merma por corte (kerf) y umbral mínimo de retal aprovechable.
    """
    longitud_comercial = Decimal(material.longitud_o_cantidad_comercial or Decimal("1.0000"))
    medida = Decimal(medida_pieza)
    cant_piezas_dec = Decimal(cantidad_piezas)
    kerf = Decimal(kerf_override) if kerf_override is not None else Decimal(material.merma_corte_kerf or Decimal("0.0000"))

    if longitud_comercial <= Decimal("0"):
        raise ValidationError("La longitud o cantidad comercial del material debe ser mayor a 0.")
    if medida <= Decimal("0"):
        raise ValidationError("La medida requerida por pieza debe ser mayor a 0.")
    if cant_piezas_dec <= Decimal("0"):
        raise ValidationError("La cantidad de piezas debe ser mayor a 0.")
    if kerf < Decimal("0"):
        raise ValidationError("El margen de merma por corte (kerf) no puede ser negativo.")
    if medida > longitud_comercial:
        raise ValidationError(
            f"La medida requerida ({medida} {material.unidad_consumo_efectiva}) supera la presentación comercial "
            f"de {material.codigo_nuevo} ({longitud_comercial} {material.unidad_consumo_efectiva})."
        )

    # Número máximo de piezas completas por unidad comercial considerando kerf entre cortes
    piezas_por_unidad = int((longitud_comercial + kerf) // (medida + kerf))
    if piezas_por_unidad < 1:
        piezas_por_unidad = 1

    cant_entera = int(math.ceil(float(cant_piezas_dec)))
    unidades_comerciales = int(math.ceil(cant_entera / piezas_por_unidad))
    piezas_ultima = cant_entera - (unidades_comerciales - 1) * piezas_por_unidad

    def _calcular_sobrante_tramo(num_piezas_tramo: int) -> Decimal:
        if num_piezas_tramo <= 0:
            return longitud_comercial.quantize(Decimal("0.0001"))
        consumo_sin_corte_final = (medida * num_piezas_tramo) + (kerf * max(0, num_piezas_tramo - 1))
        sobrante_bruto = longitud_comercial - consumo_sin_corte_final
        if sobrante_bruto <= Decimal("0"):
            return Decimal("0.0000")
        # Si hay sobrante tras la última pieza, se ejecuta un corte adicional (descuenta kerf)
        sobrante_neto = max(Decimal("0.0000"), sobrante_bruto - kerf)
        return sobrante_neto.quantize(Decimal("0.0001"))

    sobrante_por_unidad_completa = _calcular_sobrante_tramo(piezas_por_unidad)
    sobrante_ultima_unidad = _calcular_sobrante_tramo(piezas_ultima)

    costo_unitario_consumo = material.costo_unitario_consumo
    costo_proporcional_por_pieza = (medida * costo_unitario_consumo).quantize(Decimal("0.01"))
    umbral = Decimal(material.umbral_minimo_retal or Decimal("0.0000"))

    es_retal_aprovechable = sobrante_ultima_unidad > Decimal("0.0000") and sobrante_ultima_unidad >= umbral
    valor_sobrante_ultima = (sobrante_ultima_unidad * costo_unitario_consumo).quantize(Decimal("0.01"))
    valor_retal_estimado = valor_sobrante_ultima if es_retal_aprovechable else Decimal("0.00")
    valor_merma_estimado = Decimal("0.00") if es_retal_aprovechable else valor_sobrante_ultima

    return {
        "material": material,
        "unidad_compra": material.get_unidad_compra_display(),
        "unidad_consumo": material.unidad_consumo_efectiva,
        "longitud_comercial": longitud_comercial.quantize(Decimal("0.0001")),
        "medida_pieza": medida.quantize(Decimal("0.0001")),
        "kerf": kerf.quantize(Decimal("0.0001")),
        "piezas_por_unidad": piezas_por_unidad,
        "unidades_comerciales_requeridas": unidades_comerciales,
        "piezas_en_ultima_unidad": piezas_ultima,
        "sobrante_por_unidad_completa": sobrante_por_unidad_completa,
        "sobrante_ultima_unidad": sobrante_ultima_unidad,
        "umbral_minimo_retal": umbral.quantize(Decimal("0.0001")),
        "es_retal_aprovechable": es_retal_aprovechable,
        "costo_unitario_consumo": costo_unitario_consumo,
        "costo_proporcional_por_pieza": costo_proporcional_por_pieza,
        "valor_retal_estimado": valor_retal_estimado,
        "valor_merma_estimado": valor_merma_estimado,
    }


def siguiente_codigo_retal(material: CatalogoMaterial) -> str:
    cod_limpio = re.sub(r"[^A-Z0-9]+", "", (material.codigo_nuevo or "MAT").upper())[:12]
    prefijo = f"RET-{cod_limpio}-"
    existentes = RetalMaterial.objects.filter(codigo_retal__startswith=prefijo).values_list(
        "codigo_retal", flat=True
    )
    max_seq = 0
    for c in existentes:
        suf = c[len(prefijo):]
        if suf.isdigit():
            max_seq = max(max_seq, int(suf))
    return f"{prefijo}{max_seq + 1:04d}"


def buscar_retales_disponibles(
    material: CatalogoMaterial,
    medida_requerida: Decimal = Decimal("0.0001"),
):
    """Retorna retales DISPONIBLE con medida suficiente ordenados por Best-Fit (menor desperdicio primero)."""
    med = max(Decimal("0.0000"), Decimal(medida_requerida or Decimal("0.0000")))
    return (
        RetalMaterial.objects.filter(
            material=material,
            estado=RetalMaterial.Estado.DISPONIBLE,
            medida_disponible__gte=med,
        )
        .select_related("material", "orden_origen")
        .order_by("medida_disponible", "creado_en")
    )


def obtener_alertas_retales_orden(orden: OrdenProduccion, explosion_bom: list[dict]) -> list[dict]:
    """Identifica insumos del BOM de una orden que cuentan con retales DISPONIBLE antes de sacar material nuevo."""
    if not explosion_bom:
        return []
    insumo_ids = [row["insumo"].id for row in explosion_bom]
    retales_qs = (
        RetalMaterial.objects.filter(
            material_id__in=insumo_ids,
            estado=RetalMaterial.Estado.DISPONIBLE,
            medida_disponible__gt=Decimal("0.0000"),
        )
        .select_related("material", "orden_origen")
        .order_by("material_id", "medida_disponible")
    )
    por_material: dict[int, list[RetalMaterial]] = {}
    for r in retales_qs:
        por_material.setdefault(r.material_id, []).append(r)

    alertas = []
    for row in explosion_bom:
        insumo = row["insumo"]
        lista = por_material.get(insumo.id, [])
        if not lista:
            continue
        req = Decimal(row.get("requerido") or Decimal("0.00"))
        suficientes = [r for r in lista if r.medida_disponible >= req]
        total_disp = sum((r.medida_disponible for r in lista), Decimal("0.0000")).quantize(Decimal("0.01"))
        alertas.append(
            {
                "insumo": insumo,
                "requerido": req,
                "retales": lista,
                "mejor_retal": suficientes[0] if suficientes else lista[0],
                "cubre_completo": bool(suficientes),
                "total_medida_disponible": total_disp,
            }
        )
    return alertas


@transaction.atomic
def registrar_corte_y_retal(
    *,
    material: CatalogoMaterial,
    orden_origen: OrdenProduccion,
    medida_sobrante: Decimal,
    usuario,
    ubicacion_bodega: str = "",
    observaciones: str = "",
    umbral_override: Decimal | None = None,
    codigo_retal: str | None = None,
) -> dict:
    """
    Evalúa el sobrante de un corte en una orden:
    - Si medida_sobrante >= umbral mínimo: crea RetalMaterial DISPONIBLE con costo proporcional
      (se descuenta/acredita automáticamente a orden_origen en calcular_rentabilidad()).
    - Si medida_sobrante < umbral mínimo: se asume como merma cargada a orden_origen (no crea retal acreditable).
    """
    if orden_origen.estado in ESTADOS_OP_BLOQUEADOS:
        raise ValidationError(
            f"La orden {orden_origen.codigo_op} está '{orden_origen.get_estado_display()}' y no admite registro de retales."
        )

    sobrante = Decimal(medida_sobrante or Decimal("0.0000")).quantize(Decimal("0.0001"))
    if sobrante < Decimal("0.0000"):
        raise ValidationError("La medida sobrante no puede ser negativa.")

    umbral = (
        Decimal(umbral_override).quantize(Decimal("0.0001"))
        if umbral_override is not None
        else Decimal(material.umbral_minimo_retal or Decimal("0.0000")).quantize(Decimal("0.0001"))
    )
    costo_u = material.costo_unitario_consumo
    valor_sobrante = (sobrante * costo_u).quantize(Decimal("0.01"))

    if sobrante > Decimal("0.0000") and sobrante >= umbral:
        cod = (codigo_retal or "").strip().upper() or siguiente_codigo_retal(material)
        retal = RetalMaterial(
            codigo_retal=cod,
            material=material,
            orden_origen=orden_origen,
            medida_inicial=sobrante,
            medida_disponible=sobrante,
            unidad_consumo=material.unidad_consumo_efectiva,
            costo_proporcional=valor_sobrante,
            estado=RetalMaterial.Estado.DISPONIBLE,
            ubicacion_bodega=(ubicacion_bodega or "").strip(),
            registrado_por=usuario,
            observaciones=(observaciones or "").strip(),
        )
        retal.full_clean()
        retal.save()

        registrar_auditoria(
            usuario=usuario,
            modulo="INVENTARIO",
            accion="REGISTRAR_RETAL",
            entidad="RetalMaterial",
            objeto_id=retal.pk,
            detalle={
                "codigo_retal": retal.codigo_retal,
                "material": material.codigo_nuevo,
                "orden_origen": orden_origen.codigo_op,
                "medida": str(sobrante),
                "unidad": retal.unidad_consumo,
                "costo_proporcional": str(valor_sobrante),
            },
        )
        return {
            "creado": True,
            "retal": retal,
            "es_merma": False,
            "valor_acreditado": valor_sobrante,
            "valor_merma": Decimal("0.00"),
        }

    registrar_auditoria(
        usuario=usuario,
        modulo="INVENTARIO",
        accion="REGISTRAR_MERMA_CORTE",
        entidad="OrdenProduccion",
        objeto_id=orden_origen.pk,
        detalle={
            "orden_origen": orden_origen.codigo_op,
            "material": material.codigo_nuevo,
            "sobrante": str(sobrante),
            "umbral_minimo": str(umbral),
            "valor_merma_cargado_op": str(valor_sobrante),
            "observaciones": (observaciones or "").strip(),
        },
    )
    return {
        "creado": False,
        "retal": None,
        "es_merma": True,
        "valor_acreditado": Decimal("0.00"),
        "valor_merma": valor_sobrante,
    }


@transaction.atomic
def asignar_retal_a_orden(
    *,
    retal: RetalMaterial,
    orden_destino: OrdenProduccion,
    usuario,
    medida_a_consumir: Decimal | None = None,
    observaciones: str = "",
) -> dict:
    """
    Asigna y consume un RetalMaterial DISPONIBLE en una orden destino (sin duplicar salida en Kardex).
    Soporta consumo total o parcial (si el sobrante >= umbral mínimo crea sub-retal con trazabilidad).
    """
    retal_lock = (
        RetalMaterial.objects.select_for_update()
        .select_related("material", "orden_origen")
        .get(pk=retal.pk)
    )
    if retal_lock.estado != RetalMaterial.Estado.DISPONIBLE:
        raise ValidationError(
            f"El retal {retal_lock.codigo_retal} no está disponible (estado: {retal_lock.get_estado_display()})."
        )
    if orden_destino.estado in ESTADOS_OP_BLOQUEADOS:
        raise ValidationError(
            f"La orden destino {orden_destino.codigo_op} está '{orden_destino.get_estado_display()}'."
        )

    disponible = retal_lock.medida_disponible
    if medida_a_consumir is not None:
        consumo = Decimal(medida_a_consumir).quantize(Decimal("0.0001"))
        if consumo <= Decimal("0.0000"):
            raise ValidationError("La medida a consumir del retal debe ser mayor a 0.")
        if consumo > disponible:
            raise ValidationError(
                f"La medida solicitada ({consumo}) supera la medida disponible del retal ({disponible})."
            )
    else:
        consumo = disponible

    restante = (disponible - consumo).quantize(Decimal("0.0001"))
    subretal = None
    costo_total_retal = retal_lock.costo_proporcional
    costo_asignado_neto = costo_total_retal

    obs_extra = (observaciones or "").strip()
    nota = f"Asignado a {orden_destino.codigo_op} ({consumo} {retal_lock.unidad_consumo}). {obs_extra}".strip()
    retal_lock.estado = RetalMaterial.Estado.ASIGNADO
    retal_lock.orden_destino = orden_destino
    retal_lock.medida_disponible = Decimal("0.0000")
    retal_lock.observaciones = f"{retal_lock.observaciones}\n{nota}".strip() if retal_lock.observaciones else nota
    retal_lock.full_clean()
    retal_lock.save()

    umbral = Decimal(retal_lock.material.umbral_minimo_retal or Decimal("0.0000"))
    if restante > Decimal("0.0000") and restante >= umbral and disponible > Decimal("0.0000"):
        costo_usado = (costo_total_retal * (consumo / disponible)).quantize(Decimal("0.01"))
        costo_restante = max(Decimal("0.00"), (costo_total_retal - costo_usado).quantize(Decimal("0.01")))
        costo_asignado_neto = costo_usado
        subretal = RetalMaterial(
            codigo_retal=siguiente_codigo_retal(retal_lock.material),
            material=retal_lock.material,
            orden_origen=orden_destino,
            retal_padre=retal_lock,
            medida_inicial=restante,
            medida_disponible=restante,
            unidad_consumo=retal_lock.unidad_consumo,
            costo_proporcional=costo_restante,
            estado=RetalMaterial.Estado.DISPONIBLE,
            ubicacion_bodega=retal_lock.ubicacion_bodega,
            registrado_por=usuario,
            observaciones=f"Sobrante aprovechable de {retal_lock.codigo_retal}",
        )
        subretal.full_clean()
        subretal.save()

    registrar_auditoria(
        usuario=usuario,
        modulo="INVENTARIO",
        accion="ASIGNAR_RETAL_ORDEN",
        entidad="RetalMaterial",
        objeto_id=retal_lock.pk,
        detalle={
            "codigo_retal": retal_lock.codigo_retal,
            "material": retal_lock.material.codigo_nuevo,
            "orden_origen": retal_lock.orden_origen.codigo_op,
            "orden_destino": orden_destino.codigo_op,
            "medida_consumida": str(consumo),
            "costo_asignado_neto": str(costo_asignado_neto),
            "subretal": subretal.codigo_retal if subretal else None,
        },
    )
    return {
        "retal_usado": retal_lock,
        "subretal_generado": subretal,
        "medida_consumida": consumo,
        "costo_asignado_neto": costo_asignado_neto,
    }


@transaction.atomic
def marcar_retal_merma_chatarra(
    *,
    retal: RetalMaterial,
    motivo: str,
    usuario,
) -> RetalMaterial:
    """Pasa un retal DISPONIBLE a MERMA_CHATARRA, revirtiendo su crédito sobre la orden origen."""
    retal_lock = RetalMaterial.objects.select_for_update().select_related("orden_origen", "material").get(pk=retal.pk)
    if retal_lock.estado != RetalMaterial.Estado.DISPONIBLE:
        raise ValidationError("Solo se pueden dar de baja como merma/chatarra los retales en estado DISPONIBLE.")
    motivo_clean = (motivo or "").strip()
    if not motivo_clean:
        raise ValidationError("Debe registrar un motivo obligatorio para marcar el retal como merma/chatarra.")

    retal_lock.estado = RetalMaterial.Estado.MERMA_CHATARRA
    retal_lock.medida_disponible = Decimal("0.0000")
    nota = f"[MERMA/CHATARRA] {motivo_clean}"
    retal_lock.observaciones = f"{retal_lock.observaciones}\n{nota}".strip() if retal_lock.observaciones else nota
    retal_lock.full_clean()
    retal_lock.save()

    registrar_auditoria(
        usuario=usuario,
        modulo="INVENTARIO",
        accion="RETAL_MERMA_CHATARRA",
        entidad="RetalMaterial",
        objeto_id=retal_lock.pk,
        detalle={
            "codigo_retal": retal_lock.codigo_retal,
            "orden_origen": retal_lock.orden_origen.codigo_op,
            "costo_revertido": str(retal_lock.costo_proporcional),
            "motivo": motivo_clean,
        },
    )
    return retal_lock
