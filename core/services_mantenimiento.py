from datetime import timedelta
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Min, Q, Sum
from django.utils import timezone

from .models import AsignacionPlanta, Maquina, OrdenMantenimiento
from .services import registrar_auditoria


def sincronizar_estado_maquina_por_mantenimiento(maquina: Maquina) -> str:
    """
    Sincroniza Maquina.estado_operativo según sus órdenes de mantenimiento activas:
    - Si tiene al menos una OT en EN_EJECUCION -> cambia a EN_MANTENIMIENTO (bloquea producción).
    - Si no tiene OTs en EN_EJECUCION y estaba EN_MANTENIMIENTO -> retorna a OPERATIVA.
    - Nunca reactiva automáticamente una máquina en estado DADA_DE_BAJA o INACTIVA.
    """
    if maquina.estado_operativo == Maquina.EstadoOperativo.DADA_DE_BAJA:
        return maquina.estado_operativo

    tiene_en_ejecucion = OrdenMantenimiento.objects.filter(
        maquina=maquina, estado=OrdenMantenimiento.Estado.EN_EJECUCION
    ).exists()

    if tiene_en_ejecucion:
        if maquina.estado_operativo != Maquina.EstadoOperativo.EN_MANTENIMIENTO:
            maquina.estado_operativo = Maquina.EstadoOperativo.EN_MANTENIMIENTO
            maquina.save(update_fields=["estado_operativo", "actualizado_en"])
    elif maquina.estado_operativo == Maquina.EstadoOperativo.EN_MANTENIMIENTO:
        maquina.estado_operativo = Maquina.EstadoOperativo.OPERATIVA
        maquina.save(update_fields=["estado_operativo", "actualizado_en"])

    return maquina.estado_operativo


@transaction.atomic
def crear_orden_mantenimiento(
    *,
    codigo_ot: str,
    maquina: Maquina,
    tipo: str,
    fecha_programada,
    descripcion_trabajos: str,
    responsable_tecnico: str,
    registrado_por,
    fecha_ejecucion=None,
    repuestos_utilizados: str = "",
    costo_intervencion: Decimal = Decimal("0.00"),
    horas_parada: Decimal = Decimal("0.00"),
    estado: str = OrdenMantenimiento.Estado.PROGRAMADO,
) -> OrdenMantenimiento:
    if maquina.estado_operativo == Maquina.EstadoOperativo.DADA_DE_BAJA:
        raise ValidationError(
            f"La máquina {maquina.codigo_maquina} está DADA_DE_BAJA y no admite nuevas órdenes de mantenimiento."
        )

    cod_clean = (codigo_ot or "").strip().upper()
    if not cod_clean:
        raise ValidationError("El código de la orden de mantenimiento (OT) es obligatorio.")

    if estado == OrdenMantenimiento.Estado.COMPLETADO and not fecha_ejecucion:
        fecha_ejecucion = timezone.localdate()

    ot = OrdenMantenimiento(
        codigo_ot=cod_clean,
        maquina=maquina,
        tipo=tipo,
        fecha_programada=fecha_programada,
        fecha_ejecucion=fecha_ejecucion,
        descripcion_trabajos=descripcion_trabajos.strip(),
        repuestos_utilizados=(repuestos_utilizados or "").strip(),
        costo_intervencion=costo_intervencion if costo_intervencion is not None else Decimal("0.00"),
        responsable_tecnico=responsable_tecnico.strip(),
        horas_parada=horas_parada if horas_parada is not None else Decimal("0.00"),
        estado=estado,
        registrado_por=registrado_por,
    )
    ot.full_clean()
    ot.save()

    nuevo_estado_maq = sincronizar_estado_maquina_por_mantenimiento(maquina)

    registrar_auditoria(
        usuario=registrado_por,
        modulo="MANTENIMIENTO",
        accion="CREAR_OT_MANTENIMIENTO",
        entidad="OrdenMantenimiento",
        objeto_id=ot.pk,
        detalle={
            "codigo_ot": ot.codigo_ot,
            "maquina": maquina.codigo_maquina,
            "tipo": ot.tipo,
            "estado_ot": ot.estado,
            "estado_maquina": nuevo_estado_maq,
            "costo": str(ot.costo_intervencion),
        },
    )
    return ot


@transaction.atomic
def actualizar_orden_mantenimiento(
    *,
    ot: OrdenMantenimiento,
    usuario,
    estado: str | None = None,
    fecha_ejecucion=None,
    costo_intervencion: Decimal | None = None,
    horas_parada: Decimal | None = None,
    repuestos_utilizados: str | None = None,
    descripcion_trabajos: str | None = None,
    responsable_tecnico: str | None = None,
) -> OrdenMantenimiento:
    if estado is not None:
        if estado not in dict(OrdenMantenimiento.Estado.choices):
            raise ValidationError("Estado de mantenimiento inválido.")
        ot.estado = estado
    if fecha_ejecucion is not None:
        ot.fecha_ejecucion = fecha_ejecucion
    elif ot.estado == OrdenMantenimiento.Estado.COMPLETADO and not ot.fecha_ejecucion:
        ot.fecha_ejecucion = timezone.localdate()
    if costo_intervencion is not None:
        ot.costo_intervencion = costo_intervencion
    if horas_parada is not None:
        ot.horas_parada = horas_parada
    if repuestos_utilizados is not None:
        ot.repuestos_utilizados = repuestos_utilizados.strip()
    if descripcion_trabajos is not None:
        ot.descripcion_trabajos = descripcion_trabajos.strip()
    if responsable_tecnico is not None:
        ot.responsable_tecnico = responsable_tecnico.strip()

    ot.full_clean()
    ot.save()

    nuevo_estado_maq = sincronizar_estado_maquina_por_mantenimiento(ot.maquina)

    registrar_auditoria(
        usuario=usuario,
        modulo="MANTENIMIENTO",
        accion="ACTUALIZAR_OT_MANTENIMIENTO",
        entidad="OrdenMantenimiento",
        objeto_id=ot.pk,
        detalle={
            "codigo_ot": ot.codigo_ot,
            "maquina": ot.maquina.codigo_maquina,
            "estado_ot": ot.estado,
            "estado_maquina": nuevo_estado_maq,
            "costo": str(ot.costo_intervencion),
            "horas_parada": str(ot.horas_parada),
        },
    )
    return ot


def obtener_alertas_mantenimiento(dias_anticipacion: int = 7) -> dict:
    """Clasifica órdenes abiertas en vencidas, próximas (<= dias_anticipacion) y en ejecución."""
    hoy = timezone.localdate()
    limite = hoy + timedelta(days=dias_anticipacion)
    base_qs = OrdenMantenimiento.objects.select_related("maquina")

    en_ejecucion = list(
        base_qs.filter(estado=OrdenMantenimiento.Estado.EN_EJECUCION).order_by("fecha_programada")
    )
    vencidas = list(
        base_qs.filter(
            estado=OrdenMantenimiento.Estado.PROGRAMADO,
            fecha_programada__lt=hoy,
        ).order_by("fecha_programada")
    )
    proximas = list(
        base_qs.filter(
            estado=OrdenMantenimiento.Estado.PROGRAMADO,
            fecha_programada__gte=hoy,
            fecha_programada__lte=limite,
        ).order_by("fecha_programada")
    )
    return {
        "hoy": hoy,
        "en_ejecucion": en_ejecucion,
        "vencidas": vencidas,
        "proximas": proximas,
    }


def obtener_resumen_hoja_vida_parque() -> list[dict]:
    """Consolida la hoja de vida agregada de todas las máquinas del taller."""
    hoy = timezone.localdate()
    filtro_valido = ~Q(ordenes_mantenimiento__estado=OrdenMantenimiento.Estado.CANCELADO)

    maquinas = (
        Maquina.objects.all()
        .annotate(
            total_intervenciones=Count("ordenes_mantenimiento", filter=filtro_valido),
            total_preventivos=Count(
                "ordenes_mantenimiento",
                filter=filtro_valido & Q(ordenes_mantenimiento__tipo=OrdenMantenimiento.Tipo.PREVENTIVO),
            ),
            total_correctivos=Count(
                "ordenes_mantenimiento",
                filter=filtro_valido & Q(ordenes_mantenimiento__tipo=OrdenMantenimiento.Tipo.CORRECTIVO),
            ),
            ots_abiertas=Count(
                "ordenes_mantenimiento",
                filter=Q(
                    ordenes_mantenimiento__estado__in=[
                        OrdenMantenimiento.Estado.PROGRAMADO,
                        OrdenMantenimiento.Estado.EN_EJECUCION,
                    ]
                ),
            ),
            ots_vencidas=Count(
                "ordenes_mantenimiento",
                filter=Q(
                    ordenes_mantenimiento__estado=OrdenMantenimiento.Estado.PROGRAMADO,
                    ordenes_mantenimiento__fecha_programada__lt=hoy,
                ),
            ),
            costo_acumulado=Sum("ordenes_mantenimiento__costo_intervencion", filter=filtro_valido),
            horas_parada_acumuladas=Sum("ordenes_mantenimiento__horas_parada", filter=filtro_valido),
            proxima_programada=Min(
                "ordenes_mantenimiento__fecha_programada",
                filter=Q(ordenes_mantenimiento__estado=OrdenMantenimiento.Estado.PROGRAMADO),
            ),
        )
        .order_by("codigo_maquina")
    )

    filas = []
    for m in maquinas:
        filas.append(
            {
                "maquina": m,
                "total_intervenciones": m.total_intervenciones or 0,
                "total_preventivos": m.total_preventivos or 0,
                "total_correctivos": m.total_correctivos or 0,
                "ots_abiertas": m.ots_abiertas or 0,
                "ots_vencidas": m.ots_vencidas or 0,
                "costo_acumulado": (m.costo_acumulado or Decimal("0.00")).quantize(Decimal("0.01")),
                "horas_parada_acumuladas": (m.horas_parada_acumuladas or Decimal("0.00")).quantize(Decimal("0.01")),
                "proxima_programada": m.proxima_programada,
            }
        )
    return filas


def obtener_hoja_vida_maquina(maquina: Maquina) -> dict:
    """Retorna ficha consolidada, KPIs acumulados e historial completo de una máquina."""
    hoy = timezone.localdate()
    historial = list(
        OrdenMantenimiento.objects.filter(maquina=maquina)
        .select_related("registrado_por")
        .order_by("-fecha_programada", "-id")
    )
    validas = [ot for ot in historial if ot.estado != OrdenMantenimiento.Estado.CANCELADO]

    total_preventivos = sum(1 for ot in validas if ot.tipo == OrdenMantenimiento.Tipo.PREVENTIVO)
    total_correctivos = sum(1 for ot in validas if ot.tipo == OrdenMantenimiento.Tipo.CORRECTIVO)
    completadas = sum(1 for ot in validas if ot.estado == OrdenMantenimiento.Estado.COMPLETADO)
    abiertas = sum(
        1
        for ot in validas
        if ot.estado in (OrdenMantenimiento.Estado.PROGRAMADO, OrdenMantenimiento.Estado.EN_EJECUCION)
    )
    vencidas = sum(
        1
        for ot in validas
        if ot.estado == OrdenMantenimiento.Estado.PROGRAMADO and ot.fecha_programada < hoy
    )
    costo_acumulado = sum((ot.costo_intervencion for ot in validas), Decimal("0.00")).quantize(Decimal("0.01"))
    horas_parada = sum((ot.horas_parada for ot in validas), Decimal("0.00")).quantize(Decimal("0.01"))

    fechas_prog = [
        ot.fecha_programada for ot in validas if ot.estado == OrdenMantenimiento.Estado.PROGRAMADO
    ]
    proxima_programada = min(fechas_prog) if fechas_prog else None

    horas_produccion = (
        AsignacionPlanta.objects.filter(maquina=maquina).aggregate(s=Sum("horas_invertidas"))["s"]
        or Decimal("0.00")
    )
    ultimas_asignaciones = list(
        AsignacionPlanta.objects.filter(maquina=maquina)
        .select_related("orden", "operario")
        .order_by("-fecha_trabajo", "-id")[:10]
    )

    return {
        "maquina": maquina,
        "historial": historial,
        "total_intervenciones": len(validas),
        "total_preventivos": total_preventivos,
        "total_correctivos": total_correctivos,
        "completadas": completadas,
        "abiertas": abiertas,
        "vencidas": vencidas,
        "costo_acumulado": costo_acumulado,
        "horas_parada_acumuladas": horas_parada,
        "horas_produccion_acumuladas": horas_produccion.quantize(Decimal("0.01")),
        "proxima_programada": proxima_programada,
        "ultimas_asignaciones": ultimas_asignaciones,
    }
