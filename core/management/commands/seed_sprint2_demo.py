from datetime import date, timedelta
from decimal import Decimal
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import (
    CatalogoMaterial,
    Cliente,
    CotizacionComercial,
    DespieceBOM,
    HomologacionCodigo,
    ItemOrdenProduccion,
    MovimientoInventario,
    OrdenProduccion,
    UbicacionDestino,
    Usuario,
)
from core.services import (
    normalizar_texto_canonico,
    obtener_costo_unitario_bom_producto,
    registrar_movimiento_kardex,
)


class Command(BaseCommand):
    help = "Carga datos de prueba 100 % anonimizados para validar Sprint 2 (Comercial + Inventario/Kardex)."

    @transaction.atomic
    def handle(self, *args, **options):
        admin_user = Usuario.objects.filter(rol=Usuario.Rol.ADMINISTRADOR).first() or Usuario.objects.first()
        if not admin_user:
            self.stderr.write("Ejecuta primero: python manage.py setup_rbac --seed-users")
            return

        # 1. Clientes y Destinos genéricos
        cli_a, _ = Cliente.objects.get_or_create(
            codigo="CLI-001",
            defaults={
                "razon_social": "Agrícola Alpha S.A.S.",
                "identificacion_fiscal": "900100200-1",
                "contacto_principal": "Coordinador Operaciones Alpha",
                "correo_contacto": "compras@cliente-alpha.example",
            },
        )
        cli_b, _ = Cliente.objects.get_or_create(
            codigo="CLI-002",
            defaults={
                "razon_social": "Agroindustrial Beta S.A.S.",
                "identificacion_fiscal": "900300400-2",
                "contacto_principal": "Jefe Mantenimiento Beta",
                "correo_contacto": "proyectos@cliente-beta.example",
            },
        )

        dest_norte, _ = UbicacionDestino.objects.get_or_create(
            codigo_ubicacion="DEST-001",
            defaults={
                "cliente": cli_a,
                "nombre_destino": "Sede Norte",
                "municipio": "Municipio Norte",
                "departamento": "Cundinamarca",
                "distancia_planta_km": Decimal("42.50"),
            },
        )
        dest_sur, _ = UbicacionDestino.objects.get_or_create(
            codigo_ubicacion="DEST-002",
            defaults={
                "cliente": cli_b,
                "nombre_destino": "Sede Sabana Oriente",
                "municipio": "Municipio Oriente",
                "departamento": "Cundinamarca",
                "distancia_planta_km": Decimal("68.00"),
            },
        )

        # 2. Catálogo de Materiales (PT, MP, Tornillería, Consumible)
        catalogo_spec = [
            ("PT-EST-001", "Torre Estructural Simple 6m", CatalogoMaterial.Categoria.PRODUCTO_TERMINADO, "UND", Decimal("28.500"), Decimal("105000.00"), Decimal("5.00")),
            ("PT-EST-002", "Elemento Rígido Simple L=6m", CatalogoMaterial.Categoria.PRODUCTO_TERMINADO, "UND", Decimal("19.200"), Decimal("145000.00"), Decimal("4.00")),
            ("MP-TUB-001", 'Tubo Redondo Galvanizado 1-1/4" Cal. 080 x 6m', CatalogoMaterial.Categoria.MATERIA_PRIMA, "BARRA", Decimal("11.300"), Decimal("58000.00"), Decimal("20.00")),
            ("MP-TUB-002", 'Tubo Redondo Agua Negra 1-1/4" Cal. 080 x 6m', CatalogoMaterial.Categoria.MATERIA_PRIMA, "BARRA", Decimal("11.200"), Decimal("45500.00"), Decimal("10.00")),
            ("MP-EJE-001", 'Eje Calibrado Redondo 1/2" SAE 1018 x 6m', CatalogoMaterial.Categoria.MATERIA_PRIMA, "BARRA", Decimal("5.970"), Decimal("32500.00"), Decimal("10.00")),
            ("TOR-HEX-001", 'Tornillo Hexagonal Zincado 5/8" x 2" + Tuerca', CatalogoMaterial.Categoria.TORNILLERIA, "UND", Decimal("0.120"), Decimal("1450.00"), Decimal("50.00")),
            ("CON-SOL-001", "Electrodo Soldadura 6011 1/8 (Kg)", CatalogoMaterial.Categoria.CONSUMIBLE, "KG", Decimal("1.000"), Decimal("18500.00"), Decimal("15.00")),
        ]
        mats = {}
        for cod, desc, cat, um, peso, costo, smin in catalogo_spec:
            obj, _ = CatalogoMaterial.objects.get_or_create(
                codigo_nuevo=cod,
                defaults={
                    "descripcion": desc,
                    "descripcion_canonica": normalizar_texto_canonico(desc),
                    "categoria": cat,
                    "unidad_medida": um,
                    "peso_unitario_kg": peso,
                    "costo_referencia": costo,
                    "stock_minimo": smin,
                },
            )
            mats[cod] = obj

        # 3. Homologación de códigos antiguos -> nuevos
        for cod_ant, cod_new in [
            ("ANT-2024-TG125", "MP-TUB-001"),
            ("ANT-2024-TAN125", "MP-TUB-002"),
            ("ANT-2024-EJE12", "MP-EJE-001"),
        ]:
            HomologacionCodigo.objects.get_or_create(
                codigo_antiguo=cod_ant,
                defaults={"material": mats[cod_new], "origen_documento": "Catálogo Histórico 2024"},
            )

        # 4. Reglas BOM
        bom_spec = [
            ("PT-EST-001", "MP-TUB-001", Decimal("1.0000"), Decimal("6000.00"), ""),
            ("PT-EST-001", "TOR-HEX-001", Decimal("4.0000"), Decimal("0.00"), "ZINCADO"),
            ("PT-EST-002", "MP-TUB-002", Decimal("1.0000"), Decimal("6000.00"), ""),
            ("PT-EST-002", "MP-EJE-001", Decimal("1.0000"), Decimal("6000.00"), ""),
            ("PT-EST-002", "CON-SOL-001", Decimal("0.2500"), Decimal("0.00"), ""),
        ]
        for pt_c, ins_c, cant, mm, proc in bom_spec:
            DespieceBOM.objects.get_or_create(
                producto_terminado=mats[pt_c],
                insumo=mats[ins_c],
                defaults={"cantidad_unitaria": cant, "medida_corte_mm": mm, "requiere_proceso_externo": proc},
            )

        # 5. Cotizaciones aprobadas y Órdenes de Producción
        hoy = date.today()
        cot_1, _ = CotizacionComercial.objects.get_or_create(
            codigo_cotizacion="COT-2026-001",
            version=1,
            defaults={
                "cliente": cli_a,
                "destino": dest_norte,
                "fecha_emision": hoy - timedelta(days=5),
                "numero_orden_servicio": "OS-ALPHA-101",
                "valor_venta_sin_iva": Decimal("8500000.00"),
                "tope_flete_ofertado": Decimal("300000.00"),
                "estado": CotizacionComercial.Estado.APROBADA,
                "creado_por": admin_user,
            },
        )
        cot_2, _ = CotizacionComercial.objects.get_or_create(
            codigo_cotizacion="COT-2026-002",
            version=1,
            defaults={
                "cliente": cli_b,
                "destino": dest_sur,
                "fecha_emision": hoy - timedelta(days=3),
                "numero_orden_servicio": "OS-BETA-204",
                "valor_venta_sin_iva": Decimal("14200000.00"),
                "tope_flete_ofertado": Decimal("450000.00"),
                "estado": CotizacionComercial.Estado.APROBADA,
                "creado_por": admin_user,
            },
        )

        op_1, _ = OrdenProduccion.objects.get_or_create(
            codigo_op="OP-2026-001",
            defaults={
                "cotizacion": cot_1,
                "cliente": cli_a,
                "destino": dest_norte,
                "fecha_inicio": hoy - timedelta(days=4),
                "fecha_compromiso_entrega": hoy + timedelta(days=10),
                "valor_venta_aprobado": cot_1.valor_venta_sin_iva,
                "meta_margen_pct": Decimal("60.00"),
                "estado": OrdenProduccion.Estado.EN_PROCESO,
            },
        )
        op_2, _ = OrdenProduccion.objects.get_or_create(
            codigo_op="OP-2026-002",
            defaults={
                "cotizacion": cot_2,
                "cliente": cli_b,
                "destino": dest_sur,
                "fecha_inicio": hoy - timedelta(days=2),
                "fecha_compromiso_entrega": hoy + timedelta(days=14),
                "valor_venta_aprobado": cot_2.valor_venta_sin_iva,
                "meta_margen_pct": Decimal("60.00"),
                "estado": OrdenProduccion.Estado.PROGRAMADA,
            },
        )

        for op_obj, pt_code, qty in [
            (op_1, "PT-EST-001", Decimal("15.00")),
            (op_1, "PT-EST-002", Decimal("6.00")),
            (op_2, "PT-EST-001", Decimal("25.00")),
            (op_2, "PT-EST-002", Decimal("12.00")),
        ]:
            ItemOrdenProduccion.objects.get_or_create(
                orden=op_obj,
                producto=mats[pt_code],
                defaults={
                    "cantidad_ofertada": qty,
                    "costo_unitario_bom": obtener_costo_unitario_bom_producto(mats[pt_code]),
                },
            )

        # 6. Movimientos iniciales de Kardex (idempotentes)
        iniciales = [
            ("INI-2026-001", "MP-TUB-001", Decimal("18.0000")),  # Bajo stock mínimo (20) para ver alerta
            ("INI-2026-002", "MP-TUB-002", Decimal("14.0000")),
            ("INI-2026-003", "MP-EJE-001", Decimal("12.0000")),
            ("INI-2026-004", "TOR-HEX-001", Decimal("120.0000")),
            ("INI-2026-005", "CON-SOL-001", Decimal("8.0000")),  # Bajo stock mínimo (15) para ver alerta
        ]
        for doc, cod_m, qty in iniciales:
            if not MovimientoInventario.objects.filter(
                numero_documento=doc,
                material=mats[cod_m],
                tipo_movimiento=MovimientoInventario.TipoMovimiento.INVENTARIO_INICIAL,
            ).exists():
                registrar_movimiento_kardex(
                    numero_documento=doc,
                    fecha_movimiento=hoy - timedelta(days=6),
                    material=mats[cod_m],
                    tipo_movimiento=MovimientoInventario.TipoMovimiento.INVENTARIO_INICIAL,
                    cantidad=qty,
                    costo_unitario=mats[cod_m].costo_referencia,
                    registrado_por=admin_user,
                    observaciones="Carga inicial demo anonimizada Sprint 2",
                )

        self.stdout.write(self.style.SUCCESS("[OK] Datos demo anonimizados del Sprint 2 cargados correctamente."))
