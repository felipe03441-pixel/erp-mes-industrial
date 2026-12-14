from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import (
    CatalogoMaterial,
    DetalleRemisionDespacho,
    MovimientoInventario,
    NovedadDespacho,
    OrdenProduccion,
    ProrrateoFlete,
    RemisionDespacho,
    TrasladoOrden,
    UbicacionDestino,
    ViajeFlete,
)
from .services import registrar_auditoria, registrar_movimiento_kardex


def _remision_tiene_pendientes(remision: RemisionDespacho) -> bool:
    """Retorna True si la remisión tiene líneas incompletas o novedades sin resolver."""
    if remision.novedades.exclude(estado=NovedadDespacho.Estado.RESUELTA).exists():
        return True
    for det in remision.detalles.all():
        if det.cantidad_despachada < det.cantidad_solicitada:
            return True
    return False


@transaction.atomic
def agregar_linea_remision(
    *,
    remision: RemisionDespacho,
    material: CatalogoMaterial,
    cantidad_solicitada: Decimal,
    cantidad_despachada: Decimal,
    observacion_linea: str = "",
    usuario=None,
) -> DetalleRemisionDespacho:
    if remision.estado in (RemisionDespacho.Estado.ENTREGADA_CONFORME, RemisionDespacho.Estado.ANULADA):
        raise ValidationError("No se pueden modificar líneas de una remisión cerrada o anulada.")
    if cantidad_solicitada <= Decimal("0"):
        raise ValidationError("La cantidad solicitada debe ser mayor a 0.")
    if cantidad_despachada < Decimal("0"):
        raise ValidationError("La cantidad despachada no puede ser negativa.")

    det, _ = DetalleRemisionDespacho.objects.update_or_create(
        remision=remision,
        material=material,
        defaults={
            "cantidad_solicitada": cantidad_solicitada,
            "cantidad_despachada": cantidad_despachada,
            "observacion_linea": observacion_linea.strip(),
        },
    )
    if cantidad_despachada < cantidad_solicitada:
        remision.estado = RemisionDespacho.Estado.DESPACHO_PARCIAL
        remision.save(update_fields=["estado", "actualizado_en"])
        remision.orden.estado = OrdenProduccion.Estado.DESPACHO_PARCIAL
        remision.orden.save(update_fields=["estado", "actualizado_en"])

    registrar_auditoria(
        usuario=usuario,
        modulo="LOGISTICA",
        accion="AGREGAR_LINEA_REMISION",
        entidad="DetalleRemisionDespacho",
        objeto_id=det.pk,
        detalle={
            "remision": remision.numero_remision,
            "material": material.codigo_nuevo,
            "solicitada": str(cantidad_solicitada),
            "despachada": str(cantidad_despachada),
        },
    )
    return det


@transaction.atomic
def firmar_salida_remision(*, remision: RemisionDespacho, supervisor) -> RemisionDespacho:
    """
    Firma la salida física de planta por el Supervisor de Producción:
    - Exige al menos una línea de detalle.
    - Registra salidas idempotentes en Kardex (SALIDA_DESPACHO) por cada línea despachada > 0.
    - Si existen faltantes o novedades abiertas, mantiene estado DESPACHO_PARCIAL en remisión y orden.
    """
    detalles = list(remision.detalles.select_related("material").all())
    if not detalles:
        raise ValidationError("No se puede firmar salida de una remisión sin ítems cargados.")
    if remision.estado == RemisionDespacho.Estado.ANULADA:
        raise ValidationError("No se puede firmar una remisión anulada.")

    for det in detalles:
        if det.cantidad_despachada > Decimal("0"):
            ya_registrado = MovimientoInventario.objects.filter(
                numero_documento=remision.numero_remision,
                material=det.material,
                tipo_movimiento=MovimientoInventario.TipoMovimiento.SALIDA_DESPACHO,
            ).exists()
            if not ya_registrado:
                registrar_movimiento_kardex(
                    numero_documento=remision.numero_remision,
                    fecha_movimiento=remision.fecha_despacho,
                    material=det.material,
                    tipo_movimiento=MovimientoInventario.TipoMovimiento.SALIDA_DESPACHO,
                    cantidad=det.cantidad_despachada,
                    costo_unitario=det.material.costo_referencia,
                    registrado_por=supervisor,
                    orden=remision.orden,
                    observaciones=f"Salida confirmada por firma supervisor ({remision.numero_remision})",
                )

    remision.firmado_supervisor = supervisor
    remision.fecha_firma_supervisor = timezone.now()

    if _remision_tiene_pendientes(remision):
        remision.estado = RemisionDespacho.Estado.DESPACHO_PARCIAL
        remision.orden.estado = OrdenProduccion.Estado.DESPACHO_PARCIAL
        remision.orden.save(update_fields=["estado", "actualizado_en"])
    else:
        remision.estado = RemisionDespacho.Estado.DESPACHADA
        if remision.orden.estado == OrdenProduccion.Estado.PROGRAMADA:
            remision.orden.estado = OrdenProduccion.Estado.EN_PROCESO
            remision.orden.save(update_fields=["estado", "actualizado_en"])

    remision.save()
    registrar_auditoria(
        usuario=supervisor,
        modulo="LOGISTICA",
        accion="FIRMAR_SALIDA",
        entidad="RemisionDespacho",
        objeto_id=remision.pk,
        detalle={"remision": remision.numero_remision, "estado_resultante": remision.estado},
    )
    return remision


@transaction.atomic
def confirmar_entrega_campo(
    *,
    remision: RemisionDespacho,
    recibido_por_nombre: str,
    recibido_por_identificacion: str,
    usuario,
    intentar_cierre_conforme: bool = True,
) -> tuple[RemisionDespacho, str]:
    """
    Registra la recepción física en predio (doble firma).
    Regla de bloqueo: nunca cierra como ENTREGADA_CONFORME si existen faltantes o novedades abiertas.
    """
    if not remision.firmado_supervisor_id:
        raise ValidationError("La remisión debe tener primero la firma de salida del supervisor.")
    if not recibido_por_nombre.strip():
        raise ValidationError("Debe ingresar el nombre de la persona que recibe en campo.")

    remision.recibido_por_nombre = recibido_por_nombre.strip()
    remision.recibido_por_identificacion = recibido_por_identificacion.strip()
    remision.fecha_entrega_campo = timezone.now()

    tiene_pendientes = _remision_tiene_pendientes(remision)
    if tiene_pendientes or not intentar_cierre_conforme:
        remision.estado = RemisionDespacho.Estado.DESPACHO_PARCIAL
        remision.save()
        remision.orden.estado = OrdenProduccion.Estado.DESPACHO_PARCIAL
        remision.orden.save(update_fields=["estado", "actualizado_en"])
        msg = (
            f"Recepción en campo registrada para {remision.numero_remision}. "
            "Se mantiene en DESPACHO_PARCIAL por novedades/faltantes pendientes."
        )
    else:
        remision.estado = RemisionDespacho.Estado.ENTREGADA_CONFORME
        remision.full_clean()
        remision.save()
        msg = f"Remisión {remision.numero_remision} cerrada como ENTREGADA_CONFORME."

    registrar_auditoria(
        usuario=usuario,
        modulo="LOGISTICA",
        accion="CONFIRMAR_ENTREGA_CAMPO",
        entidad="RemisionDespacho",
        objeto_id=remision.pk,
        detalle={
            "remision": remision.numero_remision,
            "recibido_por": remision.recibido_por_nombre,
            "estado": remision.estado,
        },
    )
    return remision, msg


@transaction.atomic
def registrar_novedad_despacho(
    *,
    remision: RemisionDespacho,
    material: CatalogoMaterial,
    tipo_novedad: str,
    cantidad_afectada: Decimal,
    prioridad: str,
    area_responsable: str,
    descripcion: str,
    reportado_por,
) -> NovedadDespacho:
    """
    Registra faltante, sobrante o novedad de última hora pre-salida.
    Bloquea automáticamente la remisión y la orden en estado DESPACHO_PARCIAL.
    """
    nov = NovedadDespacho(
        orden=remision.orden,
        remision=remision,
        material=material,
        tipo_novedad=tipo_novedad,
        cantidad_afectada=cantidad_afectada,
        prioridad=prioridad,
        estado=NovedadDespacho.Estado.ABIERTA,
        area_responsable=area_responsable,
        descripcion=descripcion.strip(),
        reportado_por=reportado_por,
    )
    nov.full_clean()
    nov.save()

    if remision.estado != RemisionDespacho.Estado.ANULADA:
        remision.estado = RemisionDespacho.Estado.DESPACHO_PARCIAL
        remision.save(update_fields=["estado", "actualizado_en"])
    if remision.orden.estado not in (OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA):
        remision.orden.estado = OrdenProduccion.Estado.DESPACHO_PARCIAL
        remision.orden.save(update_fields=["estado", "actualizado_en"])

    registrar_auditoria(
        usuario=reportado_por,
        modulo="LOGISTICA",
        accion="REGISTRAR_NOVEDAD",
        entidad="NovedadDespacho",
        objeto_id=nov.pk,
        detalle={
            "orden": remision.orden.codigo_op,
            "remision": remision.numero_remision,
            "material": material.codigo_nuevo,
            "tipo": tipo_novedad,
            "cantidad": str(cantidad_afectada),
            "prioridad": prioridad,
        },
    )
    return nov


@transaction.atomic
def actualizar_estado_novedad(*, novedad: NovedadDespacho, nuevo_estado: str, usuario) -> NovedadDespacho:
    if nuevo_estado not in dict(NovedadDespacho.Estado.choices):
        raise ValidationError("Estado de novedad inválido.")
    novedad.estado = nuevo_estado
    novedad.fecha_resolucion = timezone.now() if nuevo_estado == NovedadDespacho.Estado.RESUELTA else None
    novedad.save(update_fields=["estado", "fecha_resolucion", "actualizado_en"])

    if novedad.orden.novedades_despacho.exclude(estado=NovedadDespacho.Estado.RESUELTA).exists():
        novedad.orden.estado = OrdenProduccion.Estado.DESPACHO_PARCIAL
        novedad.orden.save(update_fields=["estado", "actualizado_en"])

    registrar_auditoria(
        usuario=usuario,
        modulo="LOGISTICA",
        accion="ACTUALIZAR_NOVEDAD",
        entidad="NovedadDespacho",
        objeto_id=novedad.pk,
        detalle={"orden": novedad.orden.codigo_op, "nuevo_estado": nuevo_estado},
    )
    return novedad


@transaction.atomic
def registrar_traslado_entre_ordenes(
    *,
    fecha_traslado,
    remision_origen: RemisionDespacho,
    orden_destino: OrdenProduccion,
    tipo_costo: str,
    descripcion: str,
    cantidad: Decimal,
    costo_unitario: Decimal,
    registrado_por,
    material: CatalogoMaterial | None = None,
    observaciones: str = "",
) -> TrasladoOrden:
    """
    Reclasifica costo de orden_origen (-) a orden_destino (+) sin duplicar salidas en Kardex.
    """
    orden_origen = remision_origen.orden
    if orden_origen.pk == orden_destino.pk:
        raise ValidationError("La orden origen y la orden destino del traslado deben ser distintas.")
    if cantidad <= Decimal("0"):
        raise ValidationError("La cantidad trasladada debe ser mayor a 0.")
    if costo_unitario < Decimal("0"):
        raise ValidationError("El costo unitario no puede ser negativo.")

    costo_total = (cantidad * costo_unitario).quantize(Decimal("0.01"))
    if costo_total <= Decimal("0.00"):
        raise ValidationError("El costo total del traslado debe ser mayor a $0.")

    tr = TrasladoOrden(
        fecha_traslado=fecha_traslado,
        remision_origen=remision_origen,
        orden_origen=orden_origen,
        orden_destino=orden_destino,
        material=material,
        tipo_costo=tipo_costo,
        descripcion=descripcion.strip() or (material.descripcion if material else "Traslado de costo"),
        cantidad=cantidad,
        costo_unitario=costo_unitario,
        costo_total=costo_total,
        registrado_por=registrado_por,
        observaciones=observaciones.strip(),
    )
    tr.full_clean()
    tr.save()

    registrar_auditoria(
        usuario=registrado_por,
        modulo="LOGISTICA",
        accion="TRASLADO_ORDEN",
        entidad="TrasladoOrden",
        objeto_id=tr.pk,
        detalle={
            "remision": remision_origen.numero_remision,
            "origen": orden_origen.codigo_op,
            "destino": orden_destino.codigo_op,
            "tipo_costo": tipo_costo,
            "cantidad": str(cantidad),
            "costo_total": str(tr.costo_total),
        },
    )
    return tr


def _validar_y_normalizar_prorrateos(
    viaje: ViajeFlete, filas: list[dict]
) -> list[dict]:
    """
    Valida cuadre exacto en PESOS o en PORCENTAJE y retorna filas normalizadas con ambos campos.
    """
    if not filas:
        raise ValidationError("Debe asignar al menos una orden en el prorrateo del viaje.")

    ordenes_vistas = set()
    for f in filas:
        op = f["orden"]
        if op.pk in ordenes_vistas:
            raise ValidationError(f"La orden {op.codigo_op} está duplicada en el mismo viaje.")
        ordenes_vistas.add(op.pk)

    valor_total = viaje.valor_total_viaje.quantize(Decimal("0.01"))
    normalizadas = []

    if viaje.tipo_prorrateo == ViajeFlete.TipoProrrateo.PORCENTAJE:
        suma_pct = sum((Decimal(f["porcentaje_asignado"]) for f in filas), Decimal("0.00")).quantize(Decimal("0.01"))
        if suma_pct != Decimal("100.00"):
            raise ValidationError(
                f"La suma de porcentajes debe ser exactamente 100.00 % (actual: {suma_pct} %)."
            )
        acumulado_monto = Decimal("0.00")
        for idx, f in enumerate(filas):
            pct = Decimal(f["porcentaje_asignado"]).quantize(Decimal("0.01"))
            if idx == len(filas) - 1:
                monto = (valor_total - acumulado_monto).quantize(Decimal("0.01"))
            else:
                monto = (valor_total * pct / Decimal("100.00")).quantize(Decimal("0.01"))
                acumulado_monto += monto
            normalizadas.append(
                {
                    "orden": f["orden"],
                    "destino": f.get("destino") or f["orden"].destino,
                    "porcentaje_asignado": pct,
                    "monto_asignado": monto,
                }
            )
    else:
        suma_monto = sum((Decimal(f["monto_asignado"]) for f in filas), Decimal("0.00")).quantize(Decimal("0.01"))
        if suma_monto != valor_total:
            raise ValidationError(
                f"La suma de montos asignados (${suma_monto:,.2f}) debe ser igual al valor total del viaje (${valor_total:,.2f})."
            )
        for f in filas:
            monto = Decimal(f["monto_asignado"]).quantize(Decimal("0.01"))
            pct = ((monto / valor_total) * Decimal("100.00")).quantize(Decimal("0.01")) if valor_total > 0 else Decimal("0.00")
            normalizadas.append(
                {
                    "orden": f["orden"],
                    "destino": f.get("destino") or f["orden"].destino,
                    "porcentaje_asignado": pct,
                    "monto_asignado": monto,
                }
            )
    return normalizadas


def _verificar_alertas_tope_flete(ordenes: list[OrdenProduccion]) -> list[str]:
    alertas = []
    for op in ordenes:
        tope = op.cotizacion.tope_flete_ofertado
        if tope > Decimal("0.00"):
            acum = (
                op.prorrateos_flete.filter(viaje__es_urgencia_facturable_cliente=False).aggregate(
                    s=Sum("monto_asignado")
                )["s"]
                or Decimal("0.00")
            )
            if acum > tope:
                alertas.append(
                    f"Alerta presupuestal en {op.codigo_op}: flete acumulado ${acum:,.0f} supera el tope ofertado (${tope:,.0f})."
                )
    return alertas


@transaction.atomic
def guardar_viaje_con_prorrateo(
    *, viaje: ViajeFlete, filas_prorrateo: list[dict], usuario
) -> tuple[ViajeFlete, list[str]]:
    """Guarda (crea o actualiza) un viaje de flete y reemplaza sus líneas de prorrateo con cuadre exacto."""
    normalizadas = _validar_y_normalizar_prorrateos(viaje, filas_prorrateo)

    es_nuevo = viaje.pk is None
    if es_nuevo and not viaje.registrado_por_id:
        viaje.registrado_por = usuario
    viaje.full_clean()
    viaje.save()

    viaje.prorrateos.all().delete()
    ordenes_afectadas = []
    for item in normalizadas:
        ProrrateoFlete.objects.create(
            viaje=viaje,
            orden=item["orden"],
            destino=item["destino"],
            porcentaje_asignado=item["porcentaje_asignado"],
            monto_asignado=item["monto_asignado"],
        )
        ordenes_afectadas.append(item["orden"])

    alertas = _verificar_alertas_tope_flete(ordenes_afectadas)
    registrar_auditoria(
        usuario=usuario,
        modulo="LOGISTICA",
        accion="CREAR_FLETE" if es_nuevo else "ACTUALIZAR_PRORRATEO_FLETE",
        entidad="ViajeFlete",
        objeto_id=viaje.pk,
        detalle={
            "ruta": viaje.ruta_descripcion,
            "valor_total": str(viaje.valor_total_viaje),
            "tipo_prorrateo": viaje.tipo_prorrateo,
            "prorrateos": [
                {"op": i["orden"].codigo_op, "monto": str(i["monto_asignado"]), "pct": str(i["porcentaje_asignado"])}
                for i in normalizadas
            ],
        },
    )
    return viaje, alertas
