from datetime import date, timedelta
from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import (
    AsignacionPlanta,
    CatalogoMaterial,
    Contratista,
    CostoMontajeContratista,
    HerramientaCustodia,
    Maquina,
    MovimientoHerramientaCustodia,
    Operario,
    OrdenProduccion,
    ReclamoNoCalidad,
    RemisionHerramientaContratista,
    ServicioExternoOrden,
    Usuario,
)
from core.services_planta import (
    agregar_herramienta_remision_contratista,
    mover_herramienta_custodia,
    registrar_asignacion_planta,
    registrar_costo_montaje,
    registrar_reclamo_no_calidad,
    registrar_servicio_externo,
)


class Command(BaseCommand):
    help = "Carga datos demo anonimizados del Sprint 4 (Planta, Custodia, Contratistas y No Calidad)."

    @transaction.atomic
    def handle(self, *args, **options):
        sup = Usuario.objects.filter(rol=Usuario.Rol.SUPERVISOR_PRODUCCION).first() or Usuario.objects.first()
        op1 = OrdenProduccion.objects.filter(codigo_op="OP-2026-001").first()
        op2 = OrdenProduccion.objects.filter(codigo_op="OP-2026-002").first()
        pt1 = CatalogoMaterial.objects.filter(codigo_nuevo="PT-EST-001").first()

        if not all([sup, op1, op2, pt1]):
            self.stderr.write("Ejecuta primero: setup_rbac --seed-users, seed_sprint2_demo y seed_sprint3_demo.")
            return

        hoy = date.today()

        # 1. Operarios y Máquinas genéricos
        oper_1, _ = Operario.objects.get_or_create(
            codigo_operario="OPR-001",
            defaults={"nombre_completo": "Operario Soldador 1", "cargo": "Soldador MIG", "tarifa_hora_prestacional": Decimal("16500.00")},
        )
        oper_2, _ = Operario.objects.get_or_create(
            codigo_operario="OPR-002",
            defaults={"nombre_completo": "Operario Mecanizado 2", "cargo": "Tornero / Fresador", "tarifa_hora_prestacional": Decimal("18200.00")},
        )

        maq_1, _ = Maquina.objects.get_or_create(
            codigo_maquina="MAQ-01",
            defaults={"nombre": "Equipo de Soldadura MIG", "area_proceso": "SOLDADURA", "costo_hora_maquina": Decimal("11000.00")},
        )
        maq_2, _ = Maquina.objects.get_or_create(
            codigo_maquina="MAQ-02",
            defaults={"nombre": "Sierra Sin Fin Industrial", "area_proceso": "CORTE", "costo_hora_maquina": Decimal("8500.00")},
        )
        Maquina.objects.get_or_create(
            codigo_maquina="MAQ-03",
            defaults={"nombre": "Torno Paralelo C400", "area_proceso": "MECANIZADO", "costo_hora_maquina": Decimal("13000.00")},
        )

        # 2. Asignaciones en Planta (priorizadas por cronograma + complejidad)
        if not AsignacionPlanta.objects.filter(orden=op1, maquina=maq_1).exists():
            registrar_asignacion_planta(
                orden=op1, operario=oper_1, maquina=maq_1, fecha_trabajo=hoy,
                complejidad=AsignacionPlanta.Complejidad.ALTA,
                actividad="Soldadura estructural Torres Simples (Lote 1)",
                horas_invertidas=Decimal("6.00"), cantidad_producida=Decimal("10.00"),
                estado_tarea=AsignacionPlanta.EstadoTarea.EN_EJECUCION, usuario=sup,
            )
        if not AsignacionPlanta.objects.filter(orden=op2, maquina=maq_2).exists():
            registrar_asignacion_planta(
                orden=op2, operario=oper_2, maquina=maq_2, fecha_trabajo=hoy,
                complejidad=AsignacionPlanta.Complejidad.MEDIA,
                actividad="Corte tubería calibrada para Elementos Rígidos",
                horas_invertidas=Decimal("4.00"), cantidad_producida=Decimal("8.00"),
                estado_tarea=AsignacionPlanta.EstadoTarea.PROGRAMADA, usuario=sup,
            )

        # 3. Servicio Externo (Zincado)
        if not ServicioExternoOrden.objects.filter(numero_remision_tercero="TER-2026-001").exists():
            registrar_servicio_externo(
                orden=op1, numero_remision_tercero="TER-2026-001",
                proveedor_servicio="Tratamientos Superficiales Demo S.A.S.",
                tipo_proceso=ServicioExternoOrden.TipoProceso.ZINCADO,
                fecha_envio=hoy - timedelta(days=2), peso_total_kg=Decimal("85.00"),
                costo_total=Decimal("238000.00"), usuario=sup,
            )

        # 4. Contratista de Campo y Herramientas Retornables en Custodia
        contr, _ = Contratista.objects.get_or_create(
            codigo="CON-001",
            defaults={
                "nombre_razon_social": "Montajes Industriales Delta S.A.S.",
                "identificacion_fiscal": "900555666-7",
                "especialidad": "Instalación Estructural en Campo",
                "telefono": "300-000-0001",
            },
        )

        herrs = {}
        for cod_h, desc_h, val_r in [
            ("HER-CUST-001", "Pulidora Industrial 7 Pulgadas", Decimal("680000.00")),
            ("HER-CUST-002", "Taladro Percutor Inalámbrico 20V", Decimal("890000.00")),
            ("HER-CUST-003", "Calibrador Pie de Rey 6 Pulgadas", Decimal("240000.00")),
        ]:
            h, created_h = HerramientaCustodia.objects.get_or_create(
                codigo_activo=cod_h,
                defaults={"descripcion": desc_h, "valor_reposicion": val_r},
            )
            if created_h:
                MovimientoHerramientaCustodia.objects.create(
                    herramienta=h, tipo_evento="ALTA", registrado_por=sup, observacion="Alta demo Sprint 4"
                )
            herrs[cod_h] = h

        # Entregar HER-CUST-003 en planta a oper_2
        if herrs["HER-CUST-003"].estado == HerramientaCustodia.Estado.DISPONIBLE:
            mover_herramienta_custodia(
                herramienta=herrs["HER-CUST-003"], accion="ENTREGA_PLANTA",
                usuario=sup, operario=oper_2, observacion="Verificación dimensional en torno",
            )

        # Remisión temporal a contratista (HER-CUST-001 en EN_POSESION_CONTRATISTA ligada a OP-2026-001)
        rem_c, created_rc = RemisionHerramientaContratista.objects.get_or_create(
            numero_remision="REM-CON-2026-001",
            defaults={
                "contratista": contr,
                "orden": op1,
                "fecha_entrega": hoy,
                "fecha_limite_devolucion": hoy + timedelta(days=7),
                "autorizado_por": sup,
            },
        )
        if created_rc and herrs["HER-CUST-001"].estado == HerramientaCustodia.Estado.DISPONIBLE:
            agregar_herramienta_remision_contratista(
                remision=rem_c, herramienta=herrs["HER-CUST-001"],
                observacion="Entregada con guarda y disco de prueba", usuario=sup,
            )

        # 5. Costo de Montaje en Campo y Reclamo de No Calidad
        if not CostoMontajeContratista.objects.filter(orden=op1, documento_soporte="CC-DELTA-01").exists():
            registrar_costo_montaje(
                orden=op1, contratista=contr, fecha_actividad=hoy,
                concepto="Montaje de estructura y tensionado inicial en Sede Norte",
                costo_mano_obra=Decimal("950000.00"), documento_soporte="CC-DELTA-01",
                registrado_por=sup,
            )

        if not ReclamoNoCalidad.objects.filter(orden=op1, pieza=pt1).exists():
            registrar_reclamo_no_calidad(
                orden=op1, fecha_reclamo=hoy,
                descripcion_defecto="Perforación desplazada 4 mm en 2 bases de torre; requiere retrabajo y platina nueva.",
                costo_mano_obra_reproceso=Decimal("140000.00"),
                requiere_material_extra=False, usuario=sup,
                pieza=pt1, contratista_reporta=contr,
            )

        self.stdout.write(self.style.SUCCESS("[OK] Datos demo anonimizados del Sprint 4 cargados correctamente."))
