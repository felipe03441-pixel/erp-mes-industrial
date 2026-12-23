from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import (
    CatalogoMaterial,
    Conjunto,
    DetalleRemisionDespacho,
    HistorialCambioItemOrden,
    ItemOrdenProduccion,
    MovimientoInventario,
    NovedadDespacho,
    OrdenProduccion,
    ProrrateoFlete,
    RemisionDespacho,
    RetalMaterial,
    TrasladoOrden,
    UbicacionDestino,
    ViajeFlete,
)
from .services import (
    obtener_costo_unitario_bom_producto,
    precargar_despiece_item_orden,
    registrar_auditoria,
    registrar_movimiento_kardex,
)
from .services_retales import asignar_retal_a_orden
from .templatetags.moneda import formatear_cop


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
                f"La suma de montos asignados ({formatear_cop(suma_monto)}) debe ser igual al valor total del viaje ({formatear_cop(valor_total)})."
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
                    f"Alerta presupuestal en {op.codigo_op}: flete acumulado {formatear_cop(acum)} supera el tope ofertado ({formatear_cop(tope)})."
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


ESTADOS_OP_BLOQUEADOS_TRASLADO = (
    OrdenProduccion.Estado.CERRADA,
    OrdenProduccion.Estado.ANULADA,
)


def _validar_ordenes_traslado(orden_origen: OrdenProduccion, orden_destino: OrdenProduccion) -> None:
    if orden_origen.pk == orden_destino.pk:
        raise ValidationError("La orden origen y la orden destino del traslado deben ser distintas.")
    if orden_origen.estado in ESTADOS_OP_BLOQUEADOS_TRASLADO:
        raise ValidationError(
            f"La orden origen {orden_origen.codigo_op} está '{orden_origen.get_estado_display()}'."
        )
    if orden_destino.estado in ESTADOS_OP_BLOQUEADOS_TRASLADO:
        raise ValidationError(
            f"La orden destino {orden_destino.codigo_op} está '{orden_destino.get_estado_display()}'."
        )


@transaction.atomic
def trasladar_materia_prima_entre_ordenes(
    *,
    fecha_traslado,
    orden_origen: OrdenProduccion,
    orden_destino: OrdenProduccion,
    material: CatalogoMaterial,
    cantidad: Decimal,
    registrado_por,
    costo_unitario: Decimal | None = None,
    remision_origen: RemisionDespacho | None = None,
    descripcion: str = "",
    observaciones: str = "",
) -> TrasladoOrden:
    """Traslada costo de materia prima asignada entre dos órdenes activas sin duplicar salidas en Kardex."""
    _validar_ordenes_traslado(orden_origen, orden_destino)
    qty = Decimal(cantidad).quantize(Decimal("0.01"))
    if qty <= Decimal("0.00"):
        raise ValidationError("La cantidad trasladada debe ser mayor a 0.")

    costo_u = (
        Decimal(costo_unitario).quantize(Decimal("0.01"))
        if costo_unitario is not None and Decimal(costo_unitario) > Decimal("0")
        else material.costo_unitario_consumo
    )
    costo_total = (qty * costo_u).quantize(Decimal("0.01"))
    if costo_total <= Decimal("0.00"):
        raise ValidationError("El costo total del traslado de materia prima debe ser mayor a $0.")

    tr = TrasladoOrden(
        fecha_traslado=fecha_traslado,
        remision_origen=remision_origen,
        orden_origen=orden_origen,
        orden_destino=orden_destino,
        material=material,
        tipo_costo=TrasladoOrden.TipoCosto.PIEZAS,
        categoria_traslado=TrasladoOrden.CategoriaTraslado.MATERIA_PRIMA,
        descripcion=(descripcion or "").strip() or f"Traslado MP {material.codigo_nuevo} ({material.descripcion})"[:200],
        cantidad=qty,
        costo_unitario=costo_u,
        costo_total=costo_total,
        afecta_items_orden=False,
        registrado_por=registrado_por,
        observaciones=(observaciones or "").strip(),
    )
    tr.full_clean()
    tr.save()

    registrar_auditoria(
        usuario=registrado_por,
        modulo="LOGISTICA",
        accion="TRASLADO_MATERIA_PRIMA",
        entidad="TrasladoOrden",
        objeto_id=tr.pk,
        detalle={
            "origen": orden_origen.codigo_op,
            "destino": orden_destino.codigo_op,
            "material": material.codigo_nuevo,
            "cantidad": str(qty),
            "costo_total": str(tr.costo_total),
        },
    )
    return tr


@transaction.atomic
def trasladar_retal_entre_ordenes(
    *,
    fecha_traslado,
    retal: RetalMaterial,
    orden_destino: OrdenProduccion,
    registrado_por,
    observaciones: str = "",
) -> TrasladoOrden:
    """
    Traslada un RetalMaterial DISPONIBLE hacia una orden destino:
    - Asigna el retal a orden_destino (sin salida adicional en Kardex).
    - Deja registro en TrasladoOrden con afecta_items_orden=True (sin doble ajuste contable).
    """
    retal_lock = RetalMaterial.objects.select_for_update().select_related("orden_origen", "material").get(pk=retal.pk)
    _validar_ordenes_traslado(retal_lock.orden_origen, orden_destino)
    medida = retal_lock.medida_disponible.quantize(Decimal("0.01"))
    if medida <= Decimal("0.00"):
        raise ValidationError("El retal no tiene medida disponible para trasladar.")

    costo_total = retal_lock.costo_proporcional
    if costo_total <= Decimal("0.00"):
        costo_total = (retal_lock.medida_disponible * retal_lock.material.costo_unitario_consumo).quantize(Decimal("0.01"))
    if costo_total <= Decimal("0.00"):
        raise ValidationError("El retal no tiene un costo proporcional positivo para registrar traslado.")

    costo_u = (costo_total / medida).quantize(Decimal("0.01"))
    asignar_retal_a_orden(
        retal=retal_lock,
        orden_destino=orden_destino,
        usuario=registrado_por,
        observaciones=observaciones,
    )

    tr = TrasladoOrden(
        fecha_traslado=fecha_traslado,
        remision_origen=None,
        orden_origen=retal_lock.orden_origen,
        orden_destino=orden_destino,
        material=retal_lock.material,
        tipo_costo=TrasladoOrden.TipoCosto.PIEZAS,
        categoria_traslado=TrasladoOrden.CategoriaTraslado.RETAL,
        retal=retal_lock,
        descripcion=f"Traslado Retal {retal_lock.codigo_retal} ({retal_lock.material.codigo_nuevo})"[:200],
        cantidad=medida,
        costo_unitario=costo_u,
        costo_total=costo_total,
        afecta_items_orden=True,
        registrado_por=registrado_por,
        observaciones=(observaciones or "").strip(),
    )
    tr.full_clean()
    tr.save()

    registrar_auditoria(
        usuario=registrado_por,
        modulo="LOGISTICA",
        accion="TRASLADO_RETAL",
        entidad="TrasladoOrden",
        objeto_id=tr.pk,
        detalle={
            "retal": retal_lock.codigo_retal,
            "origen": retal_lock.orden_origen.codigo_op,
            "destino": orden_destino.codigo_op,
            "medida": str(medida),
            "costo_total": str(costo_total),
        },
    )
    return tr


@transaction.atomic
def trasladar_pieza_entre_ordenes(
    *,
    fecha_traslado,
    item_origen: ItemOrdenProduccion,
    orden_destino: OrdenProduccion,
    cantidad: Decimal,
    registrado_por,
    cantidad_fabricada_a_trasladar: Decimal = Decimal("0.00"),
    conjunto_origen: Conjunto | None = None,
    remision_origen: RemisionDespacho | None = None,
    observaciones: str = "",
) -> TrasladoOrden:
    """
    Traslada piezas (pendientes o ya fabricadas) desde un ItemOrdenProduccion de la orden origen
    hacia la orden destino:
    - Resta cantidad_ofertada (y cantidad_fabricada si aplica) y costo de la orden origen.
    - Suma cantidad_ofertada (y cantidad_fabricada si aplica) y costo en la orden destino.
    - Deja trazabilidad en TrasladoOrden, HistorialCambioItemOrden (ambas OP) y AuditLog.
    - NO genera movimientos de Kardex (efecto físico en bodega = 0) ni duplica ajustes en rentabilidad.
    """
    it_orig = (
        ItemOrdenProduccion.objects.select_for_update()
        .select_related("orden", "producto")
        .get(pk=item_origen.pk)
    )
    orden_origen = it_orig.orden
    _validar_ordenes_traslado(orden_origen, orden_destino)

    qty = Decimal(cantidad).quantize(Decimal("0.01"))
    qty_fab = Decimal(cantidad_fabricada_a_trasladar or Decimal("0.00")).quantize(Decimal("0.01"))

    if qty <= Decimal("0.00"):
        raise ValidationError("La cantidad de piezas a trasladar debe ser mayor a 0.")
    if qty > it_orig.cantidad_ofertada:
        raise ValidationError(
            f"No hay suficiente cantidad ofertada de {it_orig.producto.codigo_nuevo} en {orden_origen.codigo_op} "
            f"(disponible: {it_orig.cantidad_ofertada}, solicitado: {qty})."
        )
    if qty_fab < Decimal("0.00") or qty_fab > qty:
        raise ValidationError("La cantidad fabricada a trasladar debe estar entre 0 y la cantidad total trasladada.")
    if qty_fab > it_orig.cantidad_fabricada:
        raise ValidationError(
            f"La orden {orden_origen.codigo_op} solo tiene {it_orig.cantidad_fabricada} unidades fabricadas "
            f"de {it_orig.producto.codigo_nuevo} (solicitadas: {qty_fab})."
        )

    nueva_ofertada_origen = (it_orig.cantidad_ofertada - qty).quantize(Decimal("0.01"))
    nueva_fabricada_origen = (it_orig.cantidad_fabricada - qty_fab).quantize(Decimal("0.01"))
    if nueva_ofertada_origen == Decimal("0.00") and nueva_fabricada_origen > Decimal("0.00"):
        raise ValidationError(
            "Al trasladar el 100 % de la oferta de una pieza debes incluir también las unidades ya fabricadas."
        )

    costo_u = it_orig.costo_unitario_bom
    if costo_u <= Decimal("0.00"):
        costo_u = obtener_costo_unitario_bom_producto(it_orig.producto)
    costo_total = (qty * costo_u).quantize(Decimal("0.01"))
    if costo_total <= Decimal("0.00"):
        raise ValidationError(
            f"El ítem {it_orig.producto.codigo_nuevo} requiere un costo unitario mayor a $0 para trasladarse."
        )

    # Destino: crear o acumular
    it_dest = (
        ItemOrdenProduccion.objects.select_for_update()
        .filter(orden=orden_destino, producto=it_orig.producto)
        .first()
    )
    if it_dest:
        cant_dest_antes = it_dest.cantidad_ofertada
        it_dest.cantidad_ofertada = (it_dest.cantidad_ofertada + qty).quantize(Decimal("0.01"))
        it_dest.cantidad_fabricada = (it_dest.cantidad_fabricada + qty_fab).quantize(Decimal("0.01"))
        if it_dest.costo_unitario_bom <= Decimal("0.00"):
            it_dest.costo_unitario_bom = costo_u
        it_dest.full_clean()
        it_dest.save()
    else:
        cant_dest_antes = Decimal("0.00")
        it_dest = ItemOrdenProduccion(
            orden=orden_destino,
            producto=it_orig.producto,
            cantidad_ofertada=qty,
            cantidad_fabricada=qty_fab,
            costo_unitario_bom=costo_u,
        )
        it_dest.full_clean()
        it_dest.save()
        precargar_despiece_item_orden(it_dest)

    # Origen: restar o eliminar limpiamente (reasignando reportes históricos si se traslada 100 %)
    cant_orig_antes = it_orig.cantidad_ofertada
    item_orig_ref = it_orig
    if nueva_ofertada_origen > Decimal("0.00"):
        it_orig.cantidad_ofertada = nueva_ofertada_origen
        it_orig.cantidad_fabricada = nueva_fabricada_origen
        it_orig.full_clean()
        it_orig.save()
        tipo_hist_orig = HistorialCambioItemOrden.TipoCambio.CANTIDAD_AJUSTADA
    else:
        if it_orig.reportes_produccion.exists():
            it_orig.reportes_produccion.update(item_orden=it_dest)
        it_orig.delete()
        item_orig_ref = None
        tipo_hist_orig = HistorialCambioItemOrden.TipoCambio.ELIMINADO

    motivo_base = (observaciones or "").strip()
    obs_fab = f" (incluye {qty_fab} fabricadas)" if qty_fab > Decimal("0.00") else ""
    motivo_orig = f"Traslado saliente a {orden_destino.codigo_op}{obs_fab}. {motivo_base}".strip()[:250]
    motivo_dest = f"Traslado entrante desde {orden_origen.codigo_op}{obs_fab}. {motivo_base}".strip()[:250]

    HistorialCambioItemOrden.objects.create(
        orden=orden_origen,
        item=item_orig_ref,
        producto=it_dest.producto,
        conjunto_origen=conjunto_origen,
        tipo_cambio=tipo_hist_orig,
        cantidad_anterior=cant_orig_antes,
        cantidad_nueva=nueva_ofertada_origen,
        motivo=motivo_orig,
        registrado_por=registrado_por,
    )
    HistorialCambioItemOrden.objects.create(
        orden=orden_destino,
        item=it_dest,
        producto=it_dest.producto,
        conjunto_origen=conjunto_origen,
        tipo_cambio=(
            HistorialCambioItemOrden.TipoCambio.AGREGADO
            if cant_dest_antes == Decimal("0.00")
            else HistorialCambioItemOrden.TipoCambio.CANTIDAD_AJUSTADA
        ),
        cantidad_anterior=cant_dest_antes,
        cantidad_nueva=it_dest.cantidad_ofertada,
        motivo=motivo_dest,
        registrado_por=registrado_por,
    )

    if conjunto_origen is not None:
        categoria = TrasladoOrden.CategoriaTraslado.CONJUNTO
    elif qty_fab > Decimal("0.00"):
        categoria = TrasladoOrden.CategoriaTraslado.PIEZA_FABRICADA
    else:
        categoria = TrasladoOrden.CategoriaTraslado.PIEZA_PENDIENTE

    tr = TrasladoOrden(
        fecha_traslado=fecha_traslado,
        remision_origen=remision_origen,
        orden_origen=orden_origen,
        orden_destino=orden_destino,
        material=it_dest.producto,
        tipo_costo=TrasladoOrden.TipoCosto.PIEZAS,
        categoria_traslado=categoria,
        item_origen=item_orig_ref,
        item_destino=it_dest,
        conjunto_origen=conjunto_origen,
        descripcion=f"Traslado {it_dest.producto.codigo_nuevo} ({qty} und{obs_fab})"[:200],
        cantidad=qty,
        cantidad_fabricada_trasladada=qty_fab,
        costo_unitario=costo_u,
        costo_total=costo_total,
        afecta_items_orden=True,
        registrado_por=registrado_por,
        observaciones=motivo_base,
    )
    tr.full_clean()
    tr.save()

    registrar_auditoria(
        usuario=registrado_por,
        modulo="LOGISTICA",
        accion="TRASLADO_PIEZA_ORDEN",
        entidad="TrasladoOrden",
        objeto_id=tr.pk,
        detalle={
            "origen": orden_origen.codigo_op,
            "destino": orden_destino.codigo_op,
            "producto": it_dest.producto.codigo_nuevo,
            "cantidad": str(qty),
            "cantidad_fabricada": str(qty_fab),
            "costo_total": str(tr.costo_total),
            "conjunto": conjunto_origen.codigo if conjunto_origen else None,
        },
    )
    return tr


@transaction.atomic
def trasladar_conjunto_entre_ordenes(
    *,
    fecha_traslado,
    orden_origen: OrdenProduccion,
    orden_destino: OrdenProduccion,
    conjunto: Conjunto,
    cantidad_kits: Decimal,
    registrado_por,
    incluir_fabricadas: bool = False,
    observaciones: str = "",
) -> list[TrasladoOrden]:
    """
    Traslada de forma atómica todos los componentes de un Conjunto desde orden_origen hacia orden_destino.
    Si falta algún componente en la orden origen, hace rollback completo (todo o nada).
    """
    _validar_ordenes_traslado(orden_origen, orden_destino)
    qty_kits = Decimal(cantidad_kits)
    if qty_kits <= Decimal("0"):
        raise ValidationError("La cantidad de conjuntos a trasladar debe ser mayor a 0.")

    componentes = list(conjunto.componentes.select_related("material").order_by("material__codigo_nuevo"))
    if not componentes:
        raise ValidationError(f"El conjunto '{conjunto.codigo}' no tiene componentes configurados.")

    traslados_creados: list[TrasladoOrden] = []
    for comp in componentes:
        qty_comp = ((comp.cantidad_base * qty_kits) + (comp.cantidad_fija or Decimal("0"))).quantize(Decimal("0.01"))
        if qty_comp <= Decimal("0.00"):
            continue
        item_orig = ItemOrdenProduccion.objects.filter(orden=orden_origen, producto=comp.material).first()
        if not item_orig or item_orig.cantidad_ofertada < qty_comp:
            disponible = item_orig.cantidad_ofertada if item_orig else Decimal("0.00")
            raise ValidationError(
                f"La orden origen {orden_origen.codigo_op} no tiene suficiente cantidad del componente "
                f"{comp.material.codigo_nuevo} para trasladar {qty_kits}x {conjunto.codigo} "
                f"(requerido: {qty_comp}, disponible: {disponible})."
            )
        qty_fab = min(qty_comp, item_orig.cantidad_fabricada) if incluir_fabricadas else Decimal("0.00")
        tr = trasladar_pieza_entre_ordenes(
            fecha_traslado=fecha_traslado,
            item_origen=item_orig,
            orden_destino=orden_destino,
            cantidad=qty_comp,
            cantidad_fabricada_a_trasladar=qty_fab,
            conjunto_origen=conjunto,
            registrado_por=registrado_por,
            observaciones=f"Conjunto {conjunto.codigo} ({qty_kits}x). {(observaciones or '').strip()}".strip(),
        )
        traslados_creados.append(tr)

    return traslados_creados
