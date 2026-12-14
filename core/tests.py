from datetime import date, timedelta
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from .models import (
    AjusteConteoFisico,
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
