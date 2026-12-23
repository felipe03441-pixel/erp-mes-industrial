from datetime import date, timedelta
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from .models import (
    AjusteConteoFisico,
    AuditLog,
    CatalogoMaterial,
    Cliente,
    CotizacionComercial,
    DespieceBOM,
    ItemOrdenProduccion,
    MovimientoInventario,
    OrdenProduccion,
    UbicacionDestino,
    Usuario,
)
from .services import (
    aplicar_ajuste_conteo_fisico,
    calcular_explosion_bom_orden,
    obtener_saldo_material,
    registrar_movimiento_kardex,
)


class Sprint2ReglasYSeguridadTests(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user("t_admin", password="Password123!", rol=Usuario.Rol.ADMINISTRADOR)
        self.gerencia = Usuario.objects.create_user("t_ger", password="Password123!", rol=Usuario.Rol.GERENCIA_COMERCIAL)
        self.supervisor = Usuario.objects.create_user("t_sup", password="Password123!", rol=Usuario.Rol.SUPERVISOR_PRODUCCION)
        self.almacen = Usuario.objects.create_user("t_alm", password="Password123!", rol=Usuario.Rol.ALMACENISTA)

        self.cliente = Cliente.objects.create(
            codigo="CLI-T1",
            razon_social="Cliente Prueba S.A.S.",
            identificacion_fiscal="900000111-1",
        )
        self.destino = UbicacionDestino.objects.create(
            cliente=self.cliente,
            codigo_ubicacion="DEST-T1",
            nombre_destino="Predio Norte",
            municipio="Municipio A",
            departamento="Cundinamarca",
        )
        self.pt = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-001",
            descripcion="Estructura Base",
            descripcion_canonica="ESTRUCTURA BASE",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            costo_referencia=Decimal("100000.00"),
        )
        self.mp = CatalogoMaterial.objects.create(
            codigo_nuevo="MP-001",
            descripcion="Tubo Estructural",
            descripcion_canonica="TUBO ESTRUCTURAL",
            categoria=CatalogoMaterial.Categoria.MATERIA_PRIMA,
            costo_referencia=Decimal("50000.00"),
            stock_minimo=Decimal("10.00"),
        )
        DespieceBOM.objects.create(
            producto_terminado=self.pt,
            insumo=self.mp,
            cantidad_unitaria=Decimal("2.0000"),
        )

    def test_cotizacion_aprobada_exige_orden_servicio(self):
        cot = CotizacionComercial(
            codigo_cotizacion="COT-T1",
            version=1,
            cliente=self.cliente,
            destino=self.destino,
            fecha_emision=date.today(),
            numero_orden_servicio="",
            valor_venta_sin_iva=Decimal("1000000.00"),
            estado=CotizacionComercial.Estado.APROBADA,
            creado_por=self.gerencia,
        )
        with self.assertRaises(ValidationError):
            cot.full_clean()

    def test_kardex_idempotente_saldo_y_conteo_fisico(self):
        registrar_movimiento_kardex(
            numero_documento="DOC-001",
            fecha_movimiento=date.today(),
            material=self.mp,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.ENTRADA_COMPRA,
            cantidad=Decimal("10.0000"),
            costo_unitario=Decimal("50000.00"),
            registrado_por=self.almacen,
        )
        # Bloqueo de duplicado idempotente
        with self.assertRaises(ValidationError):
            registrar_movimiento_kardex(
                numero_documento="DOC-001",
                fecha_movimiento=date.today(),
                material=self.mp,
                tipo_movimiento=MovimientoInventario.TipoMovimiento.ENTRADA_COMPRA,
                cantidad=Decimal("10.0000"),
                costo_unitario=Decimal("50000.00"),
                registrado_por=self.almacen,
            )

        registrar_movimiento_kardex(
            numero_documento="SAL-001",
            fecha_movimiento=date.today(),
            material=self.mp,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.SALIDA_FABRICACION,
            cantidad=Decimal("3.0000"),
            costo_unitario=Decimal("50000.00"),
            registrado_por=self.almacen,
        )
        self.assertEqual(obtener_saldo_material(self.mp), Decimal("7.0000"))

        # Ajuste por conteo físico sin borrar historial
        acta = aplicar_ajuste_conteo_fisico(
            codigo_acta="ACTA-001",
            fecha_conteo=date.today(),
            material=self.mp,
            cantidad_fisica_contada=Decimal("5.0000"),
            motivo="Merma verificada en inventario cíclico",
            registrado_por=self.almacen,
        )
        self.assertEqual(acta.diferencia_aplicada, Decimal("-2.0000"))
        self.assertEqual(obtener_saldo_material(self.mp), Decimal("5.0000"))
        self.assertEqual(MovimientoInventario.objects.filter(material=self.mp).count(), 3)
        self.assertEqual(AjusteConteoFisico.objects.count(), 1)

    def test_explosion_bom_calcula_faltante(self):
        cot = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-T2",
            version=1,
            cliente=self.cliente,
            destino=self.destino,
            fecha_emision=date.today(),
            numero_orden_servicio="OS-99",
            valor_venta_sin_iva=Decimal("3000000.00"),
            estado=CotizacionComercial.Estado.APROBADA,
            creado_por=self.gerencia,
        )
        op = OrdenProduccion.objects.create(
            codigo_op="OP-T1",
            cotizacion=cot,
            cliente=self.cliente,
            destino=self.destino,
            fecha_inicio=date.today(),
            fecha_compromiso_entrega=date.today() + timedelta(days=5),
            valor_venta_aprobado=Decimal("3000000.00"),
        )
        ItemOrdenProduccion.objects.create(
            orden=op, producto=self.pt, cantidad_ofertada=Decimal("4.00"), costo_unitario_bom=Decimal("100000.00")
        )
        registrar_movimiento_kardex(
            numero_documento="INI-T1",
            fecha_movimiento=date.today(),
            material=self.mp,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.INVENTARIO_INICIAL,
            cantidad=Decimal("3.0000"),
            costo_unitario=Decimal("50000.00"),
            registrado_por=self.almacen,
        )
        exp = calcular_explosion_bom_orden(op)
        self.assertEqual(len(exp), 1)
        self.assertEqual(exp[0]["requerido"], Decimal("8.00"))
        self.assertEqual(exp[0]["saldo_actual"], Decimal("3.00"))
        self.assertEqual(exp[0]["faltante"], Decimal("5.00"))

    def test_rbac_bloquea_rutas_no_autorizadas(self):
        # Almacenista NO puede acceder a cotizaciones ni crear clientes (HTTP 403)
        self.client.force_login(self.almacen)
        self.assertEqual(self.client.get(reverse("core:cotizacion_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:cliente_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:kardex_list")).status_code, 200)

        # Gerencia NO puede registrar movimientos de Kardex vía POST (HTTP 403)
        self.client.force_login(self.gerencia)
        self.assertEqual(self.client.get(reverse("core:cotizacion_list")).status_code, 200)
        self.assertEqual(self.client.post(reverse("core:kardex_list"), {}).status_code, 403)

        # Supervisor NO puede crear cotizaciones comerciales (HTTP 403) pero sí ver BOM
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(reverse("core:cotizacion_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:bom_list")).status_code, 200)


class Sprint3LogisticaYCostosTests(TestCase):
    def setUp(self):
        from .models import RemisionDespacho
        from .services_logistica import agregar_linea_remision, firmar_salida_remision

        self.gerencia = Usuario.objects.create_user("s3_ger", password="Password123!", rol=Usuario.Rol.GERENCIA_COMERCIAL)
        self.supervisor = Usuario.objects.create_user("s3_sup", password="Password123!", rol=Usuario.Rol.SUPERVISOR_PRODUCCION)
        self.almacen = Usuario.objects.create_user("s3_alm", password="Password123!", rol=Usuario.Rol.ALMACENISTA)

        self.cli = Cliente.objects.create(codigo="CLI-S3", razon_social="Cliente Logística S.A.S.", identificacion_fiscal="901111222-3")
        self.dest1 = UbicacionDestino.objects.create(cliente=self.cli, codigo_ubicacion="D-S3-1", nombre_destino="Finca A", municipio="Norte", departamento="Cundinamarca")
        self.dest2 = UbicacionDestino.objects.create(cliente=self.cli, codigo_ubicacion="D-S3-2", nombre_destino="Finca B", municipio="Sur", departamento="Cundinamarca")

        self.pt = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-S3-01",
            descripcion="Torre S3",
            descripcion_canonica="TORRE S3",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            costo_referencia=Decimal("100000.00"),
        )
        registrar_movimiento_kardex(
            numero_documento="FAB-S3-01",
            fecha_movimiento=date.today(),
            material=self.pt,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.ENTRADA_FABRICACION,
            cantidad=Decimal("50.0000"),
            costo_unitario=Decimal("100000.00"),
            registrado_por=self.almacen,
        )

        cot1 = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-S3-1", version=1, cliente=self.cli, destino=self.dest1,
            fecha_emision=date.today(), numero_orden_servicio="OS-S3-1",
            valor_venta_sin_iva=Decimal("5000000.00"), tope_flete_ofertado=Decimal("300000.00"),
            estado=CotizacionComercial.Estado.APROBADA, creado_por=self.gerencia,
        )
        cot2 = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-S3-2", version=1, cliente=self.cli, destino=self.dest2,
            fecha_emision=date.today(), numero_orden_servicio="OS-S3-2",
            valor_venta_sin_iva=Decimal("10000000.00"), tope_flete_ofertado=Decimal("300000.00"),
            estado=CotizacionComercial.Estado.APROBADA, creado_por=self.gerencia,
        )
        self.op1 = OrdenProduccion.objects.create(
            codigo_op="OP-S3-1", cotizacion=cot1, cliente=self.cli, destino=self.dest1,
            fecha_inicio=date.today(), fecha_compromiso_entrega=date.today() + timedelta(days=5),
            valor_venta_aprobado=Decimal("5000000.00"),
        )
        self.op2 = OrdenProduccion.objects.create(
            codigo_op="OP-S3-2", cotizacion=cot2, cliente=self.cli, destino=self.dest2,
            fecha_inicio=date.today(), fecha_compromiso_entrega=date.today() + timedelta(days=5),
            valor_venta_aprobado=Decimal("10000000.00"),
        )
        ItemOrdenProduccion.objects.create(orden=self.op1, producto=self.pt, cantidad_ofertada=Decimal("15.00"), costo_unitario_bom=Decimal("100000.00"))
        ItemOrdenProduccion.objects.create(orden=self.op2, producto=self.pt, cantidad_ofertada=Decimal("20.00"), costo_unitario_bom=Decimal("100000.00"))

        self.rem1 = RemisionDespacho.objects.create(
            numero_remision="RM-S3-01", orden=self.op1, destino=self.dest1, fecha_despacho=date.today()
        )
        agregar_linea_remision(remision=self.rem1, material=self.pt, cantidad_solicitada=Decimal("15.00"), cantidad_despachada=Decimal("15.00"), usuario=self.supervisor)
        firmar_salida_remision(remision=self.rem1, supervisor=self.supervisor)

    def test_traslado_suma_cero_y_no_duplica_kardex(self):
        from .models import TrasladoOrden
        from .services_logistica import registrar_traslado_entre_ordenes

        movs_antes = MovimientoInventario.objects.count()
        saldo_antes = obtener_saldo_material(self.pt)

        registrar_traslado_entre_ordenes(
            fecha_traslado=date.today(),
            remision_origen=self.rem1,
            orden_destino=self.op2,
            tipo_costo=TrasladoOrden.TipoCosto.PIEZAS,
            descripcion="Traslado 5 torres",
            cantidad=Decimal("5.00"),
            costo_unitario=Decimal("100000.00"),
            registrado_por=self.supervisor,
            material=self.pt,
        )

        # Cero duplicación de inventario físico
        self.assertEqual(MovimientoInventario.objects.count(), movs_antes)
        self.assertEqual(obtener_saldo_material(self.pt), saldo_antes)

        # Resta $500.000 de OP-S3-1 y suma $500.000 a OP-S3-2
        r1 = self.op1.calcular_rentabilidad()
        r2 = self.op2.calcular_rentabilidad()
        self.assertEqual(r1["costo_piezas_neto"], Decimal("1000000.00"))
        self.assertEqual(r2["costo_piezas_neto"], Decimal("2500000.00"))

    def test_flete_compartido_prorrateo_exacto_y_rechazo_descuadre(self):
        from .models import ViajeFlete
        from .services_logistica import guardar_viaje_con_prorrateo

        viaje_mal = ViajeFlete(
            fecha_viaje=date.today(), ruta_descripcion="Ruta A-B", transportista_nombre="Transp 1",
            valor_total_viaje=Decimal("550000.00"), tipo_prorrateo=ViajeFlete.TipoProrrateo.MONTO_PESOS,
            registrado_por=self.supervisor,
        )
        with self.assertRaises(ValidationError):
            guardar_viaje_con_prorrateo(
                viaje=viaje_mal,
                filas_prorrateo=[
                    {"orden": self.op1, "monto_asignado": Decimal("300000.00")},
                    {"orden": self.op2, "monto_asignado": Decimal("300000.00")},
                ],
                usuario=self.supervisor,
            )

        viaje_ok = ViajeFlete(
            fecha_viaje=date.today(), ruta_descripcion="Ruta A-B", transportista_nombre="Transp 1",
            incluye_ayudante=True, valor_total_viaje=Decimal("550000.00"),
            tipo_prorrateo=ViajeFlete.TipoProrrateo.PORCENTAJE, registrado_por=self.supervisor,
        )
        viaje_ok, alertas = guardar_viaje_con_prorrateo(
            viaje=viaje_ok,
            filas_prorrateo=[
                {"orden": self.op1, "porcentaje_asignado": Decimal("60.00")},
                {"orden": self.op2, "porcentaje_asignado": Decimal("40.00")},
            ],
            usuario=self.supervisor,
        )
        self.assertEqual(self.op1.calcular_rentabilidad()["costo_fletes"], Decimal("330000.00"))
        self.assertEqual(self.op2.calcular_rentabilidad()["costo_fletes"], Decimal("220000.00"))
        # OP-S3-1 superó tope de $300.000 -> debe generar alerta presupuestal
        self.assertEqual(len(alertas), 1)

    def test_despacho_parcial_y_bloqueo_cierre_por_novedad(self):
        from .models import NovedadDespacho, RemisionDespacho
        from .services_logistica import agregar_linea_remision, confirmar_entrega_campo, firmar_salida_remision, registrar_novedad_despacho

        rem2 = RemisionDespacho.objects.create(
            numero_remision="RM-S3-02", orden=self.op2, destino=self.dest2, fecha_despacho=date.today()
        )
        agregar_linea_remision(remision=rem2, material=self.pt, cantidad_solicitada=Decimal("20.00"), cantidad_despachada=Decimal("15.00"), usuario=self.almacen)
        registrar_novedad_despacho(
            remision=rem2, material=self.pt, tipo_novedad=NovedadDespacho.Tipo.FALTANTE_MP,
            cantidad_afectada=Decimal("5.00"), prioridad=NovedadDespacho.Prioridad.ALTA,
            area_responsable="PRODUCCION", descripcion="Faltan 5 torres", reportado_por=self.almacen,
        )
        firmar_salida_remision(remision=rem2, supervisor=self.supervisor)
        rem2.refresh_from_db()
        self.op2.refresh_from_db()
        self.assertEqual(rem2.estado, RemisionDespacho.Estado.DESPACHO_PARCIAL)
        self.assertEqual(self.op2.estado, OrdenProduccion.Estado.DESPACHO_PARCIAL)

        # Aunque se registre quién recibió en campo, no puede cerrar como ENTREGADA_CONFORME
        confirmar_entrega_campo(
            remision=rem2, recibido_por_nombre="Encargado Finca B",
            recibido_por_identificacion="101010", usuario=self.supervisor, intentar_cierre_conforme=True,
        )
        rem2.refresh_from_db()
        self.assertEqual(rem2.estado, RemisionDespacho.Estado.DESPACHO_PARCIAL)

        # Intentar cerrar la OP directamente también debe ser rechazado por validación de modelo
        self.op2.estado = OrdenProduccion.Estado.ENTREGADA
        with self.assertRaises(ValidationError):
            self.op2.full_clean()

    def test_rbac_logistica_fletes_y_firma(self):
        # Almacenista NO puede acceder a fletes ni firmar salida de remisión
        self.client.force_login(self.almacen)
        self.assertEqual(self.client.get(reverse("core:flete_list")).status_code, 403)
        self.assertEqual(self.client.post(reverse("core:remision_firmar_salida", kwargs={"pk": self.rem1.pk})).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:remision_list")).status_code, 200)

        # Gerencia sí puede ver fletes, pero NO firmar salida ni crear novedades
        self.client.force_login(self.gerencia)
        self.assertEqual(self.client.get(reverse("core:flete_list")).status_code, 200)
        self.assertEqual(self.client.post(reverse("core:remision_firmar_salida", kwargs={"pk": self.rem1.pk})).status_code, 403)
        self.assertEqual(self.client.post(reverse("core:novedad_list"), {}).status_code, 403)


class Sprint4PlantaCustodiaYContratistasTests(TestCase):
    def setUp(self):
        from .models import Contratista, HerramientaCustodia, Maquina, Operario

        self.admin = Usuario.objects.create_user("s4_adm", password="Password123!", rol=Usuario.Rol.ADMINISTRADOR)
        self.gerencia = Usuario.objects.create_user("s4_ger", password="Password123!", rol=Usuario.Rol.GERENCIA_COMERCIAL)
        self.supervisor = Usuario.objects.create_user("s4_sup", password="Password123!", rol=Usuario.Rol.SUPERVISOR_PRODUCCION)
        self.almacen = Usuario.objects.create_user("s4_alm", password="Password123!", rol=Usuario.Rol.ALMACENISTA)

        self.cli = Cliente.objects.create(codigo="CLI-S4", razon_social="Cliente Planta S.A.S.", identificacion_fiscal="902222333-4")
        self.dest = UbicacionDestino.objects.create(cliente=self.cli, codigo_ubicacion="D-S4-1", nombre_destino="Predio S4", municipio="Centro", departamento="Cundinamarca")
        cot = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-S4-1", version=1, cliente=self.cli, destino=self.dest,
            fecha_emision=date.today(), numero_orden_servicio="OS-S4-1",
            valor_venta_sin_iva=Decimal("10000000.00"), estado=CotizacionComercial.Estado.APROBADA, creado_por=self.gerencia,
        )
        self.op = OrdenProduccion.objects.create(
            codigo_op="OP-S4-1", cotizacion=cot, cliente=self.cli, destino=self.dest,
            fecha_inicio=date.today(), fecha_compromiso_entrega=date.today() + timedelta(days=8),
            valor_venta_aprobado=Decimal("10000000.00"),
        )
        self.mp = CatalogoMaterial.objects.create(
            codigo_nuevo="MP-S4-01", descripcion="Platina Reproceso", descripcion_canonica="PLATINA REPROCESO",
            categoria=CatalogoMaterial.Categoria.MATERIA_PRIMA, costo_referencia=Decimal("80000.00"),
        )
        registrar_movimiento_kardex(
            numero_documento="INI-S4-01", fecha_movimiento=date.today(), material=self.mp,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.INVENTARIO_INICIAL,
            cantidad=Decimal("10.0000"), costo_unitario=Decimal("80000.00"), registrado_por=self.almacen,
        )
        self.operario = Operario.objects.create(
            codigo_operario="OPR-S4", nombre_completo="Operario Prueba S4", tarifa_hora_prestacional=Decimal("15000.00")
        )
        self.maquina_ok = Maquina.objects.create(
            codigo_maquina="MAQ-S4-1", nombre="Soldadora S4", area_proceso="SOLDADURA", costo_hora_maquina=Decimal("10000.00")
        )
        self.maquina_mant = Maquina.objects.create(
            codigo_maquina="MAQ-S4-2", nombre="Torno S4", area_proceso="MECANIZADO",
            costo_hora_maquina=Decimal("12000.00"), estado_operativo=Maquina.EstadoOperativo.EN_MANTENIMIENTO,
        )
        self.contratista = Contratista.objects.create(
            codigo="CON-S4", nombre_razon_social="Contratista Campo S4", identificacion_fiscal="909888777-1"
        )
        self.herr = HerramientaCustodia.objects.create(
            codigo_activo="HER-S4-01", descripcion="Pulidora S4", valor_reposicion=Decimal("500000.00")
        )

    def test_asignacion_bloquea_maquina_en_mantenimiento_y_calcula_mod(self):
        from .models import AsignacionPlanta
        from .services_planta import registrar_asignacion_planta

        with self.assertRaises(ValidationError):
            registrar_asignacion_planta(
                orden=self.op, operario=self.operario, maquina=self.maquina_mant,
                fecha_trabajo=date.today(), complejidad=AsignacionPlanta.Complejidad.ALTA,
                actividad="Torneado", horas_invertidas=Decimal("2.00"), usuario=self.supervisor,
            )

        asig = registrar_asignacion_planta(
            orden=self.op, operario=self.operario, maquina=self.maquina_ok,
            fecha_trabajo=date.today(), complejidad=AsignacionPlanta.Complejidad.ALTA,
            actividad="Soldadura base", horas_invertidas=Decimal("4.00"), usuario=self.supervisor,
        )
        # 4h * ($15.000 + $10.000) = $100.000
        self.assertEqual(asig.costo_total_asignacion, Decimal("100000.00"))
        self.assertEqual(self.op.calcular_rentabilidad()["costo_mod_taller"], Decimal("100000.00"))

    def test_custodia_separada_de_kardex_y_baja_solo_gerencia(self):
        from django.core.exceptions import PermissionDenied
        from .models import HerramientaCustodia
        from .services_planta import mover_herramienta_custodia

        movs_kardex_antes = MovimientoInventario.objects.count()
        mover_herramienta_custodia(herramienta=self.herr, accion="ENTREGA_PLANTA", usuario=self.almacen, operario=self.operario)
        self.herr.refresh_from_db()
        self.assertEqual(self.herr.estado, HerramientaCustodia.Estado.ASIGNADA_PLANTA)
        # Kardex de consumo NO cambia
        self.assertEqual(MovimientoInventario.objects.count(), movs_kardex_antes)

        # Almacenista NO puede dar de baja
        with self.assertRaises(PermissionDenied):
            mover_herramienta_custodia(herramienta=self.herr, accion="BAJA", usuario=self.almacen, observacion="Daño total")

        # Gerencia sí puede dar de baja con motivo obligatorio
        mover_herramienta_custodia(herramienta=self.herr, accion="BAJA", usuario=self.gerencia, observacion="Motor quemado irreparable")
        self.herr.refresh_from_db()
        self.assertEqual(self.herr.estado, HerramientaCustodia.Estado.DADA_DE_BAJA)

    def test_remision_contratista_bloquea_cierre_sin_acta_y_sin_devolucion(self):
        from .models import HerramientaCustodia, RemisionHerramientaContratista
        from .services_planta import (
            agregar_herramienta_remision_contratista,
            cerrar_remision_contratista,
            resolver_item_remision_contratista,
        )

        rem_c = RemisionHerramientaContratista.objects.create(
            numero_remision="RC-S4-01", contratista=self.contratista, orden=self.op,
            fecha_entrega=date.today(), fecha_limite_devolucion=date.today() + timedelta(days=5),
            autorizado_por=self.supervisor,
        )
        det = agregar_herramienta_remision_contratista(remision=rem_c, herramienta=self.herr, usuario=self.supervisor)
        self.herr.refresh_from_db()
        self.assertEqual(self.herr.estado, HerramientaCustodia.Estado.EN_POSESION_CONTRATISTA)

        # Bloqueo de cierre de remisión mientras herramienta siga en posesión
        with self.assertRaises(ValidationError):
            cerrar_remision_contratista(remision=rem_c, numero_acta_cierre="ACTA-RC-1", usuario=self.supervisor)

        # Bloqueo de cierre de la OP mientras remisión contratista esté abierta
        self.op.estado = OrdenProduccion.Estado.CERRADA
        with self.assertRaises(ValidationError):
            self.op.full_clean()

        # Resolver devolución y cerrar con acta
        resolver_item_remision_contratista(detalle=det, nuevo_estado_item="DEVUELTA_CONFORME", usuario=self.almacen)
        cerrar_remision_contratista(remision=rem_c, numero_acta_cierre="ACTA-RC-1", usuario=self.supervisor)
        rem_c.refresh_from_db()
        self.herr.refresh_from_db()
        self.assertEqual(rem_c.estado, RemisionHerramientaContratista.Estado.CERRADA_DEVUELTA)
        self.assertEqual(self.herr.estado, HerramientaCustodia.Estado.DISPONIBLE)

    def test_montaje_contratista_y_reclamo_no_calidad_suman_a_rentabilidad(self):
        from .services_planta import (
            autorizar_material_extra_reproceso,
            registrar_costo_montaje,
            registrar_reclamo_no_calidad,
        )

        registrar_costo_montaje(
            orden=self.op, contratista=self.contratista, fecha_actividad=date.today(),
            concepto="Montaje campo", costo_mano_obra=Decimal("600000.00"),
            documento_soporte="CC-01", registrado_por=self.supervisor,
        )
        rec = registrar_reclamo_no_calidad(
            orden=self.op, fecha_reclamo=date.today(), descripcion_defecto="Soldadura fisurada",
            costo_mano_obra_reproceso=Decimal("120000.00"), requiere_material_extra=False, usuario=self.supervisor,
        )
        # Gerencia autoriza 2 unidades de MP-S4-01 ($80.000 c/u = $160.000) -> descuenta Kardex
        autorizar_material_extra_reproceso(
            reclamo=rec, material_insumo=self.mp, cantidad=Decimal("2.0000"),
            numero_nota_descuento="ND-REPR-01", autorizado_por=self.gerencia,
        )
        self.assertEqual(obtener_saldo_material(self.mp), Decimal("8.0000"))

        rent = self.op.calcular_rentabilidad()
        self.assertEqual(rent["costo_contratistas_campo"], Decimal("600000.00"))
        self.assertEqual(rent["costo_no_calidad"], Decimal("280000.00"))  # 120k MO + 160k MP
        self.assertEqual(rent["costo_total_real"], Decimal("880000.00"))

    def test_rbac_planta_y_autorizaciones(self):
        # Almacenista NO puede ver costos de montaje ni programar planta (POST)
        self.client.force_login(self.almacen)
        self.assertEqual(self.client.get(reverse("core:costo_montaje_list")).status_code, 403)
        self.assertEqual(self.client.post(reverse("core:asignacion_list"), {}).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:custodia_list")).status_code, 200)

        # Supervisor NO puede autorizar material extra de reproceso (HTTP 403)
        from .services_planta import registrar_reclamo_no_calidad
        rec = registrar_reclamo_no_calidad(
            orden=self.op, fecha_reclamo=date.today(), descripcion_defecto="Corte corto",
            costo_mano_obra_reproceso=Decimal("50000.00"), requiere_material_extra=False, usuario=self.supervisor,
        )
        self.client.force_login(self.supervisor)
        self.assertEqual(
            self.client.post(reverse("core:reclamo_autorizar_material", kwargs={"pk": rec.pk}), {}).status_code,
            403,
        )


class Sprint5MantenimientoYHojaVidaTests(TestCase):
    def setUp(self):
        from .models import Maquina, Operario

        self.admin = Usuario.objects.create_user("s5_adm", password="Password123!", rol=Usuario.Rol.ADMINISTRADOR)
        self.gerencia = Usuario.objects.create_user("s5_ger", password="Password123!", rol=Usuario.Rol.GERENCIA_COMERCIAL)
        self.supervisor = Usuario.objects.create_user("s5_sup", password="Password123!", rol=Usuario.Rol.SUPERVISOR_PRODUCCION)
        self.almacen = Usuario.objects.create_user("s5_alm", password="Password123!", rol=Usuario.Rol.ALMACENISTA)

        self.cli = Cliente.objects.create(codigo="CLI-S5", razon_social="Cliente Mant S.A.S.", identificacion_fiscal="903333444-5")
        self.dest = UbicacionDestino.objects.create(cliente=self.cli, codigo_ubicacion="D-S5-1", nombre_destino="Predio S5", municipio="Norte", departamento="Cundinamarca")
        cot = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-S5-1", version=1, cliente=self.cli, destino=self.dest,
            fecha_emision=date.today(), numero_orden_servicio="OS-S5-1",
            valor_venta_sin_iva=Decimal("9000000.00"), estado=CotizacionComercial.Estado.APROBADA, creado_por=self.gerencia,
        )
        self.op = OrdenProduccion.objects.create(
            codigo_op="OP-S5-1", cotizacion=cot, cliente=self.cli, destino=self.dest,
            fecha_inicio=date.today(), fecha_compromiso_entrega=date.today() + timedelta(days=7),
            valor_venta_aprobado=Decimal("9000000.00"),
        )
        self.operario = Operario.objects.create(
            codigo_operario="OPR-S5", nombre_completo="Operario S5", tarifa_hora_prestacional=Decimal("16000.00")
        )
        self.maquina = Maquina.objects.create(
            codigo_maquina="MAQ-S5-1", nombre="Prensa Hidráulica S5", area_proceso="TROQUELADO",
            costo_hora_maquina=Decimal("9500.00"), estado_operativo=Maquina.EstadoOperativo.OPERATIVA,
        )

    def test_mantenimiento_en_ejecucion_bloquea_produccion_y_libera_al_completar(self):
        from .models import AsignacionPlanta, Maquina, OrdenMantenimiento
        from .services_mantenimiento import actualizar_orden_mantenimiento, crear_orden_mantenimiento
        from .services_planta import registrar_asignacion_planta

        ot = crear_orden_mantenimiento(
            codigo_ot="OT-S5-01", maquina=self.maquina, tipo=OrdenMantenimiento.Tipo.CORRECTIVO,
            fecha_programada=date.today(), descripcion_trabajos="Cambio de sellos hidráulicos",
            responsable_tecnico="Técnico Demo", costo_intervencion=Decimal("350000.00"),
            horas_parada=Decimal("4.00"), estado=OrdenMantenimiento.Estado.EN_EJECUCION,
            registrado_por=self.supervisor,
        )
        self.maquina.refresh_from_db()
        self.assertEqual(self.maquina.estado_operativo, Maquina.EstadoOperativo.EN_MANTENIMIENTO)

        # Producción debe bloquear cualquier asignación sobre esta máquina mientras esté EN_MANTENIMIENTO
        with self.assertRaises(ValidationError):
            registrar_asignacion_planta(
                orden=self.op, operario=self.operario, maquina=self.maquina,
                fecha_trabajo=date.today(), complejidad=AsignacionPlanta.Complejidad.ALTA,
                actividad="Troquelado", horas_invertidas=Decimal("2.00"), usuario=self.supervisor,
            )

        # Al completar la OT, la máquina regresa automáticamente a OPERATIVA y admite asignaciones
        actualizar_orden_mantenimiento(ot=ot, usuario=self.supervisor, estado=OrdenMantenimiento.Estado.COMPLETADO)
        self.maquina.refresh_from_db()
        self.assertEqual(self.maquina.estado_operativo, Maquina.EstadoOperativo.OPERATIVA)

        asig = registrar_asignacion_planta(
            orden=self.op, operario=self.operario, maquina=self.maquina,
            fecha_trabajo=date.today(), complejidad=AsignacionPlanta.Complejidad.ALTA,
            actividad="Troquelado liberado", horas_invertidas=Decimal("2.00"), usuario=self.supervisor,
        )
        self.assertIsNotNone(asig.pk)

    def test_hoja_vida_consolida_costos_paradas_y_excluye_canceladas(self):
        from .models import OrdenMantenimiento
        from .services_mantenimiento import crear_orden_mantenimiento, obtener_hoja_vida_maquina

        crear_orden_mantenimiento(
            codigo_ot="OT-HV-1", maquina=self.maquina, tipo=OrdenMantenimiento.Tipo.PREVENTIVO,
            fecha_programada=date.today() - timedelta(days=10), descripcion_trabajos="Lubricación",
            responsable_tecnico="Tec 1", costo_intervencion=Decimal("200000.00"),
            horas_parada=Decimal("2.00"), estado=OrdenMantenimiento.Estado.COMPLETADO,
            registrado_por=self.supervisor,
        )
        crear_orden_mantenimiento(
            codigo_ot="OT-HV-2", maquina=self.maquina, tipo=OrdenMantenimiento.Tipo.CORRECTIVO,
            fecha_programada=date.today() - timedelta(days=3), descripcion_trabajos="Cambio válvula",
            responsable_tecnico="Tec 2", costo_intervencion=Decimal("450000.00"),
            horas_parada=Decimal("5.50"), estado=OrdenMantenimiento.Estado.COMPLETADO,
            registrado_por=self.supervisor,
        )
        crear_orden_mantenimiento(
            codigo_ot="OT-HV-3", maquina=self.maquina, tipo=OrdenMantenimiento.Tipo.PREVENTIVO,
            fecha_programada=date.today() + timedelta(days=4), descripcion_trabajos="Cancelada",
            responsable_tecnico="Tec 1", costo_intervencion=Decimal("999999.00"),
            horas_parada=Decimal("10.00"), estado=OrdenMantenimiento.Estado.CANCELADO,
            registrado_por=self.supervisor,
        )

        hv = obtener_hoja_vida_maquina(self.maquina)
        self.assertEqual(hv["total_intervenciones"], 2)
        self.assertEqual(hv["total_preventivos"], 1)
        self.assertEqual(hv["total_correctivos"], 1)
        self.assertEqual(hv["costo_acumulado"], Decimal("650000.00"))
        self.assertEqual(hv["horas_parada_acumuladas"], Decimal("7.50"))

    def test_alertas_mantenimiento_vencidas_y_proximas(self):
        from .models import OrdenMantenimiento
        from .services_mantenimiento import crear_orden_mantenimiento, obtener_alertas_mantenimiento

        crear_orden_mantenimiento(
            codigo_ot="OT-AL-VENC", maquina=self.maquina, tipo=OrdenMantenimiento.Tipo.PREVENTIVO,
            fecha_programada=date.today() - timedelta(days=1), descripcion_trabajos="Vencido",
            responsable_tecnico="Tec 1", estado=OrdenMantenimiento.Estado.PROGRAMADO,
            registrado_por=self.supervisor,
        )
        crear_orden_mantenimiento(
            codigo_ot="OT-AL-PROX", maquina=self.maquina, tipo=OrdenMantenimiento.Tipo.PREVENTIVO,
            fecha_programada=date.today() + timedelta(days=5), descripcion_trabajos="Próximo",
            responsable_tecnico="Tec 1", estado=OrdenMantenimiento.Estado.PROGRAMADO,
            registrado_por=self.supervisor,
        )
        alertas = obtener_alertas_mantenimiento(dias_anticipacion=7)
        self.assertEqual(len(alertas["vencidas"]), 1)
        self.assertEqual(len(alertas["proximas"]), 1)

    def test_rbac_mantenimiento_y_hoja_vida(self):
        # Almacenista: DENEGADO en todo el módulo de mantenimiento (HTTP 403)
        self.client.force_login(self.almacen)
        self.assertEqual(self.client.get(reverse("core:mantenimiento_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:hoja_vida_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:hoja_vida_detail", kwargs={"pk": self.maquina.pk})).status_code, 403)

        # Gerencia: solo lectura (200 en listas/hoja de vida, 403 al crear)
        self.client.force_login(self.gerencia)
        self.assertEqual(self.client.get(reverse("core:mantenimiento_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("core:hoja_vida_detail", kwargs={"pk": self.maquina.pk})).status_code, 200)
        self.assertEqual(self.client.get(reverse("core:mantenimiento_create")).status_code, 403)

        # Supervisor: puede ver y acceder al formulario de creación (200)
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(reverse("core:mantenimiento_create")).status_code, 200)


class Sprint6ReportesExcelICSTests(TestCase):
    def setUp(self):
        from .models import Contratista, Maquina, Operario, OrdenMantenimiento, RemisionDespacho, TrasladoOrden, ViajeFlete
        from .services_logistica import agregar_linea_remision, firmar_salida_remision, guardar_viaje_con_prorrateo, registrar_traslado_entre_ordenes
        from .services_mantenimiento import crear_orden_mantenimiento
        from .services_planta import registrar_asignacion_planta, registrar_costo_montaje, registrar_reclamo_no_calidad

        self.admin = Usuario.objects.create_user("s6_adm", password="Password123!", rol=Usuario.Rol.ADMINISTRADOR)
        self.gerencia = Usuario.objects.create_user("s6_ger", password="Password123!", rol=Usuario.Rol.GERENCIA_COMERCIAL)
        self.supervisor = Usuario.objects.create_user("s6_sup", password="Password123!", rol=Usuario.Rol.SUPERVISOR_PRODUCCION)
        self.almacen = Usuario.objects.create_user("s6_alm", password="Password123!", rol=Usuario.Rol.ALMACENISTA)

        self.cli = Cliente.objects.create(codigo="CLI-S6", razon_social="Cliente Reportes S.A.S.", identificacion_fiscal="904444555-6")
        self.dest1 = UbicacionDestino.objects.create(cliente=self.cli, codigo_ubicacion="D-S6-1", nombre_destino="Sede Reporte 1", municipio="Norte", departamento="Cundinamarca")
        self.dest2 = UbicacionDestino.objects.create(cliente=self.cli, codigo_ubicacion="D-S6-2", nombre_destino="Sede Reporte 2", municipio="Sur", departamento="Cundinamarca")

        self.pt = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-S6-01", descripcion="Estructura Reporte", descripcion_canonica="ESTRUCTURA REPORTE",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO, costo_referencia=Decimal("200000.00"),
        )
        registrar_movimiento_kardex(
            numero_documento="FAB-S6-01", fecha_movimiento=date.today(), material=self.pt,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.ENTRADA_FABRICACION,
            cantidad=Decimal("20.0000"), costo_unitario=Decimal("200000.00"), registrado_por=self.almacen,
        )

        cot1 = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-S6-1", version=1, cliente=self.cli, destino=self.dest1,
            fecha_emision=date.today(), numero_orden_servicio="OS-S6-1",
            valor_venta_sin_iva=Decimal("3000000.00"), estado=CotizacionComercial.Estado.APROBADA, creado_por=self.gerencia,
        )
        cot2 = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-S6-2", version=1, cliente=self.cli, destino=self.dest2,
            fecha_emision=date.today(), numero_orden_servicio="OS-S6-2",
            valor_venta_sin_iva=Decimal("4000000.00"), estado=CotizacionComercial.Estado.APROBADA, creado_por=self.gerencia,
        )
        self.op1 = OrdenProduccion.objects.create(
            codigo_op="OP-S6-1", cotizacion=cot1, cliente=self.cli, destino=self.dest1,
            fecha_inicio=date.today(), fecha_compromiso_entrega=date.today() + timedelta(days=5),
            valor_venta_aprobado=Decimal("3000000.00"),
        )
        self.op2 = OrdenProduccion.objects.create(
            codigo_op="OP-S6-2", cotizacion=cot2, cliente=self.cli, destino=self.dest2,
            fecha_inicio=date.today(), fecha_compromiso_entrega=date.today() + timedelta(days=8),
            valor_venta_aprobado=Decimal("4000000.00"),
        )
        ItemOrdenProduccion.objects.create(orden=self.op1, producto=self.pt, cantidad_ofertada=Decimal("5.00"), costo_unitario_bom=Decimal("200000.00"))
        ItemOrdenProduccion.objects.create(orden=self.op2, producto=self.pt, cantidad_ofertada=Decimal("4.00"), costo_unitario_bom=Decimal("200000.00"))

        rem1 = RemisionDespacho.objects.create(numero_remision="RM-S6-1", orden=self.op1, destino=self.dest1, fecha_despacho=date.today())
        agregar_linea_remision(remision=rem1, material=self.pt, cantidad_solicitada=Decimal("5.00"), cantidad_despachada=Decimal("5.00"), usuario=self.supervisor)
        firmar_salida_remision(remision=rem1, supervisor=self.supervisor)
        registrar_traslado_entre_ordenes(
            fecha_traslado=date.today(), remision_origen=rem1, orden_destino=self.op2,
            tipo_costo=TrasladoOrden.TipoCosto.PIEZAS, descripcion="Traslado 1 unidad",
            cantidad=Decimal("1.00"), costo_unitario=Decimal("200000.00"), registrado_por=self.supervisor, material=self.pt,
        )

        viaje = ViajeFlete(
            fecha_viaje=date.today(), ruta_descripcion="Ruta S6", transportista_nombre="Transp S6",
            valor_total_viaje=Decimal("400000.00"), tipo_prorrateo=ViajeFlete.TipoProrrateo.MONTO_PESOS,
            registrado_por=self.supervisor,
        )
        guardar_viaje_con_prorrateo(
            viaje=viaje,
            filas_prorrateo=[
                {"orden": self.op1, "monto_asignado": Decimal("250000.00")},
                {"orden": self.op2, "monto_asignado": Decimal("150000.00")},
            ],
            usuario=self.supervisor,
        )

        oper = Operario.objects.create(codigo_operario="OPR-S6", nombre_completo="Operario S6", tarifa_hora_prestacional=Decimal("15000.00"))
        maq = Maquina.objects.create(codigo_maquina="MAQ-S6", nombre="Soldadora S6", area_proceso="SOLDADURA", costo_hora_maquina=Decimal("10000.00"))
        from .models import AsignacionPlanta
        registrar_asignacion_planta(
            orden=self.op1, operario=oper, maquina=maq, fecha_trabajo=date.today(),
            complejidad=AsignacionPlanta.Complejidad.ALTA, actividad="Armado",
            horas_invertidas=Decimal("4.00"), usuario=self.supervisor,
        )
        contr = Contratista.objects.create(codigo="CON-S6", nombre_razon_social="Contr S6", identificacion_fiscal="905555666-7")
        registrar_costo_montaje(
            orden=self.op1, contratista=contr, fecha_actividad=date.today(),
            concepto="Montaje S6", costo_mano_obra=Decimal("300000.00"),
            documento_soporte="CC-S6", registrado_por=self.supervisor,
        )
        registrar_reclamo_no_calidad(
            orden=self.op1, fecha_reclamo=date.today(), descripcion_defecto="Reproceso S6",
            costo_mano_obra_reproceso=Decimal("50000.00"), requiere_material_extra=False, usuario=self.supervisor,
        )
        crear_orden_mantenimiento(
            codigo_ot="OT-S6-1", maquina=maq, tipo=OrdenMantenimiento.Tipo.PREVENTIVO,
            fecha_programada=date.today(), descripcion_trabajos="Ajuste preventivo",
            responsable_tecnico="Tec S6", costo_intervencion=Decimal("120000.00"),
            horas_parada=Decimal("1.50"), estado=OrdenMantenimiento.Estado.COMPLETADO,
            registrado_por=self.supervisor,
        )

    def test_rentabilidad_consolidada_y_alerta_bajo_meta_60(self):
        # OP-S6-1: Piezas 1,000,000 - 200,000 = 800,000 | MOD 100,000 | Flete 250,000 | Campo 300,000 | NoCal 50,000 => Costo = 1,500,000
        # Venta = 3,000,000 => Utilidad = 1,500,000 => Margen = 50.00% (< 60% -> BAJO META)
        r1 = self.op1.calcular_rentabilidad()
        self.assertEqual(r1["costo_total_real"], Decimal("1500000.00"))
        self.assertEqual(r1["utilidad_real"], Decimal("1500000.00"))
        self.assertEqual(r1["margen_real_pct"], Decimal("50.00"))
        self.assertFalse(r1["cumple_meta"])

        # OP-S6-2: Piezas 800,000 + 200,000 = 1,000,000 | Flete 150,000 => Costo = 1,150,000 | Venta = 4,000,000 => Margen = 71.25% (>= 60%)
        r2 = self.op2.calcular_rentabilidad()
        self.assertEqual(r2["costo_total_real"], Decimal("1150000.00"))
        self.assertEqual(r2["margen_real_pct"], Decimal("71.25"))
        self.assertTrue(r2["cumple_meta"])

    def test_exportar_informe_semanal_excel_cuadre_y_hojas(self):
        import io
        import openpyxl

        self.client.force_login(self.gerencia)
        resp = self.client.get(reverse("core:informe_semanal_excel"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("spreadsheetml", resp["Content-Type"])

        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        self.assertEqual(
            wb.sheetnames,
            [
                "1_Rentabilidad_Ordenes",
                "2_Traslados_Ordenes",
                "3_Fletes_Compartidos",
                "4_Novedades_Despacho",
                "5_Inventario_Kardex",
                "6_Mantenimiento_Maquinas",
            ],
        )
        ws1 = wb["1_Rentabilidad_Ordenes"]
        tot_row = ws1.max_row
        self.assertEqual(ws1.cell(tot_row, 1).value, "TOTAL CONSOLIDADO")
        self.assertEqual(ws1.cell(tot_row, 7).value, 7000000.0)   # Venta consolidada
        self.assertEqual(ws1.cell(tot_row, 14).value, 2650000.0)  # Costo total consolidado
        self.assertEqual(ws1.cell(tot_row, 15).value, 4350000.0)  # Utilidad consolidada

        ws2 = wb["2_Traslados_Ordenes"]
        self.assertEqual(ws2.cell(ws2.max_row, 10).value, 0.0)    # Cuadre suma cero

        ws3 = wb["3_Fletes_Compartidos"]
        self.assertEqual(ws3.cell(ws3.max_row, 5).value, 400000.0)
        self.assertEqual(ws3.cell(ws3.max_row, 9).value, 400000.0)

    def test_supervisor_excel_oculta_venta_y_margen(self):
        import io
        import openpyxl

        self.client.force_login(self.supervisor)
        resp = self.client.get(reverse("core:informe_semanal_excel"))
        self.assertEqual(resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        self.assertEqual(wb.sheetnames[0], "1_Costos_Ordenes")
        headers = [c.value for c in wb["1_Costos_Ordenes"][1]]
        self.assertNotIn("Venta Aprobada", headers)
        self.assertNotIn("% Margen Real", headers)

    def test_exportar_ics_individual_y_consolidado_rfc5545(self):
        self.client.force_login(self.supervisor)
        resp = self.client.get(reverse("core:orden_ics", kwargs={"pk": self.op1.pk}))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/calendar", resp["Content-Type"])
        body = resp.content.decode("utf-8")
        self.assertIn("BEGIN:VCALENDAR\r\n", body)
        self.assertIn("VERSION:2.0\r\n", body)
        self.assertIn("OP-S6-1", body)
        self.assertIn("TRIGGER:-PT48H\r\n", body)
        self.assertIn("END:VCALENDAR\r\n", body)

        resp_all = self.client.get(reverse("core:calendario_entregas_ics"))
        self.assertEqual(resp_all.status_code, 200)
        body_all = resp_all.content.decode("utf-8")
        self.assertEqual(body_all.count("BEGIN:VEVENT"), 2)

    def test_rbac_reportes_y_auditoria(self):
        # Almacenista: DENEGADO en informe semanal, Excel, .ics y auditoría
        self.client.force_login(self.almacen)
        self.assertEqual(self.client.get(reverse("core:informe_semanal")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:informe_semanal_excel")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:orden_ics", kwargs={"pk": self.op1.pk})).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:auditoria_list")).status_code, 403)

        # Supervisor: acceso a informe semanal y .ics, pero DENEGADO en AuditLog
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(reverse("core:informe_semanal")).status_code, 200)
        self.assertEqual(self.client.get(reverse("core:auditoria_list")).status_code, 403)

        # Gerencia: acceso completo a informe semanal y AuditLog
        self.client.force_login(self.gerencia)
        self.assertEqual(self.client.get(reverse("core:informe_semanal")).status_code, 200)
        self.assertEqual(self.client.get(reverse("core:auditoria_list")).status_code, 200)


class Fase1DespiecesTrazabilidadYAvanceTests(TestCase):
    def setUp(self):
        from .models import ComponenteConjunto, Conjunto

        self.admin = Usuario.objects.create_user(
            username="admin_f1", password="Password123!", rol=Usuario.Rol.ADMINISTRADOR
        )
        self.supervisor = Usuario.objects.create_user(
            username="sup_f1", password="Password123!", rol=Usuario.Rol.SUPERVISOR_PRODUCCION
        )
        self.almacen = Usuario.objects.create_user(
            username="alm_f1", password="Password123!", rol=Usuario.Rol.ALMACENISTA
        )
        self.gerencia = Usuario.objects.create_user(
            username="ger_f1", password="Password123!", rol=Usuario.Rol.GERENCIA_COMERCIAL
        )

        self.cliente = Cliente.objects.create(
            codigo="CLI-F1", razon_social="Cliente Industrial Fase 1", identificacion_fiscal="900555111-1"
        )
        self.destino = UbicacionDestino.objects.create(
            cliente=self.cliente,
            codigo_ubicacion="DEST-F1",
            nombre_destino="Planta Genérica Norte",
            municipio="Municipio A",
            departamento="Departamento A",
        )
        self.cot = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-F1",
            version=1,
            cliente=self.cliente,
            destino=self.destino,
            fecha_emision=date(2026, 5, 1),
            numero_orden_servicio="OS-F1-01",
            valor_venta_sin_iva=Decimal("10000000.00"),
            estado=CotizacionComercial.Estado.APROBADA,
            creado_por=self.gerencia,
        )
        self.op = OrdenProduccion.objects.create(
            codigo_op="OP-F1-001",
            cotizacion=self.cot,
            cliente=self.cliente,
            destino=self.destino,
            fecha_inicio=date(2026, 5, 2),
            fecha_compromiso_entrega=date(2026, 5, 20),
            valor_venta_aprobado=Decimal("10000000.00"),
            estado=OrdenProduccion.Estado.PROGRAMADA,
        )

        self.pt_a = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-F1-A",
            descripcion="Pieza Estructural Tipo A",
            descripcion_canonica="PIEZA ESTRUCTURAL TIPO A",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            unidad_medida=CatalogoMaterial.UnidadMedida.UND,
            costo_referencia=Decimal("100000.00"),
        )
        self.pt_b = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-F1-B",
            descripcion="Soporte Metálico Tipo B",
            descripcion_canonica="SOPORTE METALICO TIPO B",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            unidad_medida=CatalogoMaterial.UnidadMedida.UND,
            costo_referencia=Decimal("50000.00"),
        )
        self.pt_c = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-F1-C",
            descripcion="Anclaje Adicional Tipo C",
            descripcion_canonica="ANCLAJE ADICIONAL TIPO C",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            unidad_medida=CatalogoMaterial.UnidadMedida.UND,
            costo_referencia=Decimal("25000.00"),
        )

        self.conjunto = Conjunto.objects.create(
            codigo="KIT-F1-01",
            nombre="Conjunto Modular Genérico",
            descripcion="Plantilla reutilizable de prueba",
            activo=True,
        )
        ComponenteConjunto.objects.create(
            conjunto=self.conjunto,
            material=self.pt_a,
            cantidad_base=Decimal("2.0000"),
            cantidad_fija=Decimal("1.0000"),
        )
        ComponenteConjunto.objects.create(
            conjunto=self.conjunto,
            material=self.pt_b,
            cantidad_base=Decimal("3.0000"),
            cantidad_fija=Decimal("0.0000"),
        )

    def test_explosion_conjunto_no_duplica_kardex_ni_costos_y_deja_trazabilidad(self):
        from .models import HistorialCambioItemOrden
        from .services_produccion import explotar_conjunto_en_orden

        res = explotar_conjunto_en_orden(
            orden=self.op,
            conjunto=self.conjunto,
            cantidad_kits=Decimal("2.00"),
            motivo="Carga inicial desde plantilla",
            usuario=self.admin,
        )
        self.assertEqual(res["creados"], 2)
        self.assertEqual(res["acumulados"], 0)
        # NO debe generar salidas en Kardex
        self.assertEqual(MovimientoInventario.objects.count(), 0)

        item_a = ItemOrdenProduccion.objects.get(orden=self.op, producto=self.pt_a)
        item_b = ItemOrdenProduccion.objects.get(orden=self.op, producto=self.pt_b)
        # (2 * 2) + 1 fijo = 5 ; (3 * 2) + 0 = 6
        self.assertEqual(item_a.cantidad_ofertada, Decimal("5.00"))
        self.assertEqual(item_b.cantidad_ofertada, Decimal("6.00"))
        self.assertEqual(item_a.cantidad_pendiente, Decimal("5.00"))
        # Costo exacto sin duplicaciones: (5 * 100.000) + (6 * 50.000) = 800.000
        self.assertEqual(self.op.calcular_rentabilidad()["costo_piezas_neto"], Decimal("800000.00"))

        # Trazabilidad en HistorialCambioItemOrden y AuditLog
        hist = HistorialCambioItemOrden.objects.filter(
            orden=self.op, tipo_cambio=HistorialCambioItemOrden.TipoCambio.EXPLOSION_CONJUNTO
        )
        self.assertEqual(hist.count(), 2)
        self.assertTrue(hist.filter(conjunto_origen=self.conjunto, producto=self.pt_a).exists())
        self.assertTrue(AuditLog.objects.filter(accion="EXPLOTAR_CONJUNTO_OP", objeto_id=str(self.op.pk)).exists())

    def test_modificacion_pedido_activo_trazabilidad_y_proteccion_fabricado(self):
        from .models import HistorialCambioItemOrden
        from .services_produccion import (
            agregar_item_orden,
            ajustar_cantidad_item_orden,
            eliminar_item_orden,
            registrar_produccion_item,
        )

        item_a = agregar_item_orden(
            orden=self.op,
            producto=self.pt_a,
            cantidad_ofertada=Decimal("10.00"),
            motivo="Ítem inicial",
            usuario=self.admin,
        )
        item_c = agregar_item_orden(
            orden=self.op,
            producto=self.pt_c,
            cantidad_ofertada=Decimal("4.00"),
            motivo="Ítem adicional",
            usuario=self.admin,
        )

        # Motivo obligatorio al ajustar
        with self.assertRaises(ValidationError):
            ajustar_cantidad_item_orden(
                item=item_a, nueva_cantidad=Decimal("12.00"), motivo="   ", usuario=self.admin
            )

        # Ajuste válido con trazabilidad
        item_a = ajustar_cantidad_item_orden(
            item=item_a, nueva_cantidad=Decimal("12.00"), motivo="Cambio de alcance cliente", usuario=self.admin
        )
        self.assertEqual(item_a.cantidad_ofertada, Decimal("12.00"))
        self.assertEqual(item_a.costo_total_linea, Decimal("1200000.00"))

        # Reportamos 5 unidades fabricadas
        registrar_produccion_item(item=item_a, cantidad_reportada=Decimal("5.00"), usuario=self.supervisor)
        item_a.refresh_from_db()
        self.assertEqual(item_a.cantidad_fabricada, Decimal("5.00"))
        self.assertEqual(item_a.cantidad_pendiente, Decimal("7.00"))

        # No permite bajar cantidad_ofertada por debajo de lo fabricado (5)
        with self.assertRaises(ValidationError):
            ajustar_cantidad_item_orden(
                item=item_a, nueva_cantidad=Decimal("4.00"), motivo="Reducción inválida", usuario=self.admin
            )

        # No permite eliminar ítem que ya tiene fabricación reportada
        with self.assertRaises(ValidationError):
            eliminar_item_orden(item=item_a, motivo="Intento borrado con avance", usuario=self.admin)

        # Sí permite eliminar ítem sin fabricación y conserva trazabilidad histórica
        eliminar_item_orden(item=item_c, motivo="Retirado de la oferta", usuario=self.admin)
        self.assertFalse(ItemOrdenProduccion.objects.filter(pk=item_c.pk).exists())
        self.assertTrue(
            HistorialCambioItemOrden.objects.filter(
                orden=self.op,
                producto=self.pt_c,
                tipo_cambio=HistorialCambioItemOrden.TipoCambio.ELIMINADO,
                cantidad_anterior=Decimal("4.00"),
                cantidad_nueva=Decimal("0.00"),
            ).exists()
        )

    def test_avance_fabricacion_descuenta_oferta_y_bloquea_sobreproduccion_sin_confirmacion(self):
        from .models import ReporteProduccionItem
        from .services_produccion import agregar_item_orden, registrar_produccion_item

        item = agregar_item_orden(
            orden=self.op,
            producto=self.pt_a,
            cantidad_ofertada=Decimal("10.00"),
            usuario=self.admin,
        )

        # Avance parcial: 6 fabricadas -> 4 pendientes, OP pasa a EN_PROCESO
        rep1, item = registrar_produccion_item(
            item=item,
            cantidad_reportada=Decimal("6.00"),
            fecha_reporte=date(2026, 5, 5),
            usuario=self.supervisor,
        )
        self.op.refresh_from_db()
        self.assertEqual(self.op.estado, OrdenProduccion.Estado.EN_PROCESO)
        self.assertFalse(rep1.es_sobreproduccion_confirmada)
        self.assertEqual(item.cantidad_fabricada, Decimal("6.00"))
        self.assertEqual(item.cantidad_pendiente, Decimal("4.00"))
        self.assertEqual(item.porcentaje_avance, Decimal("60.00"))

        # Bloqueo de sobreproducción accidental (6 + 5 = 11 > 10) sin confirmación
        with self.assertRaises(ValidationError):
            registrar_produccion_item(
                item=item,
                cantidad_reportada=Decimal("5.00"),
                confirmar_sobreproduccion=False,
                usuario=self.supervisor,
            )
        item.refresh_from_db()
        self.assertEqual(item.cantidad_fabricada, Decimal("6.00"))

        # Con confirmación pero sin justificación también bloquea
        with self.assertRaises(ValidationError):
            registrar_produccion_item(
                item=item,
                cantidad_reportada=Decimal("5.00"),
                confirmar_sobreproduccion=True,
                justificacion_sobreproduccion="",
                usuario=self.supervisor,
            )

        # Con confirmación explícita y justificación sí permite y deja evidencia
        rep2, item = registrar_produccion_item(
            item=item,
            cantidad_reportada=Decimal("5.00"),
            confirmar_sobreproduccion=True,
            justificacion_sobreproduccion="Stock de respaldo autorizado por ingeniería",
            usuario=self.supervisor,
        )
        self.assertTrue(rep2.es_sobreproduccion_confirmada)
        self.assertEqual(item.cantidad_fabricada, Decimal("11.00"))
        self.assertEqual(item.cantidad_pendiente, Decimal("0.00"))
        self.assertEqual(item.cantidad_excedente, Decimal("1.00"))
        self.assertEqual(ReporteProduccionItem.objects.filter(item_orden=item).count(), 2)
        # Cero movimientos duplicados en Kardex
        self.assertEqual(MovimientoInventario.objects.count(), 0)

    def test_rbac_fase1_solo_admin_modifica_op_y_supervisor_reporta_produccion(self):
        from .services_produccion import agregar_item_orden

        item = agregar_item_orden(
            orden=self.op,
            producto=self.pt_a,
            cantidad_ofertada=Decimal("10.00"),
            usuario=self.admin,
        )

        url_edit_op = reverse("core:orden_update", kwargs={"pk": self.op.pk})
        url_detail_op = reverse("core:orden_detail", kwargs={"pk": self.op.pk})
        url_explotar = reverse("core:orden_explotar_conjunto", kwargs={"pk": self.op.pk})
        url_ajustar = reverse("core:orden_item_ajustar", kwargs={"pk": self.op.pk, "item_pk": item.pk})
        url_eliminar = reverse("core:orden_item_eliminar", kwargs={"pk": self.op.pk, "item_pk": item.pk})
        url_reportar = reverse("core:orden_item_reportar_produccion", kwargs={"pk": self.op.pk, "item_pk": item.pk})

        # Supervisor, Gerencia y Almacenista reciben HTTP 403 al intentar modificar la OP
        for usr in (self.supervisor, self.gerencia, self.almacen):
            self.client.force_login(usr)
            self.assertEqual(self.client.get(url_edit_op).status_code, 403)
            self.assertEqual(self.client.post(url_detail_op, {}).status_code, 403)
            self.assertEqual(
                self.client.post(url_explotar, {"conjunto": self.conjunto.pk, "cantidad": "1"}).status_code, 403
            )
            self.assertEqual(
                self.client.post(url_ajustar, {"cantidad_ofertada": "12", "motivo": "Intento"}).status_code, 403
            )
            self.assertEqual(self.client.post(url_eliminar, {"motivo": "Intento"}).status_code, 403)

        # Reportar avance: Almacenista y Gerencia bloqueados (403); Supervisor sí autorizado (302)
        for usr in (self.almacen, self.gerencia):
            self.client.force_login(usr)
            self.assertEqual(self.client.post(url_reportar, {"cantidad_reportada": "2"}).status_code, 403)

        self.client.force_login(self.supervisor)
        resp_sup = self.client.post(url_reportar, {"cantidad_reportada": "3", "fecha_reporte": "2026-05-06"})
        self.assertEqual(resp_sup.status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.cantidad_fabricada, Decimal("3.00"))
        self.assertEqual(item.cantidad_pendiente, Decimal("7.00"))

        # Conjuntos maestros: Almacen y Gerencia no pueden crear (403); Supervisor sí (200)
        url_conj_new = reverse("core:conjunto_create")
        self.client.force_login(self.almacen)
        self.assertEqual(self.client.get(url_conj_new).status_code, 403)
        self.client.force_login(self.gerencia)
        self.assertEqual(self.client.get(url_conj_new).status_code, 403)
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(url_conj_new).status_code, 200)

        # Administrador SÍ puede editar OP, explotar conjunto y ajustar ítems
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url_edit_op).status_code, 200)
        resp_adj = self.client.post(
            url_ajustar, {"cantidad_ofertada": "15", "motivo": "Ampliación aprobada"}
        )
        self.assertEqual(resp_adj.status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.cantidad_ofertada, Decimal("15.00"))
        self.assertEqual(item.cantidad_pendiente, Decimal("12.00"))

    def test_orden_detail_renderiza_sin_errores_por_rol_rbac(self):
        from .services_produccion import agregar_item_orden

        agregar_item_orden(
            orden=self.op,
            producto=self.pt_a,
            cantidad_ofertada=Decimal("10.00"),
            usuario=self.admin,
        )
        url_op = reverse("core:orden_detail", kwargs={"pk": self.op.pk})
        url_conj = reverse("core:conjunto_detail", kwargs={"pk": self.conjunto.pk})

        # Admin ve panel de explosión, botón Editar OP y botón Reportar
        self.client.force_login(self.admin)
        r_admin = self.client.get(url_op)
        self.assertEqual(r_admin.status_code, 200)
        self.assertContains(r_admin, "Editar OP")
        self.assertContains(r_admin, "Solo Administrador")
        self.assertContains(r_admin, "Reportar")

        # Supervisor NO ve Editar OP ni panel de explosión, SÍ ve Reportar
        self.client.force_login(self.supervisor)
        r_sup = self.client.get(url_op)
        self.assertEqual(r_sup.status_code, 200)
        self.assertNotContains(r_sup, "Editar OP")
        self.assertNotContains(r_sup, "Solo Administrador")
        self.assertContains(r_sup, "Reportar")

        # Almacenista y Gerencia ven la OP (200) pero sin controles de modificación ni de reporte
        for usr in (self.almacen, self.gerencia):
            self.client.force_login(usr)
            r = self.client.get(url_op)
            self.assertEqual(r.status_code, 200)
            self.assertNotContains(r, "Editar OP")
            self.assertNotContains(r, "modalReportarProduccion")
            self.assertEqual(self.client.get(url_conj).status_code, 200)

class Fase2PlanosTecnicosTests(TestCase):
    def setUp(self):
        import tempfile

        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._override = self.settings(MEDIA_ROOT=self._tmp_media.name)
        self._override.enable()
        self.addCleanup(self._override.disable)

        self.admin = Usuario.objects.create_user("f2_admin", password="Password123!", rol=Usuario.Rol.ADMINISTRADOR)
        self.gerencia = Usuario.objects.create_user("f2_ger", password="Password123!", rol=Usuario.Rol.GERENCIA_COMERCIAL)
        self.supervisor = Usuario.objects.create_user("f2_sup", password="Password123!", rol=Usuario.Rol.SUPERVISOR_PRODUCCION)
        self.almacen = Usuario.objects.create_user("f2_alm", password="Password123!", rol=Usuario.Rol.ALMACENISTA)

        self.pt = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-F2-01",
            descripcion="Soporte Principal F2",
            descripcion_canonica="SOPORTE PRINCIPAL F2",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            costo_referencia=Decimal("120000.00"),
        )
        self.mp = CatalogoMaterial.objects.create(
            codigo_nuevo="MP-F2-01",
            descripcion="Lámina Acero F2",
            descripcion_canonica="LAMINA ACERO F2",
            categoria=CatalogoMaterial.Categoria.MATERIA_PRIMA,
            costo_referencia=Decimal("40000.00"),
        )
        DespieceBOM.objects.create(
            producto_terminado=self.pt,
            insumo=self.mp,
            cantidad_unitaria=Decimal("1.5000"),
        )

    def _pdf_file(self, name="plano.pdf"):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return SimpleUploadedFile(name, b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n", content_type="application/pdf")

    def _png_file(self, name="plano.png"):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return SimpleUploadedFile(name, b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", content_type="image/png")

    def _jpg_file(self, name="plano.jpg"):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return SimpleUploadedFile(name, b"\xff\xd8\xff\xe0\x00\x10JFIF", content_type="image/jpeg")

    def test_validacion_estricta_formatos_y_cabeceras_plano(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        # Formatos permitidos: .pdf, .png, .jpg
        for archivo in (self._pdf_file(), self._png_file(), self._jpg_file()):
            self.pt.plano_tecnico = archivo
            self.pt.version_plano = "Rev. 01"
            self.pt.full_clean()

        # Extensión prohibida (.txt, .svg, .jpeg)
        for bad_name, bad_bytes in (
            ("malicioso.exe", b"MZ\x90\x00"),
            ("vector.svg", b"<svg></svg>"),
            ("foto.jpeg", b"\xff\xd8\xff\xe0\x00\x10JFIF"),
            ("falso.pdf", b"esto no es un pdf real"),
        ):
            self.pt.plano_tecnico = SimpleUploadedFile(bad_name, bad_bytes)
            with self.assertRaises(ValidationError):
                self.pt.full_clean()

    def test_subida_visualizacion_protegida_rbac_y_botones_ui(self):
        cli = Cliente.objects.create(
            codigo="CLI-F2", razon_social="Cliente Plano S.A.S.", identificacion_fiscal="903333444-5"
        )
        dest = UbicacionDestino.objects.create(
            cliente=cli,
            codigo_ubicacion="DEST-F2",
            nombre_destino="Planta Este",
            municipio="Municipio C",
            departamento="Valle",
        )
        cot = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-F2",
            version=1,
            cliente=cli,
            destino=dest,
            fecha_emision=date.today(),
            numero_orden_servicio="OS-F2-01",
            valor_venta_sin_iva=Decimal("2000000.00"),
            estado=CotizacionComercial.Estado.APROBADA,
            creado_por=self.gerencia,
        )
        op = OrdenProduccion.objects.create(
            codigo_op="OP-F2-001",
            cotizacion=cot,
            cliente=cli,
            destino=dest,
            fecha_inicio=date.today(),
            fecha_compromiso_entrega=date.today() + timedelta(days=7),
            valor_venta_aprobado=Decimal("2000000.00"),
        )
        ItemOrdenProduccion.objects.create(
            orden=op, producto=self.pt, cantidad_ofertada=Decimal("5.00"), costo_unitario_bom=Decimal("120000.00")
        )

        url_edit = reverse("core:material_update", kwargs={"pk": self.pt.pk})
        url_ver = reverse("core:material_ver_plano", kwargs={"pk": self.pt.pk})

        # Sin plano todavía -> 404 para usuario autenticado
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(url_ver).status_code, 404)

        # GERENCIA no puede subir/editar planos en catálogo (HTTP 403)
        self.client.force_login(self.gerencia)
        self.assertEqual(self.client.get(url_edit).status_code, 403)

        # SUPERVISOR sube plano PDF + Rev. 01 mediante MaterialUpdateView
        self.client.force_login(self.supervisor)
        resp_up = self.client.post(
            url_edit,
            {
                "codigo_nuevo": self.pt.codigo_nuevo,
                "descripcion": self.pt.descripcion,
                "categoria": self.pt.categoria,
                "unidad_medida": self.pt.unidad_medida,
                "peso_unitario_kg": "12.500",
                "costo_referencia": "120000.00",
                "stock_minimo": "0.00",
                "version_plano": "Rev. 01",
                "activo": "on",
                "plano_tecnico": self._pdf_file("soporte_f2.pdf"),
            },
        )
        self.assertEqual(resp_up.status_code, 302)
        self.pt.refresh_from_db()
        self.assertTrue(self.pt.tiene_plano)
        self.assertEqual(self.pt.version_plano, "Rev. 01")
        self.assertEqual(self.pt.tipo_plano, "pdf")

        # Usuario anónimo bloqueado (redirige a login)
        self.client.logout()
        self.assertEqual(self.client.get(url_ver).status_code, 302)

        # Los 4 roles RBAC autenticados pueden visualizar el plano con headers seguros
        for usr in (self.admin, self.supervisor, self.almacen, self.gerencia):
            self.client.force_login(usr)
            resp_plano = self.client.get(url_ver)
            self.assertEqual(resp_plano.status_code, 200)
            self.assertEqual(resp_plano["Content-Type"], "application/pdf")
            self.assertEqual(resp_plano["X-Frame-Options"], "SAMEORIGIN")
            self.assertTrue(resp_plano["Content-Disposition"].startswith("inline;"))
            resp_plano.close()

        # Botón "Ver Plano" y "Rev. 01" visibles en Catálogo, BOM y Orden de Producción
        self.client.force_login(self.supervisor)
        for url in (
            reverse("core:material_list"),
            reverse("core:bom_list"),
            reverse("core:orden_detail", kwargs={"pk": op.pk}),
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "Ver Plano")
            self.assertContains(r, "Rev. 01")
            self.assertContains(r, url_ver)


class MejorasMetalMecanicasYDespiecePTTests(TestCase):
    def setUp(self):
        from .models import ComponenteConjunto, Conjunto

        self.admin = Usuario.objects.create_user("mm_admin", password="Password123!", rol=Usuario.Rol.ADMINISTRADOR)
        self.gerencia = Usuario.objects.create_user("mm_ger", password="Password123!", rol=Usuario.Rol.GERENCIA_COMERCIAL)
        self.supervisor = Usuario.objects.create_user("mm_sup", password="Password123!", rol=Usuario.Rol.SUPERVISOR_PRODUCCION)
        self.almacen = Usuario.objects.create_user("mm_alm", password="Password123!", rol=Usuario.Rol.ALMACENISTA)

        self.cli = Cliente.objects.create(
            codigo="CLI-MM", razon_social="Industria Genérica S.A.S.", identificacion_fiscal="904444555-6"
        )
        self.dest = UbicacionDestino.objects.create(
            cliente=self.cli,
            codigo_ubicacion="DEST-MM",
            nombre_destino="Zona Industrial Norte",
            municipio="Municipio D",
            departamento="Cundinamarca",
        )
        self.cot1 = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-MM-1",
            version=1,
            cliente=self.cli,
            destino=self.dest,
            fecha_emision=date.today(),
            numero_orden_servicio="OS-MM-01",
            valor_venta_sin_iva=Decimal("5000000.00"),
            estado=CotizacionComercial.Estado.APROBADA,
            creado_por=self.gerencia,
        )
        self.cot2 = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-MM-2",
            version=1,
            cliente=self.cli,
            destino=self.dest,
            fecha_emision=date.today(),
            numero_orden_servicio="OS-MM-02",
            valor_venta_sin_iva=Decimal("4000000.00"),
            estado=CotizacionComercial.Estado.APROBADA,
            creado_por=self.gerencia,
        )
        self.op1 = OrdenProduccion.objects.create(
            codigo_op="OP-MM-001",
            cotizacion=self.cot1,
            cliente=self.cli,
            destino=self.dest,
            fecha_inicio=date.today(),
            fecha_compromiso_entrega=date.today() + timedelta(days=10),
            valor_venta_aprobado=Decimal("5000000.00"),
        )
        self.op2 = OrdenProduccion.objects.create(
            codigo_op="OP-MM-002",
            cotizacion=self.cot2,
            cliente=self.cli,
            destino=self.dest,
            fecha_inicio=date.today(),
            fecha_compromiso_entrega=date.today() + timedelta(days=12),
            valor_venta_aprobado=Decimal("4000000.00"),
        )

        # Tubo comercial de 6.00 m a $60.000 -> costo proporcional $10.000/m
        self.tubo_6m = CatalogoMaterial.objects.create(
            codigo_nuevo="MP-TUBO-6M",
            descripcion="Tubo Estructural 2x2 x 6m",
            descripcion_canonica="TUBO ESTRUCTURAL 2X2 X 6M",
            categoria=CatalogoMaterial.Categoria.MATERIA_PRIMA,
            unidad_medida=CatalogoMaterial.UnidadMedida.MT,
            unidad_compra=CatalogoMaterial.UnidadCompra.TUBO,
            longitud_o_cantidad_comercial=Decimal("6.0000"),
            unidad_consumo=CatalogoMaterial.UnidadMedida.MT,
            merma_corte_kerf=Decimal("0.0000"),
            umbral_minimo_retal=Decimal("0.5000"),
            costo_referencia=Decimal("60000.00"),
        )
        self.tornillo = CatalogoMaterial.objects.create(
            codigo_nuevo="TOR-MM-01",
            descripcion="Tornillo Hexagonal M10",
            descripcion_canonica="TORNILLO HEXAGONAL M10",
            categoria=CatalogoMaterial.Categoria.TORNILLERIA,
            unidad_medida=CatalogoMaterial.UnidadMedida.UND,
            costo_referencia=Decimal("1500.00"),
        )
        self.pt1 = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-MM-01",
            descripcion="Bastidor Modular",
            descripcion_canonica="BASTIDOR MODULAR",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            unidad_medida=CatalogoMaterial.UnidadMedida.UND,
            costo_referencia=Decimal("100000.00"),
        )
        self.pt2 = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-MM-02",
            descripcion="Soporte Anclaje",
            descripcion_canonica="SOPORTE ANCLAJE",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            unidad_medida=CatalogoMaterial.UnidadMedida.UND,
            costo_referencia=Decimal("50000.00"),
        )
        self.conjunto = Conjunto.objects.create(
            codigo="KIT-MM",
            nombre="Kit Estructural Modular",
            activo=True,
        )
        ComponenteConjunto.objects.create(conjunto=self.conjunto, material=self.pt1, cantidad_base=Decimal("2.0000"))
        ComponenteConjunto.objects.create(conjunto=self.conjunto, material=self.pt2, cantidad_base=Decimal("1.0000"))

    def test_formato_moneda_colombiana_independiente_locale(self):
        from django.template import Context, Template
        from .templatetags.moneda import cop, cop_dec

        self.assertEqual(cop(6500), "$6.500")
        self.assertEqual(cop(Decimal("1175000.00")), "$1.175.000")
        self.assertEqual(cop(Decimal("-125000")), "-$125.000")
        self.assertEqual(cop(None), "$0")
        self.assertEqual(cop(Decimal("6500.50"), 2), "$6.500,50")
        self.assertEqual(cop_dec(Decimal("6500.5")), "$6.500,50")

        tpl = Template("{% load moneda %}{{ a|cop }} | {{ b|cop }} | {{ c|cop_dec }}")
        rendered = tpl.render(Context({"a": 6500, "b": Decimal("1175000"), "c": Decimal("6500.25")}))
        self.assertEqual(rendered, "$6.500 | $1.175.000 | $6.500,25")

        # Verificar que el catálogo renderiza con separador de miles
        self.client.force_login(self.supervisor)
        resp = self.client.get(reverse("core:material_list"))
        self.assertContains(resp, "$60.000")

    def test_rendimiento_unidad_comercial_y_kerf(self):
        from .services_retales import calcular_rendimiento_material

        self.assertEqual(self.tubo_6m.costo_unitario_consumo, Decimal("10000.00"))

        # Tubo de 6 m -> 2 piezas exactas de 3 m (sobrante = 0)
        r_exacto = calcular_rendimiento_material(
            material=self.tubo_6m, medida_pieza=Decimal("3.00"), cantidad_piezas=2
        )
        self.assertEqual(r_exacto["piezas_por_unidad"], 2)
        self.assertEqual(r_exacto["unidades_comerciales_requeridas"], 1)
        self.assertEqual(r_exacto["sobrante_ultima_unidad"], Decimal("0.0000"))
        self.assertEqual(r_exacto["costo_proporcional_por_pieza"], Decimal("30000.00"))
        self.assertFalse(r_exacto["es_retal_aprovechable"])

        # Corte con sobrante aprovechable: 1 pieza de 3.50 m -> sobrante 2.50 m >= 0.50 m
        r_retal = calcular_rendimiento_material(
            material=self.tubo_6m, medida_pieza=Decimal("3.50"), cantidad_piezas=1
        )
        self.assertEqual(r_retal["piezas_por_unidad"], 1)
        self.assertEqual(r_retal["sobrante_ultima_unidad"], Decimal("2.5000"))
        self.assertTrue(r_retal["es_retal_aprovechable"])
        self.assertEqual(r_retal["valor_retal_estimado"], Decimal("25000.00"))

        # Corte con kerf de 5 mm (0.005 m): en 6 m NO caben 3 piezas de 2 m (3*2 + 2*0.005 = 6.01 > 6)
        r_kerf = calcular_rendimiento_material(
            material=self.tubo_6m,
            medida_pieza=Decimal("2.00"),
            cantidad_piezas=3,
            kerf_override=Decimal("0.0050"),
        )
        self.assertEqual(r_kerf["piezas_por_unidad"], 2)
        self.assertEqual(r_kerf["unidades_comerciales_requeridas"], 2)
        self.assertEqual(r_kerf["sobrante_por_unidad_completa"], Decimal("1.9900"))

        # Medida superior a la longitud comercial -> error
        with self.assertRaises(ValidationError):
            calcular_rendimiento_material(material=self.tubo_6m, medida_pieza=Decimal("6.50"))

    def test_retales_credito_margen_sugerencia_y_reutilizacion_sin_duplicar_kardex(self):
        from .models import RetalMaterial
        from .services_retales import (
            asignar_retal_a_orden,
            buscar_retales_disponibles,
            marcar_retal_merma_chatarra,
            registrar_corte_y_retal,
        )

        ItemOrdenProduccion.objects.create(
            orden=self.op1, producto=self.pt1, cantidad_ofertada=Decimal("10.00"), costo_unitario_bom=Decimal("100000.00")
        )
        ItemOrdenProduccion.objects.create(
            orden=self.op2, producto=self.pt2, cantidad_ofertada=Decimal("5.00"), costo_unitario_bom=Decimal("50000.00")
        )
        kardex_antes = MovimientoInventario.objects.count()

        # Sobrante < umbral (0.30 m < 0.50 m) -> merma cargada a OP1 (sin crédito)
        res_merma = registrar_corte_y_retal(
            material=self.tubo_6m,
            orden_origen=self.op1,
            medida_sobrante=Decimal("0.30"),
            usuario=self.supervisor,
        )
        self.assertFalse(res_merma["creado"])
        self.assertTrue(res_merma["es_merma"])
        self.assertEqual(self.op1.calcular_rentabilidad()["costo_piezas_neto"], Decimal("1000000.00"))

        # Sobrante >= umbral (2.50 m >= 0.50 m) -> crea Retal DISPONIBLE de $25.000 acreditado a OP1
        res_ret = registrar_corte_y_retal(
            material=self.tubo_6m,
            orden_origen=self.op1,
            medida_sobrante=Decimal("2.50"),
            ubicacion_bodega="Rack A-1",
            usuario=self.supervisor,
        )
        self.assertTrue(res_ret["creado"])
        retal = res_ret["retal"]
        self.assertEqual(retal.costo_proporcional, Decimal("25000.00"))
        self.assertEqual(retal.estado, RetalMaterial.Estado.DISPONIBLE)
        # OP1 descuenta $25.000 para no distorsionar margen 60 %
        self.assertEqual(self.op1.calcular_rentabilidad()["costo_piezas_neto"], Decimal("975000.00"))

        # Sugerencia Best-Fit encuentra el retal para una pieza de 1.50 m
        sugeridos = list(buscar_retales_disponibles(self.tubo_6m, Decimal("1.50")))
        self.assertEqual(len(sugeridos), 1)
        self.assertEqual(sugeridos[0].pk, retal.pk)

        # Consumo parcial en OP2 (1.50 m de 2.50 m) -> carga $15.000 neto a OP2 y crea sub-retal de 1.00 m ($10.000)
        asig = asignar_retal_a_orden(
            retal=retal,
            orden_destino=self.op2,
            medida_a_consumir=Decimal("1.50"),
            usuario=self.almacen,
        )
        sub = asig["subretal_generado"]
        self.assertIsNotNone(sub)
        self.assertEqual(sub.medida_disponible, Decimal("1.0000"))
        self.assertEqual(sub.costo_proporcional, Decimal("10000.00"))
        # OP2 base = $250.000 + $25.000 (retal recibido) - $10.000 (subretal aprovechable) = $265.000
        self.assertEqual(self.op2.calcular_rentabilidad()["costo_piezas_neto"], Decimal("265000.00"))
        # Cero movimientos nuevos en Kardex
        self.assertEqual(MovimientoInventario.objects.count(), kardex_antes)

        # Marcar subretal como merma/chatarra revierte el crédito de $10.000 en OP2 -> $275.000
        marcar_retal_merma_chatarra(retal=sub, motivo="Doblado en manejo", usuario=self.supervisor)
        self.assertEqual(self.op2.calcular_rentabilidad()["costo_piezas_neto"], Decimal("275000.00"))

    def test_traslados_piezas_fabricadas_mp_retal_y_conjunto_sin_duplicar_kardex(self):
        from .services_logistica import (
            trasladar_conjunto_entre_ordenes,
            trasladar_materia_prima_entre_ordenes,
            trasladar_pieza_entre_ordenes,
            trasladar_retal_entre_ordenes,
        )
        from .services_produccion import explotar_conjunto_en_orden, registrar_produccion_item
        from .services_retales import registrar_corte_y_retal

        kardex_antes = MovimientoInventario.objects.count()
        explotar_conjunto_en_orden(
            orden=self.op1, conjunto=self.conjunto, cantidad_kits=Decimal("3"), usuario=self.admin
        )
        # OP1 tiene: pt1 = 6 ($600.000), pt2 = 3 ($150.000) -> total $750.000
        it_pt1 = ItemOrdenProduccion.objects.get(orden=self.op1, producto=self.pt1)
        registrar_produccion_item(item=it_pt1, cantidad_reportada=Decimal("4.00"), usuario=self.supervisor)
        it_pt1.refresh_from_db()
        self.assertEqual(it_pt1.cantidad_fabricada, Decimal("4.00"))

        # 1) Traslado de pieza ya fabricada (2 ofertadas + 2 fabricadas de pt1 a OP2)
        trasladar_pieza_entre_ordenes(
            fecha_traslado=date.today(),
            item_origen=it_pt1,
            orden_destino=self.op2,
            cantidad=Decimal("2.00"),
            cantidad_fabricada_a_trasladar=Decimal("2.00"),
            registrado_por=self.supervisor,
            observaciones="Prioridad de entrega",
        )
        it_pt1.refresh_from_db()
        it_pt1_dest = ItemOrdenProduccion.objects.get(orden=self.op2, producto=self.pt1)
        self.assertEqual(it_pt1.cantidad_ofertada, Decimal("4.00"))
        self.assertEqual(it_pt1.cantidad_fabricada, Decimal("2.00"))
        self.assertEqual(it_pt1_dest.cantidad_ofertada, Decimal("2.00"))
        self.assertEqual(it_pt1_dest.cantidad_fabricada, Decimal("2.00"))
        # Sin doble ajuste en rentabilidad: OP1 = 4*100k + 3*50k = 550k; OP2 = 2*100k = 200k
        self.assertEqual(self.op1.calcular_rentabilidad()["costo_piezas_neto"], Decimal("550000.00"))
        self.assertEqual(self.op2.calcular_rentabilidad()["costo_piezas_neto"], Decimal("200000.00"))

        # 2) Traslado de conjunto explotado (1x KIT-MM = 2 pt1 + 1 pt2) desde OP1 a OP2
        trs_conj = trasladar_conjunto_entre_ordenes(
            fecha_traslado=date.today(),
            orden_origen=self.op1,
            orden_destino=self.op2,
            conjunto=self.conjunto,
            cantidad_kits=Decimal("1"),
            incluir_fabricadas=True,
            registrado_por=self.supervisor,
        )
        self.assertEqual(len(trs_conj), 2)
        # OP1 queda con 2 pt1 ($200k) + 2 pt2 ($100k) = $300k; OP2 queda con 4 pt1 ($400k) + 1 pt2 ($50k) = $450k
        self.assertEqual(self.op1.calcular_rentabilidad()["costo_piezas_neto"], Decimal("300000.00"))
        self.assertEqual(self.op2.calcular_rentabilidad()["costo_piezas_neto"], Decimal("450000.00"))

        # 3) Traslado de materia prima asignada ($30.000 de OP1 a OP2)
        trasladar_materia_prima_entre_ordenes(
            fecha_traslado=date.today(),
            orden_origen=self.op1,
            orden_destino=self.op2,
            material=self.tubo_6m,
            cantidad=Decimal("3.00"),
            registrado_por=self.supervisor,
        )
        self.assertEqual(self.op1.calcular_rentabilidad()["costo_piezas_neto"], Decimal("270000.00"))
        self.assertEqual(self.op2.calcular_rentabilidad()["costo_piezas_neto"], Decimal("480000.00"))

        # 4) Traslado de retal ($20.000 de OP1 a OP2) sin doble conteo
        ret = registrar_corte_y_retal(
            material=self.tubo_6m, orden_origen=self.op1, medida_sobrante=Decimal("2.00"), usuario=self.supervisor
        )["retal"]
        trasladar_retal_entre_ordenes(
            fecha_traslado=date.today(), retal=ret, orden_destino=self.op2, registrado_por=self.supervisor
        )
        self.assertEqual(self.op1.calcular_rentabilidad()["costo_piezas_neto"], Decimal("250000.00"))
        self.assertEqual(self.op2.calcular_rentabilidad()["costo_piezas_neto"], Decimal("500000.00"))

        # CERO salidas duplicadas en Kardex en todo el flujo
        self.assertEqual(MovimientoInventario.objects.count(), kardex_antes)

    def test_despiece_pt_ordenado_anticircular_snapshot_inmutable_y_rbac(self):
        from .models import DespieceItemOrden
        from .services import obtener_costo_unitario_bom_producto
        from .services_produccion import agregar_item_orden

        # 1) Bloqueo de referencia circular directa (PT dentro de sí mismo)
        bom_circular = DespieceBOM(
            producto_terminado=self.pt1,
            insumo=self.pt1,
            orden=10,
            cantidad_unitaria=Decimal("1.0000"),
        )
        with self.assertRaises(ValidationError):
            bom_circular.full_clean()

        # 2) Guardar despiece ordenado vía inlineformset_factory (POST HTTP)
        url_desp = reverse("core:material_despiece", kwargs={"pk": self.pt1.pk})
        post_data = {
            "bom-TOTAL_FORMS": "2",
            "bom-INITIAL_FORMS": "0",
            "bom-MIN_NUM_FORMS": "0",
            "bom-MAX_NUM_FORMS": "1000",
            "bom-0-orden": "20",
            "bom-0-insumo": str(self.tornillo.pk),
            "bom-0-cantidad_unitaria": "4.0000",
            "bom-0-unidad_consumo": "UND",
            "bom-0-observacion": "Fijación final",
            "bom-1-orden": "10",
            "bom-1-insumo": str(self.tubo_6m.pk),
            "bom-1-cantidad_unitaria": "3.0000",
            "bom-1-unidad_consumo": "MT",
            "bom-1-observacion": "Corte a 45°",
        }
        self.client.force_login(self.supervisor)
        resp_post = self.client.post(url_desp, post_data)
        self.assertEqual(resp_post.status_code, 302)

        reglas = list(self.pt1.bom_componentes.all())
        self.assertEqual(len(reglas), 2)
        # Ordenado por campo 'orden': primero 10 (tubo), luego 20 (tornillo)
        self.assertEqual(reglas[0].insumo, self.tubo_6m)
        self.assertEqual(reglas[0].orden, 10)
        self.assertEqual(reglas[1].insumo, self.tornillo)
        self.assertEqual(reglas[1].orden, 20)

        # Costo teórico exacto: (3 m * $10.000/m) + (4 und * $1.500) = $36.000
        self.assertEqual(obtener_costo_unitario_bom_producto(self.pt1), Decimal("36000.00"))

        # Verificar indicador en catálogo y vista detalle
        resp_cat = self.client.get(reverse("core:material_list"))
        self.assertContains(resp_cat, "2 insumos")
        self.assertContains(resp_cat, "Ver / Editar Despiece")
        resp_det = self.client.get(url_desp)
        self.assertContains(resp_det, "$36.000")

        # 3) Snapshot inmutable al agregar el PT a OP1: editar receta luego NO altera OP1
        it_op1 = agregar_item_orden(
            orden=self.op1, producto=self.pt1, cantidad_ofertada=Decimal("2.00"), usuario=self.admin
        )
        self.assertEqual(it_op1.costo_unitario_bom, Decimal("36000.00"))
        self.assertEqual(it_op1.costo_total_linea, Decimal("72000.00"))
        self.assertEqual(DespieceItemOrden.objects.filter(item_orden=it_op1).count(), 2)

        # Modificamos receta maestra del PT (ahora requiere 5 m en vez de 3 m)
        regla_tubo = DespieceBOM.objects.get(producto_terminado=self.pt1, insumo=self.tubo_6m)
        regla_tubo.cantidad_unitaria = Decimal("5.0000")
        regla_tubo.save()
        self.assertEqual(obtener_costo_unitario_bom_producto(self.pt1), Decimal("56000.00"))

        # OP1 conserva intacto su costo ($72.000) y su explosión snapshot (2 * 3 m = 6.00 m, NO 10 m)
        it_op1.refresh_from_db()
        self.assertEqual(it_op1.costo_total_linea, Decimal("72000.00"))
        exp_op1 = {r["insumo"].codigo_nuevo: r["requerido"] for r in calcular_explosion_bom_orden(self.op1)}
        self.assertEqual(exp_op1["MP-TUBO-6M"], Decimal("6.00"))

        # 4) RBAC estricto de los 4 roles
        url_retales = reverse("core:retal_list")
        url_traslados = reverse("core:traslado_list")

        self.client.force_login(self.almacen)
        self.assertEqual(self.client.get(url_desp).status_code, 403)
        self.assertEqual(self.client.post(url_desp, post_data).status_code, 403)
        self.assertEqual(self.client.get(url_retales).status_code, 200)
        self.assertEqual(self.client.post(url_traslados, {"tipo_formulario": "pieza"}).status_code, 403)

        self.client.force_login(self.gerencia)
        self.assertEqual(self.client.get(url_desp).status_code, 200)
        self.assertEqual(self.client.post(url_desp, post_data).status_code, 403)
        self.assertEqual(self.client.post(url_retales, {}).status_code, 403)

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url_desp).status_code, 200)
        self.assertEqual(self.client.get(url_retales).status_code, 200)


class EndToEndOperacionCompletaTests(TestCase):
    """
    Simulación integral End-to-End en base de datos temporal de pruebas.
    Verifica el ciclo completo: Catálogo comercial + BOM ordenado + Plano PDF -> Kardex ->
    Conjunto + Orden A + Retal 2,50 m (margen sin distorsión) -> Orden B + Alerta Retal +
    Traslado entre proyectos sin doble Kardex -> Avance / Bloqueo sobreproducción -> Moneda COP -> RBAC.
    """

    def setUp(self):
        import tempfile

        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._override = self.settings(MEDIA_ROOT=self._tmp_media.name)
        self._override.enable()
        self.addCleanup(self._override.disable)

        self.admin = Usuario.objects.create_user("e2e_admin", password="Password123!", rol=Usuario.Rol.ADMINISTRADOR)
        self.gerencia = Usuario.objects.create_user("e2e_ger", password="Password123!", rol=Usuario.Rol.GERENCIA_COMERCIAL)
        self.supervisor = Usuario.objects.create_user("e2e_sup", password="Password123!", rol=Usuario.Rol.SUPERVISOR_PRODUCCION)
        self.almacen = Usuario.objects.create_user("e2e_alm", password="Password123!", rol=Usuario.Rol.ALMACENISTA)

        self.cliente = Cliente.objects.create(
            codigo="CLI-E2E",
            razon_social="Cliente Industrial Simulado S.A.S.",
            identificacion_fiscal="909888777-1",
        )
        self.destino = UbicacionDestino.objects.create(
            cliente=self.cliente,
            codigo_ubicacion="DEST-E2E",
            nombre_destino="Planta Operativa Central",
            municipio="Municipio E2E",
            departamento="Cundinamarca",
        )

    def test_flujo_completo_end_to_end_verificable(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import ComponenteConjunto, Conjunto, DespieceItemOrden, RetalMaterial
        from .services import obtener_costo_unitario_bom_producto
        from .services_logistica import trasladar_pieza_entre_ordenes
        from .services_produccion import (
            agregar_item_orden,
            explotar_conjunto_en_orden,
            registrar_produccion_item,
        )
        from .services_retales import (
            asignar_retal_a_orden,
            calcular_rendimiento_material,
            obtener_alertas_retales_orden,
            registrar_corte_y_retal,
        )
        from .templatetags.moneda import cop

        # ------------------------------------------------------------------
        # 1. Material comercial (Tubo 6,00 m a $60.000 -> $10.000/m),
        #    PT con Despiece Técnico ordenado y Plano PDF válido
        # ------------------------------------------------------------------
        tubo = CatalogoMaterial.objects.create(
            codigo_nuevo="MP-E2E-TUBO",
            descripcion="Tubo Estructural E2E 6m",
            descripcion_canonica="TUBO ESTRUCTURAL E2E 6M",
            categoria=CatalogoMaterial.Categoria.MATERIA_PRIMA,
            unidad_medida=CatalogoMaterial.UnidadMedida.MT,
            unidad_compra=CatalogoMaterial.UnidadCompra.TUBO,
            longitud_o_cantidad_comercial=Decimal("6.0000"),
            unidad_consumo=CatalogoMaterial.UnidadMedida.MT,
            merma_corte_kerf=Decimal("0.0000"),
            umbral_minimo_retal=Decimal("0.5000"),
            costo_referencia=Decimal("60000.00"),
        )
        self.assertEqual(tubo.costo_unitario_consumo, Decimal("10000.00"))
        self.assertEqual(cop(tubo.costo_referencia), "$60.000")
        self.assertEqual(cop(tubo.costo_unitario_consumo), "$10.000")

        insumo_extra = CatalogoMaterial.objects.create(
            codigo_nuevo="TOR-E2E-01",
            descripcion="Tornillo Anclaje E2E",
            descripcion_canonica="TORNILLO ANCLAJE E2E",
            categoria=CatalogoMaterial.Categoria.TORNILLERIA,
            unidad_medida=CatalogoMaterial.UnidadMedida.UND,
            costo_referencia=Decimal("2500.00"),
        )

        pt = CatalogoMaterial.objects.create(
            codigo_nuevo="PT-E2E-01",
            descripcion="Marco Estructural E2E",
            descripcion_canonica="MARCO ESTRUCTURAL E2E",
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            unidad_medida=CatalogoMaterial.UnidadMedida.UND,
            costo_referencia=Decimal("0.00"),
        )

        # Adjuntar plano PDF válido mediante vista real (MaterialUpdateView)
        self.client.force_login(self.supervisor)
        pdf_bytes = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
        resp_plano_up = self.client.post(
            reverse("core:material_update", kwargs={"pk": pt.pk}),
            {
                "codigo_nuevo": pt.codigo_nuevo,
                "descripcion": pt.descripcion,
                "categoria": pt.categoria,
                "unidad_medida": pt.unidad_medida,
                "peso_unitario_kg": "15.000",
                "costo_referencia": "0.00",
                "stock_minimo": "0.00",
                "version_plano": "Rev. 01",
                "activo": "on",
                "plano_tecnico": SimpleUploadedFile("marco_e2e.pdf", pdf_bytes, content_type="application/pdf"),
            },
        )
        self.assertEqual(resp_plano_up.status_code, 302)
        pt.refresh_from_db()
        self.assertTrue(pt.tiene_plano)
        self.assertEqual(pt.version_plano, "Rev. 01")
        resp_pdf = self.client.get(reverse("core:material_ver_plano", kwargs={"pk": pt.pk}))
        self.assertEqual(resp_pdf.status_code, 200)
        self.assertEqual(resp_pdf["Content-Type"], "application/pdf")
        self.assertEqual(resp_pdf["X-Frame-Options"], "SAMEORIGIN")
        resp_pdf.close()

        # Armar Despiece Técnico ordenado vía inlineformset_factory (3,50 m tubo + 2 tornillos)
        resp_bom = self.client.post(
            reverse("core:material_despiece", kwargs={"pk": pt.pk}),
            {
                "bom-TOTAL_FORMS": "2",
                "bom-INITIAL_FORMS": "0",
                "bom-MIN_NUM_FORMS": "0",
                "bom-MAX_NUM_FORMS": "1000",
                "bom-0-orden": "10",
                "bom-0-insumo": str(tubo.pk),
                "bom-0-cantidad_unitaria": "3.5000",
                "bom-0-unidad_consumo": "MT",
                "bom-0-observacion": "Corte principal a 90°",
                "bom-1-orden": "20",
                "bom-1-insumo": str(insumo_extra.pk),
                "bom-1-cantidad_unitaria": "2.0000",
                "bom-1-unidad_consumo": "UND",
                "bom-1-observacion": "Ensamble con fijación",
            },
        )
        self.assertEqual(resp_bom.status_code, 302)
        # Costo teórico PT = (3,50 m * $10.000/m) + (2 * $2.500) = $35.000 + $5.000 = $40.000
        self.assertEqual(obtener_costo_unitario_bom_producto(pt), Decimal("40000.00"))

        # ------------------------------------------------------------------
        # 2. Compra al Kardex (entrada de 2 tubos a $60.000) -> saldo y costo
        # ------------------------------------------------------------------
        mov_compra = registrar_movimiento_kardex(
            numero_documento="FC-E2E-001",
            fecha_movimiento=date.today(),
            material=tubo,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.ENTRADA_COMPRA,
            cantidad=Decimal("2.0000"),
            costo_unitario=Decimal("60000.00"),
            registrado_por=self.almacen,
            observaciones="Compra 2 tubos comerciales de 6m",
        )
        self.assertEqual(obtener_saldo_material(tubo), Decimal("2.0000"))
        self.assertEqual(mov_compra.costo_unitario, Decimal("60000.00"))

        # ------------------------------------------------------------------
        # 3. Conjunto + Orden A + Consumo + Retal 2,50 m ($25.000) + Margen
        # ------------------------------------------------------------------
        conjunto = Conjunto.objects.create(codigo="KIT-E2E-01", nombre="Conjunto Modular E2E", activo=True)
        ComponenteConjunto.objects.create(conjunto=conjunto, material=pt, cantidad_base=Decimal("1.0000"))

        cot_a = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-E2E-A",
            version=1,
            cliente=self.cliente,
            destino=self.destino,
            fecha_emision=date.today(),
            numero_orden_servicio="OS-E2E-A",
            valor_venta_sin_iva=Decimal("250000.00"),
            estado=CotizacionComercial.Estado.APROBADA,
            creado_por=self.gerencia,
        )
        orden_a = OrdenProduccion.objects.create(
            codigo_op="OP-E2E-A",
            cotizacion=cot_a,
            cliente=self.cliente,
            destino=self.destino,
            fecha_inicio=date.today(),
            fecha_compromiso_entrega=date.today() + timedelta(days=8),
            valor_venta_aprobado=Decimal("250000.00"),
            meta_margen_pct=Decimal("60.00"),
        )

        # Explotar 2x KIT-E2E-01 en Orden A (2 PT x $40.000 = $80.000, snapshot congelado)
        explotar_conjunto_en_orden(
            orden=orden_a, conjunto=conjunto, cantidad_kits=Decimal("2"), usuario=self.admin
        )
        item_a = ItemOrdenProduccion.objects.get(orden=orden_a, producto=pt)
        self.assertEqual(item_a.cantidad_ofertada, Decimal("2.00"))
        self.assertEqual(item_a.costo_unitario_bom, Decimal("40000.00"))
        self.assertEqual(item_a.costo_total_linea, Decimal("80000.00"))
        self.assertEqual(DespieceItemOrden.objects.filter(item_orden=item_a).count(), 2)

        # Cálculo de rendimiento al cortar 1 tubo de 6,00 m para 1 pieza de 3,50 m
        rend = calcular_rendimiento_material(material=tubo, medida_pieza=Decimal("3.50"), cantidad_piezas=1)
        self.assertEqual(rend["piezas_por_unidad"], 1)
        self.assertEqual(rend["sobrante_ultima_unidad"], Decimal("2.5000"))
        self.assertTrue(rend["es_retal_aprovechable"])
        self.assertEqual(rend["valor_retal_estimado"], Decimal("25000.00"))

        # Salida física de 1 tubo en Kardex + registro del retal de 2,50 m ($25.000)
        registrar_movimiento_kardex(
            numero_documento="SAL-E2E-A1",
            fecha_movimiento=date.today(),
            material=tubo,
            tipo_movimiento=MovimientoInventario.TipoMovimiento.SALIDA_FABRICACION,
            cantidad=Decimal("1.0000"),
            costo_unitario=Decimal("60000.00"),
            orden=orden_a,
            registrado_por=self.almacen,
        )
        self.assertEqual(obtener_saldo_material(tubo), Decimal("1.0000"))

        res_retal = registrar_corte_y_retal(
            material=tubo,
            orden_origen=orden_a,
            medida_sobrante=rend["sobrante_ultima_unidad"],
            ubicacion_bodega="Rack Retales E2E",
            usuario=self.supervisor,
        )
        self.assertTrue(res_retal["creado"])
        retal = res_retal["retal"]
        self.assertEqual(retal.medida_disponible, Decimal("2.5000"))
        self.assertEqual(retal.costo_proporcional, Decimal("25000.00"))
        self.assertEqual(retal.estado, RetalMaterial.Estado.DISPONIBLE)

        # Rentabilidad Orden A: $80.000 - $25.000 crédito retal = $55.000 -> utilidad $195.000 (margen 78,00 %)
        rent_a = orden_a.calcular_rentabilidad()
        self.assertEqual(rent_a["costo_piezas_neto"], Decimal("55000.00"))
        self.assertEqual(rent_a["credito_retales_generados"], Decimal("25000.00"))
        self.assertEqual(rent_a["utilidad_real"], Decimal("195000.00"))
        self.assertEqual(rent_a["margen_real_pct"], Decimal("78.00"))
        self.assertTrue(rent_a["cumple_meta"])

        # ------------------------------------------------------------------
        # 4. Orden B + Detección/Sugerencia de Retal + Traslado A -> B sin doble Kardex
        # ------------------------------------------------------------------
        cot_b = CotizacionComercial.objects.create(
            codigo_cotizacion="COT-E2E-B",
            version=1,
            cliente=self.cliente,
            destino=self.destino,
            fecha_emision=date.today(),
            numero_orden_servicio="OS-E2E-B",
            valor_venta_sin_iva=Decimal("200000.00"),
            estado=CotizacionComercial.Estado.APROBADA,
            creado_por=self.gerencia,
        )
        orden_b = OrdenProduccion.objects.create(
            codigo_op="OP-E2E-B",
            cotizacion=cot_b,
            cliente=self.cliente,
            destino=self.destino,
            fecha_inicio=date.today(),
            fecha_compromiso_entrega=date.today() + timedelta(days=10),
            valor_venta_aprobado=Decimal("200000.00"),
        )
        agregar_item_orden(orden=orden_b, producto=pt, cantidad_ofertada=Decimal("1.00"), usuario=self.admin)

        # Verificar sugerencia automática del retal DISPONIBLE en Orden B
        exp_b = calcular_explosion_bom_orden(orden_b)
        alertas_b = obtener_alertas_retales_orden(orden_b, exp_b)
        self.assertEqual(len(alertas_b), 1)
        self.assertEqual(alertas_b[0]["mejor_retal"].pk, retal.pk)

        self.client.force_login(self.supervisor)
        resp_op_b = self.client.get(reverse("core:orden_detail", kwargs={"pk": orden_b.pk}))
        self.assertEqual(resp_op_b.status_code, 200)
        self.assertContains(resp_op_b, retal.codigo_retal)

        # Reportar 1 unidad fabricada en Orden A y trasladarla a Orden B
        registrar_produccion_item(item=item_a, cantidad_reportada=Decimal("1.00"), usuario=self.supervisor)
        item_a.refresh_from_db()
        self.assertEqual(item_a.cantidad_fabricada, Decimal("1.00"))
        self.assertEqual(item_a.cantidad_pendiente, Decimal("1.00"))

        kardex_antes_traslado = MovimientoInventario.objects.count()
        trasladar_pieza_entre_ordenes(
            fecha_traslado=date.today(),
            item_origen=item_a,
            orden_destino=orden_b,
            cantidad=Decimal("1.00"),
            cantidad_fabricada_a_trasladar=Decimal("1.00"),
            registrado_por=self.supervisor,
            observaciones="Traslado prioritario A -> B",
        )
        item_a.refresh_from_db()
        item_b = ItemOrdenProduccion.objects.get(orden=orden_b, producto=pt)
        self.assertEqual(item_a.cantidad_ofertada, Decimal("1.00"))
        self.assertEqual(item_a.cantidad_fabricada, Decimal("0.00"))
        self.assertEqual(item_b.cantidad_ofertada, Decimal("2.00"))
        self.assertEqual(item_b.cantidad_fabricada, Decimal("1.00"))
        self.assertEqual(item_b.cantidad_pendiente, Decimal("1.00"))

        # Reutilizar el retal de 2,50 m en Orden B (sin tocar Kardex)
        asignar_retal_a_orden(retal=retal, orden_destino=orden_b, usuario=self.almacen)
        retal.refresh_from_db()
        self.assertEqual(retal.estado, RetalMaterial.Estado.ASIGNADO)
        self.assertEqual(retal.orden_destino_id, orden_b.pk)
        # CERO movimientos adicionales en Kardex tras traslado y uso de retal
        self.assertEqual(MovimientoInventario.objects.count(), kardex_antes_traslado)
        self.assertEqual(obtener_saldo_material(tubo), Decimal("1.0000"))

        # Rentabilidad final sin doble ajuste:
        # Orden A: 1 PT ($40.000) - $25.000 retal = $15.000
        # Orden B: 2 PT ($80.000) + $25.000 retal consumido = $105.000
        self.assertEqual(orden_a.calcular_rentabilidad()["costo_piezas_neto"], Decimal("15000.00"))
        self.assertEqual(orden_b.calcular_rentabilidad()["costo_piezas_neto"], Decimal("105000.00"))

        # ------------------------------------------------------------------
        # 5. Avance parcial + Bloqueo sobreproducción + Formato COP + RBAC Almacenista
        # ------------------------------------------------------------------
        registrar_produccion_item(item=item_b, cantidad_reportada=Decimal("0.50"), usuario=self.supervisor)
        item_b.refresh_from_db()
        self.assertEqual(item_b.cantidad_fabricada, Decimal("1.50"))
        self.assertEqual(item_b.cantidad_pendiente, Decimal("0.50"))

        # Tentativa de sobreproducción (+1,00 -> 2,50 > 2,00) SIN confirmación -> BLOQUEADA
        with self.assertRaises(ValidationError):
            registrar_produccion_item(
                item=item_b,
                cantidad_reportada=Decimal("1.00"),
                confirmar_sobreproduccion=False,
                usuario=self.supervisor,
            )
        item_b.refresh_from_db()
        self.assertEqual(item_b.cantidad_fabricada, Decimal("1.50"))

        # Verificar formato de moneda en HTML ($60.000 y $10.000)
        self.client.force_login(self.gerencia)
        resp_cat = self.client.get(reverse("core:material_list"))
        self.assertContains(resp_cat, "$60.000")
        self.assertContains(resp_cat, "$10.000")

        # Validación estricta RBAC del rol Almacenista en vistas financieras y restringidas
        self.client.force_login(self.almacen)
        self.assertEqual(self.client.get(reverse("core:cotizacion_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:flete_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:informe_semanal")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:auditoria_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("core:material_despiece", kwargs={"pk": pt.pk})).status_code, 403)
        self.assertEqual(self.client.post(reverse("core:traslado_list"), {"tipo_formulario": "pieza"}).status_code, 403)

        # En orden_detail y retal_list puede entrar (200), pero SIN fuga de datos financieros
        resp_op_alm = self.client.get(reverse("core:orden_detail", kwargs={"pk": orden_a.pk}))
        self.assertEqual(resp_op_alm.status_code, 200)
        self.assertNotContains(resp_op_alm, "Venta Aprobada")
        self.assertNotContains(resp_op_alm, "$250.000")
        resp_ret_alm = self.client.get(reverse("core:retal_list"))
        self.assertEqual(resp_ret_alm.status_code, 200)
        self.assertNotContains(resp_ret_alm, "$25.000")
