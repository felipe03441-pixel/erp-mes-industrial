from decimal import Decimal
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from .models import (
    AsignacionPlanta,
    CatalogoMaterial,
    Contratista,
    CostoMontajeContratista,
    DetalleRemisionContratista,
    HerramientaCustodia,
    ItemOrdenProduccion,
    Maquina,
    MovimientoHerramientaCustodia,
    MovimientoInventario,
    Operario,
    OrdenProduccion,
    ReclamoNoCalidad,
    RemisionHerramientaContratista,
    ServicioExternoOrden,
    Usuario,
)
from .services import registrar_auditoria, registrar_movimiento_kardex


def _usuario_puede_autorizar_gerencia(user) -> bool:
    return bool(
        getattr(user, "is_superuser", False)
        or getattr(user, "rol", None) in (Usuario.Rol.ADMINISTRADOR, Usuario.Rol.GERENCIA_COMERCIAL)
    )


@transaction.atomic
def registrar_asignacion_planta(
    *,
    orden: OrdenProduccion,
    operario: Operario,
    maquina: Maquina,
    fecha_trabajo,
    complejidad: str,
    actividad: str,
    horas_invertidas: Decimal,
    cantidad_producida: Decimal = Decimal("0.00"),
    estado_tarea: str = AsignacionPlanta.EstadoTarea.PROGRAMADA,
    item_orden: ItemOrdenProduccion | None = None,
    usuario=None,
) -> AsignacionPlanta:
    if not operario.activo:
        raise ValidationError(f"El operario {operario.nombre_completo} no está activo.")
    if maquina.estado_operativo != Maquina.EstadoOperativo.OPERATIVA:
        raise ValidationError(
            f"La máquina {maquina.codigo_maquina} está en estado '{maquina.get_estado_operativo_display()}' y no admite asignaciones."
        )

    asig = AsignacionPlanta(
        orden=orden,
        item_orden=item_orden,
        operario=operario,
        maquina=maquina,
        fecha_trabajo=fecha_trabajo,
        complejidad=complejidad,
        actividad=actividad.strip(),
        horas_invertidas=horas_invertidas,
        cantidad_producida=cantidad_producida or Decimal("0.00"),
        estado_tarea=estado_tarea,
    )
    asig.full_clean()
    asig.save()

    if orden.estado == OrdenProduccion.Estado.PROGRAMADA and estado_tarea == AsignacionPlanta.EstadoTarea.EN_EJECUCION:
        orden.estado = OrdenProduccion.Estado.EN_PROCESO
        orden.save(update_fields=["estado", "actualizado_en"])

    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion="ASIGNAR_PLANTA",
        entidad="AsignacionPlanta",
        objeto_id=asig.pk,
        detalle={
            "orden": orden.codigo_op,
            "item_orden": item_orden.producto.codigo_nuevo if item_orden else None,
            "operario": operario.codigo_operario,
            "maquina": maquina.codigo_maquina,
            "complejidad": complejidad,
            "horas": str(horas_invertidas),
            "costo": str(asig.costo_total_asignacion),
        },
    )
    return asig


@transaction.atomic
def actualizar_asignacion_planta(
    *,
    asignacion: AsignacionPlanta,
    estado_tarea: str,
    horas_invertidas: Decimal | None = None,
    cantidad_producida: Decimal | None = None,
    usuario=None,
) -> AsignacionPlanta:
    if estado_tarea not in dict(AsignacionPlanta.EstadoTarea.choices):
        raise ValidationError("Estado de tarea inválido.")
    asignacion.estado_tarea = estado_tarea
    if horas_invertidas is not None:
        asignacion.horas_invertidas = horas_invertidas
    if cantidad_producida is not None:
        asignacion.cantidad_producida = cantidad_producida
    asignacion.full_clean()
    asignacion.save()

    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion="ACTUALIZAR_ASIGNACION",
        entidad="AsignacionPlanta",
        objeto_id=asignacion.pk,
        detalle={
            "orden": asignacion.orden.codigo_op,
            "estado": estado_tarea,
            "horas": str(asignacion.horas_invertidas),
            "producido": str(asignacion.cantidad_producida),
        },
    )
    return asignacion


@transaction.atomic
def registrar_servicio_externo(
    *,
    orden: OrdenProduccion,
    numero_remision_tercero: str,
    proveedor_servicio: str,
    tipo_proceso: str,
    fecha_envio,
    peso_total_kg: Decimal,
    costo_total: Decimal,
    usuario=None,
) -> ServicioExternoOrden:
    srv = ServicioExternoOrden(
        orden=orden,
        numero_remision_tercero=numero_remision_tercero.strip().upper(),
        proveedor_servicio=proveedor_servicio.strip(),
        tipo_proceso=tipo_proceso,
        fecha_envio=fecha_envio,
        peso_total_kg=peso_total_kg or Decimal("0.00"),
        costo_total=costo_total,
        estado="EN_TERCERO",
    )
    srv.full_clean()
    srv.save()
    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion="REGISTRAR_SERVICIO_EXTERNO",
        entidad="ServicioExternoOrden",
        objeto_id=srv.pk,
        detalle={
            "orden": orden.codigo_op,
            "remision_tercero": srv.numero_remision_tercero,
            "proceso": tipo_proceso,
            "costo": str(costo_total),
        },
    )
    return srv


@transaction.atomic
def marcar_reingreso_servicio_externo(
    *, servicio: ServicioExternoOrden, fecha_retorno=None, usuario=None
) -> ServicioExternoOrden:
    servicio.estado = "REINGRESADO"
    servicio.fecha_retorno = fecha_retorno or timezone.localdate()
    servicio.save(update_fields=["estado", "fecha_retorno", "actualizado_en"])
    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion="REINGRESO_SERVICIO_EXTERNO",
        entidad="ServicioExternoOrden",
        objeto_id=servicio.pk,
        detalle={"orden": servicio.orden.codigo_op, "remision_tercero": servicio.numero_remision_tercero},
    )
    return servicio


@transaction.atomic
def mover_herramienta_custodia(
    *,
    herramienta: HerramientaCustodia,
    accion: str,
    usuario,
    operario: Operario | None = None,
    observacion: str = "",
) -> HerramientaCustodia:
    """
    Gestiona el ciclo de vida de herramientas retornables (aislado 100 % del Kardex de consumo):
    - ENTREGA_PLANTA: requiere herramienta DISPONIBLE y operario activo.
    - DEVOLUCION_PLANTA: retorna a DISPONIBLE.
    - REVISION: envía a EN_REVISION.
    - EXTRAVIO / BAJA: exige rol ADMIN o GERENCIA y motivo obligatorio.
    """
    obs = (observacion or "").strip()
    if accion == "ENTREGA_PLANTA":
        if herramienta.estado != HerramientaCustodia.Estado.DISPONIBLE:
            raise ValidationError(
                f"La herramienta {herramienta.codigo_activo} no está disponible (estado actual: {herramienta.get_estado_display()})."
            )
        if not operario:
            raise ValidationError("Debe seleccionar un operario para la entrega en planta.")
        herramienta.estado = HerramientaCustodia.Estado.ASIGNADA_PLANTA
        herramienta.operario_custodio = operario
        herramienta.contratista_custodio = None
        responsable = operario.nombre_completo
        evento = "ENTREGA_PLANTA"

    elif accion == "DEVOLUCION_PLANTA":
        if herramienta.estado == HerramientaCustodia.Estado.EN_POSESION_CONTRATISTA:
            raise ValidationError(
                "Esta herramienta está en posesión de un contratista; debe devolverse desde su Remisión a Contratista."
            )
        responsable = herramienta.operario_custodio.nombre_completo if herramienta.operario_custodio else ""
        herramienta.estado = HerramientaCustodia.Estado.DISPONIBLE
        herramienta.operario_custodio = None
        herramienta.contratista_custodio = None
        evento = "DEVOLUCION_PLANTA"

    elif accion == "REVISION":
        if herramienta.estado == HerramientaCustodia.Estado.EN_POSESION_CONTRATISTA:
            raise ValidationError("Primero registra la devolución desde la remisión del contratista.")
        responsable = herramienta.operario_custodio.nombre_completo if herramienta.operario_custodio else ""
        herramienta.estado = HerramientaCustodia.Estado.EN_REVISION
        herramienta.operario_custodio = None
        herramienta.contratista_custodio = None
        evento = "REVISION"

    elif accion in ("EXTRAVIO", "BAJA"):
        if not _usuario_puede_autorizar_gerencia(usuario):
            raise PermissionDenied("Solo Gerencia o Administrador pueden autorizar bajas o extravíos de herramientas.")
        if not obs:
            raise ValidationError("Debe registrar el motivo obligatorio para dar de baja o reportar extravío.")
        responsable = (
            herramienta.operario_custodio.nombre_completo
            if herramienta.operario_custodio
            else (herramienta.contratista_custodio.nombre_razon_social if herramienta.contratista_custodio else "")
        )
        herramienta.estado = (
            HerramientaCustodia.Estado.EXTRAVIADA if accion == "EXTRAVIO" else HerramientaCustodia.Estado.DADA_DE_BAJA
        )
        herramienta.operario_custodio = None
        herramienta.contratista_custodio = None
        herramienta.motivo_baja_o_extravio = obs
        herramienta.fecha_baja_o_extravio = timezone.localdate()
        evento = accion
    else:
        raise ValidationError(f"Acción de custodia inválida: {accion}")

    herramienta.full_clean()
    herramienta.save()

    MovimientoHerramientaCustodia.objects.create(
        herramienta=herramienta,
        tipo_evento=evento,
        responsable_nombre=responsable,
        registrado_por=usuario,
        observacion=obs,
    )
    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion=f"CUSTODIA_{evento}",
        entidad="HerramientaCustodia",
        objeto_id=herramienta.pk,
        detalle={"codigo": herramienta.codigo_activo, "estado": herramienta.estado, "responsable": responsable},
    )
    return herramienta


@transaction.atomic
def agregar_herramienta_remision_contratista(
    *,
    remision: RemisionHerramientaContratista,
    herramienta: HerramientaCustodia,
    observacion: str = "",
    usuario=None,
) -> DetalleRemisionContratista:
    if remision.estado in (
        RemisionHerramientaContratista.Estado.CERRADA_DEVUELTA,
        RemisionHerramientaContratista.Estado.CERRADA_CON_REPOSICION,
    ):
        raise ValidationError("No se pueden agregar herramientas a una remisión ya cerrada.")
    if herramienta.estado != HerramientaCustodia.Estado.DISPONIBLE:
        raise ValidationError(
            f"La herramienta {herramienta.codigo_activo} no está disponible (actual: {herramienta.get_estado_display()})."
        )

    det = DetalleRemisionContratista.objects.create(
        remision=remision,
        herramienta=herramienta,
        estado_item="EN_POSESION_CONTRATISTA",
        observacion=observacion.strip(),
    )

    herramienta.estado = HerramientaCustodia.Estado.EN_POSESION_CONTRATISTA
    herramienta.operario_custodio = None
    herramienta.contratista_custodio = remision.contratista
    herramienta.full_clean()
    herramienta.save()

    MovimientoHerramientaCustodia.objects.create(
        herramienta=herramienta,
        tipo_evento="PRESTAMO_CONTRATISTA",
        responsable_nombre=remision.contratista.nombre_razon_social,
        registrado_por=usuario,
        observacion=f"Préstamo en remisión {remision.numero_remision} ({remision.orden.codigo_op}). {observacion.strip()}".strip(),
    )
    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion="PRESTAMO_CONTRATISTA",
        entidad="DetalleRemisionContratista",
        objeto_id=det.pk,
        detalle={
            "remision": remision.numero_remision,
            "herramienta": herramienta.codigo_activo,
            "contratista": remision.contratista.codigo,
            "orden": remision.orden.codigo_op,
        },
    )
    return det


@transaction.atomic
def resolver_item_remision_contratista(
    *,
    detalle: DetalleRemisionContratista,
    nuevo_estado_item: str,
    valor_reposicion_aplicado: Decimal = Decimal("0.00"),
    observacion: str = "",
    usuario=None,
) -> DetalleRemisionContratista:
    if nuevo_estado_item not in ("DEVUELTA_CONFORME", "REPUESTA_FISICA", "COBRADA_REPOSICION"):
        raise ValidationError("Estado de resolución de herramienta inválido.")
    if detalle.estado_item != "EN_POSESION_CONTRATISTA":
        raise ValidationError("Este ítem ya fue resuelto anteriormente.")

    herramienta = detalle.herramienta
    obs_clean = observacion.strip()

    detalle.estado_item = nuevo_estado_item
    detalle.observacion = obs_clean
    if nuevo_estado_item == "COBRADA_REPOSICION":
        detalle.valor_reposicion_aplicado = (
            valor_reposicion_aplicado if valor_reposicion_aplicado > Decimal("0.00") else herramienta.valor_reposicion
        )
        herramienta.estado = HerramientaCustodia.Estado.EXTRAVIADA
        herramienta.motivo_baja_o_extravio = (
            obs_clean or f"Reposición cobrada al contratista en remisión {detalle.remision.numero_remision}"
        )
        herramienta.fecha_baja_o_extravio = timezone.localdate()
        evento = "EXTRAVIO"
    else:
        detalle.valor_reposicion_aplicado = Decimal("0.00")
        herramienta.estado = HerramientaCustodia.Estado.DISPONIBLE
        evento = "DEVOLUCION_CONTRATISTA"

    herramienta.contratista_custodio = None
    herramienta.operario_custodio = None
    herramienta.full_clean()
    herramienta.save()
    detalle.save()

    MovimientoHerramientaCustodia.objects.create(
        herramienta=herramienta,
        tipo_evento=evento,
        responsable_nombre=detalle.remision.contratista.nombre_razon_social,
        registrado_por=usuario,
        observacion=f"Resolución {nuevo_estado_item} en {detalle.remision.numero_remision}. {obs_clean}".strip(),
    )

    remision = detalle.remision
    pendientes = remision.detalles.filter(estado_item="EN_POSESION_CONTRATISTA").count()
    if pendientes > 0 and remision.estado == RemisionHerramientaContratista.Estado.EN_POSESION_CONTRATISTA:
        remision.estado = RemisionHerramientaContratista.Estado.DEVOLUCION_PARCIAL
        remision.save(update_fields=["estado", "actualizado_en"])

    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion="RESOLVER_HERRAMIENTA_CONTRATISTA",
        entidad="DetalleRemisionContratista",
        objeto_id=detalle.pk,
        detalle={
            "remision": remision.numero_remision,
            "herramienta": herramienta.codigo_activo,
            "estado_item": nuevo_estado_item,
        },
    )
    return detalle


@transaction.atomic
def cerrar_remision_contratista(
    *,
    remision: RemisionHerramientaContratista,
    numero_acta_cierre: str,
    usuario,
) -> RemisionHerramientaContratista:
    acta = (numero_acta_cierre or "").strip().upper()
    if not acta:
        raise ValidationError("Debe ingresar el número de acta de devolución o reposición para cerrar responsabilidad.")
    if not remision.detalles.exists():
        raise ValidationError("La remisión no tiene herramientas registradas.")
    if remision.detalles.filter(estado_item="EN_POSESION_CONTRATISTA").exists():
        raise ValidationError(
            "Bloqueo de custodia: aún existen herramientas en estado EN_POSESION_CONTRATISTA sin devolver ni reponer."
        )

    hubo_reposicion = remision.detalles.filter(estado_item__in=["REPUESTA_FISICA", "COBRADA_REPOSICION"]).exists()
    remision.numero_acta_cierre = acta
    remision.fecha_cierre = timezone.localdate()
    remision.estado = (
        RemisionHerramientaContratista.Estado.CERRADA_CON_REPOSICION
        if hubo_reposicion
        else RemisionHerramientaContratista.Estado.CERRADA_DEVUELTA
    )
    remision.full_clean()
    remision.save()

    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion="CERRAR_REMISION_CONTRATISTA",
        entidad="RemisionHerramientaContratista",
        objeto_id=remision.pk,
        detalle={"remision": remision.numero_remision, "acta": acta, "estado": remision.estado},
    )
    return remision


@transaction.atomic
def registrar_costo_montaje(
    *,
    orden: OrdenProduccion,
    contratista: Contratista,
    fecha_actividad,
    concepto: str,
    costo_mano_obra: Decimal,
    documento_soporte: str,
    registrado_por,
) -> CostoMontajeContratista:
    costo = CostoMontajeContratista(
        orden=orden,
        contratista=contratista,
        fecha_actividad=fecha_actividad,
        concepto=concepto.strip(),
        costo_mano_obra=costo_mano_obra,
        documento_soporte=documento_soporte.strip(),
        registrado_por=registrado_por,
    )
    costo.full_clean()
    costo.save()

    registrar_auditoria(
        usuario=registrado_por,
        modulo="PLANTA",
        accion="REGISTRAR_MONTAJE_CONTRATISTA",
        entidad="CostoMontajeContratista",
        objeto_id=costo.pk,
        detalle={
            "orden": orden.codigo_op,
            "contratista": contratista.codigo,
            "costo": str(costo_mano_obra),
        },
    )
    return costo


@transaction.atomic
def registrar_reclamo_no_calidad(
    *,
    orden: OrdenProduccion,
    fecha_reclamo,
    descripcion_defecto: str,
    costo_mano_obra_reproceso: Decimal,
    requiere_material_extra: bool,
    usuario,
    pieza: CatalogoMaterial | None = None,
    contratista_reporta: Contratista | None = None,
) -> ReclamoNoCalidad:
    """
    Registra un reclamo de no calidad / reproceso ligado a la orden.
    Si requiere material extra, nace como ABIERTO con requiere_material_extra=False hasta
    que Gerencia/Administrador autorice explícitamente el despacho de material en Kardex,
    o si el usuario actual es Gerencia/Administrador se deja habilitado para autorización directa.
    """
    autorizado_por = usuario if (requiere_material_extra and _usuario_puede_autorizar_gerencia(usuario)) else None
    if requiere_material_extra and autorizado_por is None:
        raise ValidationError(
            "Para marcar 'Requiere material adicional' se exige autorización de Gerencia o Administrador. "
            "Registra primero el reclamo sin material extra y solicita autorización en el botón correspondiente."
        )

    reclamo = ReclamoNoCalidad(
        orden=orden,
        pieza=pieza,
        contratista_reporta=contratista_reporta,
        fecha_reclamo=fecha_reclamo,
        descripcion_defecto=descripcion_defecto.strip(),
        requiere_material_extra=requiere_material_extra,
        autorizado_material_por=autorizado_por,
        costo_material_adicional=Decimal("0.00"),
        costo_mano_obra_reproceso=costo_mano_obra_reproceso or Decimal("0.00"),
        estado="ABIERTO",
    )
    reclamo.full_clean()
    reclamo.save()

    registrar_auditoria(
        usuario=usuario,
        modulo="PLANTA",
        accion="REGISTRAR_RECLAMO_NO_CALIDAD",
        entidad="ReclamoNoCalidad",
        objeto_id=reclamo.pk,
        detalle={
            "orden": orden.codigo_op,
            "costo_mod_reproceso": str(reclamo.costo_mano_obra_reproceso),
            "requiere_material_extra": requiere_material_extra,
        },
    )
    return reclamo


@transaction.atomic
def autorizar_material_extra_reproceso(
    *,
    reclamo: ReclamoNoCalidad,
    material_insumo: CatalogoMaterial,
    cantidad: Decimal,
    numero_nota_descuento: str,
    autorizado_por,
    observaciones: str = "",
) -> ReclamoNoCalidad:
    """
    Autoriza consumo adicional de materia prima por reproceso (solo Gerencia/Administrador):
    - Registra movimiento CONSUMO_REPROCESO en Kardex (descuenta stock real).
    - Suma el costo del material al costo_material_adicional y costo_total_reproceso de la orden.
    """
    if not _usuario_puede_autorizar_gerencia(autorizado_por):
        raise PermissionDenied("Solo Gerencia o Administrador pueden autorizar material extra para reprocesos.")
    if reclamo.movimiento_material_extra_id:
        raise ValidationError("Este reclamo ya tiene una nota de descuento de material extra aplicada.")
    if cantidad <= Decimal("0"):
        raise ValidationError("La cantidad de material adicional debe ser mayor a 0.")

    mov = registrar_movimiento_kardex(
        numero_documento=numero_nota_descuento,
        fecha_movimiento=timezone.localdate(),
        material=material_insumo,
        tipo_movimiento=MovimientoInventario.TipoMovimiento.CONSUMO_REPROCESO,
        cantidad=cantidad,
        costo_unitario=material_insumo.costo_referencia,
        registrado_por=autorizado_por,
        orden=reclamo.orden,
        observaciones=f"Nota descuento reproceso #{reclamo.pk}: {observaciones.strip()}".strip(),
    )

    costo_mat = (cantidad * material_insumo.costo_referencia).quantize(Decimal("0.01"))
    reclamo.requiere_material_extra = True
    reclamo.autorizado_material_por = autorizado_por
    reclamo.movimiento_material_extra = mov
    reclamo.costo_material_adicional = costo_mat
    if reclamo.estado == "ABIERTO":
        reclamo.estado = "EN_REPROCESO"
    reclamo.full_clean()
    reclamo.save()

    registrar_auditoria(
        usuario=autorizado_por,
        modulo="PLANTA",
        accion="AUTORIZAR_MATERIAL_REPROCESO",
        entidad="ReclamoNoCalidad",
        objeto_id=reclamo.pk,
        detalle={
            "orden": reclamo.orden.codigo_op,
            "nota": mov.numero_documento,
            "material": material_insumo.codigo_nuevo,
            "cantidad": str(cantidad),
            "costo_material": str(costo_mat),
        },
    )
    return reclamo
