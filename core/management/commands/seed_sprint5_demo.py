from datetime import date, timedelta
from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import Maquina, OrdenMantenimiento, Usuario
from core.services_mantenimiento import crear_orden_mantenimiento


class Command(BaseCommand):
    help = "Carga datos demo anonimizados del Sprint 5 (Mantenimiento preventivo/correctivo y Hoja de Vida)."

    @transaction.atomic
    def handle(self, *args, **options):
        sup = Usuario.objects.filter(rol=Usuario.Rol.SUPERVISOR_PRODUCCION).first() or Usuario.objects.first()
        maq1 = Maquina.objects.filter(codigo_maquina="MAQ-01").first()
        maq2 = Maquina.objects.filter(codigo_maquina="MAQ-02").first()
        maq3 = Maquina.objects.filter(codigo_maquina="MAQ-03").first()

        if not all([sup, maq1, maq2, maq3]):
            self.stderr.write("Ejecuta primero: setup_rbac --seed-users y seed_sprint4_demo.")
            return

        hoy = date.today()

        # Enriquecer ficha técnica de hoja de vida (sin sobreescribir si ya fue diligenciada)
        fichas = [
            (maq1, "Miller Millermatic 255", "SN-MIG-2023-001", date(2023, 3, 15)),
            (maq2, "Sierra Industrial Horizontal 350", "SN-SSF-2022-014", date(2022, 7, 10)),
            (maq3, "Torno Paralelo C400 Industrial", "SN-TOR-2021-009", date(2021, 11, 5)),
        ]
        for m, marca, serie, fec_adq in fichas:
            cambios = []
            if not m.marca_modelo:
                m.marca_modelo = marca
                cambios.append("marca_modelo")
            if not m.numero_serie:
                m.numero_serie = serie
                cambios.append("numero_serie")
            if not m.fecha_adquisicion:
                m.fecha_adquisicion = fec_adq
                cambios.append("fecha_adquisicion")
            if cambios:
                m.save(update_fields=cambios + ["actualizado_en"])

        ordenes_demo = [
            {
                "codigo_ot": "OT-MANT-2026-001",
                "maquina": maq1,
                "tipo": OrdenMantenimiento.Tipo.PREVENTIVO,
                "fecha_programada": hoy - timedelta(days=15),
                "fecha_ejecucion": hoy - timedelta(days=15),
                "descripcion_trabajos": "Limpieza de alimentador de alambre, calibración de regulador de gas y revisión de antorcha.",
                "repuestos_utilizados": "Boquilla MIG 0.9mm, difusor de gas, liner 3m",
                "costo_intervencion": Decimal("285000.00"),
                "responsable_tecnico": "Técnico Mantenimiento Interno 1",
                "horas_parada": Decimal("2.50"),
                "estado": OrdenMantenimiento.Estado.COMPLETADO,
            },
            {
                "codigo_ot": "OT-MANT-2026-002",
                "maquina": maq2,
                "tipo": OrdenMantenimiento.Tipo.CORRECTIVO,
                "fecha_programada": hoy,
                "fecha_ejecucion": None,
                "descripcion_trabajos": "Cambio de rodamientos de guía y ajuste de tensión hidráulica de cinta de corte.",
                "repuestos_utilizados": "Kit rodamientos 6204-2RS, cinta bimetálica M42",
                "costo_intervencion": Decimal("420000.00"),
                "responsable_tecnico": "Servicios Electromecánicos Demo S.A.S.",
                "horas_parada": Decimal("5.00"),
                "estado": OrdenMantenimiento.Estado.EN_EJECUCION,
            },
            {
                "codigo_ot": "OT-MANT-2026-003",
                "maquina": maq1,
                "tipo": OrdenMantenimiento.Tipo.PREVENTIVO,
                "fecha_programada": hoy + timedelta(days=3),
                "fecha_ejecucion": None,
                "descripcion_trabajos": "Inspección de tarjetas electrónicas, ventiladores de enfriamiento y verificación de puesta a tierra.",
                "repuestos_utilizados": "Limpiador electrónico dieléctrico",
                "costo_intervencion": Decimal("160000.00"),
                "responsable_tecnico": "Técnico Mantenimiento Interno 1",
                "horas_parada": Decimal("1.50"),
                "estado": OrdenMantenimiento.Estado.PROGRAMADO,
            },
            {
                "codigo_ot": "OT-MANT-2026-004",
                "maquina": maq3,
                "tipo": OrdenMantenimiento.Tipo.PREVENTIVO,
                "fecha_programada": hoy - timedelta(days=2),
                "fecha_ejecucion": None,
                "descripcion_trabajos": "Cambio de aceite caja de velocidades, lubricación de bancada y verificación de concentricidad.",
                "repuestos_utilizados": "Aceite hidráulico ISO VG 68 (2 gal)",
                "costo_intervencion": Decimal("310000.00"),
                "responsable_tecnico": "Servicios Electromecánicos Demo S.A.S.",
                "horas_parada": Decimal("3.00"),
                "estado": OrdenMantenimiento.Estado.PROGRAMADO,
            },
        ]

        for spec in ordenes_demo:
            if not OrdenMantenimiento.objects.filter(codigo_ot=spec["codigo_ot"]).exists():
                crear_orden_mantenimiento(registrado_por=sup, **spec)

        self.stdout.write(
            self.style.SUCCESS(
                "[OK] Datos demo anonimizados del Sprint 5 cargados (MAQ-02 sincronizada a EN_MANTENIMIENTO)."
            )
        )
