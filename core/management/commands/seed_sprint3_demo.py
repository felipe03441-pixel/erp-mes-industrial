from datetime import date
from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import (
    CatalogoMaterial,
    MovimientoInventario,
    NovedadDespacho,
    OrdenProduccion,
    RemisionDespacho,
    TrasladoOrden,
    Usuario,
    ViajeFlete,
)
from core.services import registrar_movimiento_kardex
from core.services_logistica import (
    agregar_linea_remision,
    firmar_salida_remision,
    guardar_viaje_con_prorrateo,
    registrar_novedad_despacho,
    registrar_traslado_entre_ordenes,
)


class Command(BaseCommand):
    help = "Carga escenario demo anonimizado del Sprint 3 (despacho parcial, traslado sin duplicar Kardex y flete compartido)."

    @transaction.atomic
    def handle(self, *args, **options):
        sup = Usuario.objects.filter(rol=Usuario.Rol.SUPERVISOR_PRODUCCION).first() or Usuario.objects.first()
        op1 = OrdenProduccion.objects.filter(codigo_op="OP-2026-001").first()
        op2 = OrdenProduccion.objects.filter(codigo_op="OP-2026-002").first()
        pt1 = CatalogoMaterial.objects.filter(codigo_nuevo="PT-EST-001").first()
        pt2 = CatalogoMaterial.objects.filter(codigo_nuevo="PT-EST-002").first()

        if not all([sup, op1, op2, pt1, pt2]):
            self.stderr.write("Ejecuta primero: python manage.py setup_rbac --seed-users && python manage.py seed_sprint2_demo")
            return

        hoy = date.today()

        # 1. Entradas de fabricación en Kardex para respaldar salidas físicas reales
        for doc, mat, qty in [
            ("FAB-2026-001", pt1, Decimal("40.0000")),
            ("FAB-2026-002", pt2, Decimal("18.0000")),
        ]:
            if not MovimientoInventario.objects.filter(
                numero_documento=doc,
                material=mat,
                tipo_movimiento=MovimientoInventario.TipoMovimiento.ENTRADA_FABRICACION,
            ).exists():
                registrar_movimiento_kardex(
                    numero_documento=doc,
                    fecha_movimiento=hoy,
                    material=mat,
                    tipo_movimiento=MovimientoInventario.TipoMovimiento.ENTRADA_FABRICACION,
                    cantidad=qty,
                    costo_unitario=mat.costo_referencia,
                    registrado_por=sup,
                    observaciones="Producción terminada para despacho Sprint 3",
                )

        # 2. Remisión RM-2026-001 (OP-2026-001) firmada y con traslado parcial hacia OP-2026-002
        rem1, created1 = RemisionDespacho.objects.get_or_create(
            numero_remision="RM-2026-001",
            defaults={
                "orden": op1,
                "destino": op1.destino,
                "fecha_despacho": hoy,
                "observaciones": "Despacho principal Sede Norte (incluye unidades luego trasladadas a Sede Sabana Oriente).",
            },
        )
        if created1:
            agregar_linea_remision(
                remision=rem1, material=pt1, cantidad_solicitada=Decimal("15.00"),
                cantidad_despachada=Decimal("15.00"), usuario=sup,
            )
            agregar_linea_remision(
                remision=rem1, material=pt2, cantidad_solicitada=Decimal("6.00"),
                cantidad_despachada=Decimal("6.00"), usuario=sup,
            )
            firmar_salida_remision(remision=rem1, supervisor=sup)

        if not TrasladoOrden.objects.filter(remision_origen=rem1, orden_destino=op2, material=pt1).exists():
            registrar_traslado_entre_ordenes(
                fecha_traslado=hoy,
                remision_origen=rem1,
                orden_destino=op2,
                tipo_costo=TrasladoOrden.TipoCosto.PIEZAS,
                descripcion="Traslado 5 Torres Estructurales simples para completar montaje",
                cantidad=Decimal("5.00"),
                costo_unitario=pt1.costo_referencia,
                registrado_por=sup,
                material=pt1,
                observaciones="Desvío en ruta sin duplicar salida física en Kardex.",
            )

        # 3. Remisión RM-2026-002 (OP-2026-002) en DESPACHO_PARCIAL con novedad abierta por falta de MP
        rem2, created2 = RemisionDespacho.objects.get_or_create(
            numero_remision="RM-2026-002",
            defaults={
                "orden": op2,
                "destino": op2.destino,
                "fecha_despacho": hoy,
                "observaciones": "Despacho parcial por faltante de materia prima en planta.",
            },
        )
        if created2:
            agregar_linea_remision(
                remision=rem2, material=pt1, cantidad_solicitada=Decimal("25.00"),
                cantidad_despachada=Decimal("20.00"),
                observacion_linea="Faltan 5 unidades pendientes de reposición",
                usuario=sup,
            )
            agregar_linea_remision(
                remision=rem2, material=pt2, cantidad_solicitada=Decimal("12.00"),
                cantidad_despachada=Decimal("9.00"),
                observacion_linea="Faltan 3 unidades por falta de eje calibrado",
                usuario=sup,
            )
            registrar_novedad_despacho(
                remision=rem2,
                material=pt2,
                tipo_novedad=NovedadDespacho.Tipo.FALTANTE_MP,
                cantidad_afectada=Decimal("3.00"),
                prioridad=NovedadDespacho.Prioridad.ALTA,
                area_responsable="PRODUCCION",
                descripcion="Faltan 3 Elementos Rígidos Simples por desabastecimiento temporal de materia prima.",
                reportado_por=sup,
            )
            firmar_salida_remision(remision=rem2, supervisor=sup)

        # 4. Viaje de flete compartido ($550.000 con ayudante) prorrateado 50/50 entre OP-2026-001 y OP-2026-002
        if not ViajeFlete.objects.filter(documento_soporte="FLETE-DEMO-001").exists():
            viaje = ViajeFlete(
                fecha_viaje=hoy,
                ruta_descripcion="Planta -> Sede Norte -> Sede Sabana Oriente",
                transportista_nombre="Transportes Industriales Demo",
                incluye_ayudante=True,
                valor_total_viaje=Decimal("550000.00"),
                tipo_prorrateo=ViajeFlete.TipoProrrateo.PORCENTAJE,
                es_urgencia_facturable_cliente=False,
                documento_soporte="FLETE-DEMO-001",
                registrado_por=sup,
            )
            guardar_viaje_con_prorrateo(
                viaje=viaje,
                filas_prorrateo=[
                    {"orden": op1, "destino": op1.destino, "porcentaje_asignado": Decimal("50.00"), "monto_asignado": Decimal("0.00")},
                    {"orden": op2, "destino": op2.destino, "porcentaje_asignado": Decimal("50.00"), "monto_asignado": Decimal("0.00")},
                ],
                usuario=sup,
            )

        self.stdout.write(self.style.SUCCESS("[OK] Escenario demo anonimizado del Sprint 3 cargado correctamente."))
