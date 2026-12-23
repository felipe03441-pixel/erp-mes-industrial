from decimal import Decimal
from pathlib import Path
from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q, Sum, Value
from django.db.models.functions import Coalesce

EXTENSIONES_PLANO_PERMITIDAS = ["pdf", "png", "jpg"]
MAX_PLANO_BYTES = 15 * 1024 * 1024  # 15 MB


def ruta_plano_material(instance: "CatalogoMaterial", filename: str) -> str:
    ext = Path(filename).suffix.lower()
    codigo_seguro = "".join(
        ch for ch in (instance.codigo_nuevo or "PIEZA").upper() if ch.isalnum() or ch in ("-", "_")
    )
    return f"planos_piezas/{codigo_seguro}{ext}"


def validar_archivo_plano(archivo) -> None:
    if not archivo:
        return
    if getattr(archivo, "size", 0) > MAX_PLANO_BYTES:
        raise ValidationError("El plano técnico excede el tamaño máximo permitido (15 MB).")
    ext = Path(archivo.name).suffix.lower().lstrip(".")
    if ext not in EXTENSIONES_PLANO_PERMITIDAS:
        raise ValidationError("Formato no permitido. Solo se aceptan archivos .pdf, .png o .jpg.")
    pos = archivo.tell() if hasattr(archivo, "tell") else 0
    cabecera = archivo.read(8)
    if hasattr(archivo, "seek"):
        archivo.seek(pos)
    firmas_validas = {
        "pdf": (b"%PDF-",),
        "png": (b"\x89PNG\r\n\x1a\n",),
        "jpg": (b"\xff\xd8\xff",),
    }
    if not any(cabecera.startswith(sig) for sig in firmas_validas[ext]):
        raise ValidationError("El contenido del archivo no corresponde al formato declarado (.pdf, .png o .jpg).")


# ==============================================================================
# 0. BASE, USUARIOS (RBAC) Y AUDITORÍA
# ==============================================================================


class TimeStampedModel(models.Model):
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Usuario(AbstractUser):
    class Rol(models.TextChoices):
        ADMINISTRADOR = "ADMIN", "Administrador"
        SUPERVISOR_PRODUCCION = "SUPERVISOR", "Supervisor de Producción"
        ALMACENISTA = "ALMACEN", "Almacenista"
        GERENCIA_COMERCIAL = "GERENCIA", "Gerencia / Comercial"

    rol = models.CharField(
        max_length=20,
        choices=Rol.choices,
        default=Rol.ALMACENISTA,
        db_index=True,
    )
    cargo = models.CharField(max_length=100, blank=True)

    class Meta:
        verbose_name = "Usuario"
        verbose_name_plural = "Usuarios"

    def __str__(self) -> str:
        return f"{self.username} ({self.get_rol_display()})"


class AuditLog(models.Model):
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="acciones_auditadas",
    )
    fecha_hora = models.DateTimeField(auto_now_add=True, db_index=True)
    modulo = models.CharField(max_length=40, db_index=True)
    accion = models.CharField(max_length=40)
    entidad = models.CharField(max_length=60)
    objeto_id = models.CharField(max_length=40)
    detalle = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-fecha_hora"]
        verbose_name = "Registro de Auditoría"
        verbose_name_plural = "Registros de Auditoría"
        indexes = [models.Index(fields=["modulo", "entidad", "objeto_id"])]

    def __str__(self) -> str:
        return f"[{self.fecha_hora:%Y-%m-%d %H:%M}] {self.modulo} - {self.accion} ({self.entidad} #{self.objeto_id})"


# ==============================================================================
# 1. MÓDULO COMERCIAL, FINANCIERO Y ÓRDENES DE PRODUCCIÓN
# ==============================================================================


class Cliente(TimeStampedModel):
    codigo = models.CharField(max_length=20, unique=True)
    razon_social = models.CharField(max_length=160, unique=True)
    identificacion_fiscal = models.CharField(max_length=30, unique=True)
    contacto_principal = models.CharField(max_length=120, blank=True)
    correo_contacto = models.EmailField(blank=True)
    activo = models.BooleanField(default=True)

    class Meta:
        ordering = ["razon_social"]
        verbose_name = "Cliente"
        verbose_name_plural = "Clientes"

    def __str__(self) -> str:
        return f"{self.codigo} - {self.razon_social}"


class UbicacionDestino(TimeStampedModel):
    """Maestro editable de predios, fincas o sedes de entrega."""

    cliente = models.ForeignKey(
        Cliente, on_delete=models.PROTECT, related_name="ubicaciones"
    )
    codigo_ubicacion = models.CharField(max_length=25, unique=True)
    nombre_destino = models.CharField(max_length=140)
    municipio = models.CharField(max_length=80)
    departamento = models.CharField(max_length=80)
    direccion_referencia = models.CharField(max_length=200, blank=True)
    distancia_planta_km = models.DecimalField(
        max_digits=7,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    activa = models.BooleanField(default=True)

    class Meta:
        ordering = ["cliente", "nombre_destino"]
        verbose_name = "Ubicación de Destino"
        verbose_name_plural = "Ubicaciones de Destino"
        constraints = [
            models.UniqueConstraint(
                fields=["cliente", "nombre_destino"],
                name="uq_cliente_nombre_destino",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.nombre_destino} ({self.municipio})"


class CotizacionComercial(TimeStampedModel):
    class Estado(models.TextChoices):
        BORRADOR = "BORRADOR", "Borrador"
        ENVIADA = "ENVIADA", "Enviada al Cliente"
        APROBADA = "APROBADA", "Aprobada (Con Orden de Servicio)"
        MODIFICADA = "MODIFICADA", "Reemplazada por Nueva Versión"
        RECHAZADA = "RECHAZADA", "Rechazada"

    codigo_cotizacion = models.CharField(max_length=30)
    version = models.PositiveSmallIntegerField(default=1)
    cliente = models.ForeignKey(
        Cliente, on_delete=models.PROTECT, related_name="cotizaciones"
    )
    destino = models.ForeignKey(
        UbicacionDestino, on_delete=models.PROTECT, related_name="cotizaciones"
    )
    fecha_emision = models.DateField()
    numero_orden_servicio = models.CharField(max_length=50, blank=True)
    valor_venta_sin_iva = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    tope_flete_ofertado = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Presupuesto máximo de transporte ofertado al cliente.",
    )
    estado = models.CharField(
        max_length=15, choices=Estado.choices, default=Estado.BORRADOR, db_index=True
    )
    creado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="cotizaciones_creadas",
    )
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["-fecha_emision", "-version"]
        verbose_name = "Cotización Comercial"
        verbose_name_plural = "Cotizaciones Comerciales"
        constraints = [
            models.UniqueConstraint(
                fields=["codigo_cotizacion", "version"],
                name="uq_cotizacion_version",
            ),
        ]

    def clean(self) -> None:
        if self.destino_id and self.cliente_id and self.destino.cliente_id != self.cliente_id:
            raise ValidationError("La ubicación de destino no pertenece al cliente seleccionado.")
        if self.estado == self.Estado.APROBADA and not self.numero_orden_servicio.strip():
            raise ValidationError(
                "No se puede aprobar la cotización sin número de Orden de Servicio del cliente."
            )

    def __str__(self) -> str:
        return f"{self.codigo_cotizacion} v{self.version} - {self.cliente.razon_social}"


class OrdenProduccion(TimeStampedModel):
    class Estado(models.TextChoices):
        PROGRAMADA = "PROGRAMADA", "Programada"
        EN_PROCESO = "EN_PROCESO", "En Proceso"
        DESPACHO_PARCIAL = "DESPACHO_PARCIAL", "Despacho Parcial"
        ENTREGADA = "ENTREGADA", "Entregada Conforme"
        CERRADA = "CERRADA", "Cerrada Financieramente"
        ANULADA = "ANULADA", "Anulada"

    codigo_op = models.CharField(max_length=30, unique=True, db_index=True)
    cotizacion = models.ForeignKey(
        CotizacionComercial, on_delete=models.PROTECT, related_name="ordenes_produccion"
    )
    cliente = models.ForeignKey(
        Cliente, on_delete=models.PROTECT, related_name="ordenes_produccion"
    )
    destino = models.ForeignKey(
        UbicacionDestino, on_delete=models.PROTECT, related_name="ordenes_produccion"
    )
    fecha_inicio = models.DateField()
    fecha_compromiso_entrega = models.DateField(db_index=True)
    valor_venta_aprobado = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    meta_margen_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("60.00"),
        validators=[MinValueValidator(Decimal("0.00")), MaxValueValidator(Decimal("100.00"))],
    )
    estado = models.CharField(
        max_length=20, choices=Estado.choices, default=Estado.PROGRAMADA, db_index=True
    )
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["fecha_compromiso_entrega", "codigo_op"]
        verbose_name = "Orden de Producción"
        verbose_name_plural = "Órdenes de Producción"
        constraints = [
            models.CheckConstraint(
                condition=Q(fecha_compromiso_entrega__gte=F("fecha_inicio")),
                name="ck_op_fecha_entrega_gte_inicio",
            ),
            models.CheckConstraint(
                condition=Q(meta_margen_pct__gte=Decimal("0.00"), meta_margen_pct__lte=Decimal("100.00")),
                name="ck_op_meta_margen_rango",
            ),
        ]

    def clean(self) -> None:
        if self.cotizacion_id and self.cotizacion.estado != CotizacionComercial.Estado.APROBADA:
            raise ValidationError(
                "Toda Orden de Producción exige una Cotización Comercial en estado APROBADA."
            )
        if self.destino_id and self.cliente_id and self.destino.cliente_id != self.cliente_id:
            raise ValidationError("El destino seleccionado no pertenece al cliente de la orden.")
        if self.pk and self.estado in (self.Estado.ENTREGADA, self.Estado.CERRADA):
            if self.novedades_despacho.exclude(estado=NovedadDespacho.Estado.RESUELTA).exists():
                raise ValidationError(
                    "Bloqueo operativo: la orden tiene novedades/faltantes abiertos y debe permanecer en DESPACHO_PARCIAL."
                )
            if self.remisiones_contratistas.filter(
                estado__in=[
                    RemisionHerramientaContratista.Estado.EN_POSESION_CONTRATISTA,
                    RemisionHerramientaContratista.Estado.DEVOLUCION_PARCIAL,
                ]
            ).exists():
                raise ValidationError(
                    "Bloqueo de custodia: existen herramientas en posesión de contratista sin acta de cierre."
                )

    def calcular_rentabilidad(self) -> dict:
        """Consolida costo real total, utilidad y % margen sobre venta (Meta 60 %)."""
        piezas_base = self.items.aggregate(s=Sum("costo_total_linea"))["s"] or Decimal("0.00")
        tr_in_p = (
            self.traslados_entrantes.filter(
                tipo_costo=TrasladoOrden.TipoCosto.PIEZAS,
                afecta_items_orden=False,
            ).aggregate(s=Sum("costo_total"))["s"]
            or Decimal("0.00")
        )
        tr_out_p = (
            self.traslados_salientes.filter(
                tipo_costo=TrasladoOrden.TipoCosto.PIEZAS,
                afecta_items_orden=False,
            ).aggregate(s=Sum("costo_total"))["s"]
            or Decimal("0.00")
        )
        credito_retales = (
            self.retales_generados.exclude(estado=RetalMaterial.Estado.MERMA_CHATARRA).aggregate(
                s=Sum("costo_proporcional")
            )["s"]
            or Decimal("0.00")
        )
        cargo_retales = (
            self.retales_consumidos.filter(estado=RetalMaterial.Estado.ASIGNADO).aggregate(
                s=Sum("costo_proporcional")
            )["s"]
            or Decimal("0.00")
        )
        costo_piezas_neto = piezas_base + tr_in_p - tr_out_p - credito_retales + cargo_retales

        mod_taller = self.asignaciones_planta.aggregate(s=Sum("costo_total_asignacion"))["s"] or Decimal("0.00")

        ext_base = self.servicios_externos.aggregate(s=Sum("costo_total"))["s"] or Decimal("0.00")
        tr_in_e = (
            self.traslados_entrantes.filter(tipo_costo=TrasladoOrden.TipoCosto.SERVICIO_EXTERNO).aggregate(
                s=Sum("costo_total")
            )["s"]
            or Decimal("0.00")
        )
        tr_out_e = (
            self.traslados_salientes.filter(tipo_costo=TrasladoOrden.TipoCosto.SERVICIO_EXTERNO).aggregate(
                s=Sum("costo_total")
            )["s"]
            or Decimal("0.00")
        )
        costo_servicios_ext = ext_base + tr_in_e - tr_out_e

        costo_fletes = (
            self.prorrateos_flete.filter(viaje__es_urgencia_facturable_cliente=False).aggregate(
                s=Sum("monto_asignado")
            )["s"]
            or Decimal("0.00")
        )
        costo_contratistas = self.costos_montaje.aggregate(s=Sum("costo_mano_obra"))["s"] or Decimal("0.00")
        costo_reprocesos = (
            self.reclamos_no_calidad.aggregate(s=Sum("costo_total_reproceso"))["s"] or Decimal("0.00")
        )

        costo_total = (
            costo_piezas_neto
            + mod_taller
            + costo_servicios_ext
            + costo_fletes
            + costo_contratistas
            + costo_reprocesos
        )
        utilidad = self.valor_venta_aprobado - costo_total
        margen_pct = (
            ((utilidad / self.valor_venta_aprobado) * Decimal("100.00")).quantize(Decimal("0.01"))
            if self.valor_venta_aprobado > 0
            else Decimal("0.00")
        )
        return {
            "costo_piezas_neto": costo_piezas_neto,
            "credito_retales_generados": credito_retales,
            "cargo_retales_consumidos": cargo_retales,
            "costo_mod_taller": mod_taller,
            "costo_servicios_externos": costo_servicios_ext,
            "costo_fletes": costo_fletes,
            "costo_contratistas_campo": costo_contratistas,
            "costo_no_calidad": costo_reprocesos,
            "costo_total_real": costo_total,
            "utilidad_real": utilidad,
            "margen_real_pct": margen_pct,
            "cumple_meta": margen_pct >= self.meta_margen_pct,
        }

    def __str__(self) -> str:
        return f"{self.codigo_op} - {self.cliente.razon_social} ({self.destino.nombre_destino})"


# ==============================================================================
# 2. MÓDULO DE INVENTARIO (KARDEX IDEMPOTENTE), BOM Y CONTEO FÍSICO
# ==============================================================================


class CatalogoMaterialQuerySet(models.QuerySet):
    def con_saldo_kardex(self):
        dec_field = models.DecimalField(max_digits=14, decimal_places=4)
        zero = Value(Decimal("0.0000"), output_field=dec_field)
        return self.annotate(
            total_entradas=Coalesce(Sum("movimientos__cantidad_entrada"), zero, output_field=dec_field),
            total_salidas=Coalesce(Sum("movimientos__cantidad_salida"), zero, output_field=dec_field),
        ).annotate(saldo_actual=F("total_entradas") - F("total_salidas"))


class CatalogoMaterial(TimeStampedModel):
    class Categoria(models.TextChoices):
        PRODUCTO_TERMINADO = "PRODUCTO_TERMINADO", "Producto Terminado"
        MATERIA_PRIMA = "MATERIA_PRIMA", "Materia Prima"
        TORNILLERIA = "TORNILLERIA", "Tornillería"
        CONSUMIBLE = "CONSUMIBLE", "Consumible"
        SERVICIO = "SERVICIO", "Servicio Externo"
    class UnidadMedida(models.TextChoices):
        MT = "MT", "Metros (MT)"
        UND = "UND", "Unidades (UND)"
        GAL = "GAL", "Galones (GAL)"
        KG = "KG", "Kilos (KG)"
        BTO = "BTO", "Bultos (BTO)"
        LT = "LT", "Litros (LT)"
        M2 = "M2", "Metros cuadrados (M2)"
        JGO = "JGO", "Juego (JGO)"

    class UnidadCompra(models.TextChoices):
        UNIDAD = "UNIDAD", "Unidad individual"
        TRAMO = "TRAMO", "Tramo / Perfil"
        TUBO = "TUBO", "Tubo comercial"
        LAMINA = "LAMINA", "Lámina / Plancha"
        ROLLO = "ROLLO", "Rollo"
        CAJA = "CAJA", "Caja / Paquete"
        GALON = "GALON", "Galón / Cuñete"
        BULTO = "BULTO", "Bulto / Saco"

    codigo_nuevo = models.CharField(max_length=30, unique=True, db_index=True)
    descripcion = models.CharField(max_length=200)
    descripcion_canonica = models.CharField(max_length=200, unique=True)
    categoria = models.CharField(max_length=25, choices=Categoria.choices, db_index=True)
    unidad_medida = models.CharField(max_length=15, choices=UnidadMedida.choices, default=UnidadMedida.UND)
    unidad_compra = models.CharField(
        max_length=25,
        choices=UnidadCompra.choices,
        default=UnidadCompra.UNIDAD,
        help_text="Presentación comercial de compra (ej. Tubo, Tramo, Lámina).",
    )
    longitud_o_cantidad_comercial = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        default=Decimal("1.0000"),
        validators=[MinValueValidator(Decimal("0.0001"))],
        help_text="Cantidad de unidad de consumo que trae 1 unidad comercial (ej. 6.00 m por tubo).",
    )
    unidad_consumo = models.CharField(
        max_length=15,
        choices=UnidadMedida.choices,
        blank=True,
        default="",
        help_text="Unidad técnica de consumo en planta/BOM (si está vacío usa la unidad de medida).",
    )
    merma_corte_kerf = models.DecimalField(
        max_digits=8,
        decimal_places=4,
        default=Decimal("0.0000"),
        validators=[MinValueValidator(Decimal("0.0000"))],
        help_text="Margen opcional de pérdida por corte (kerf) en unidad de consumo (ej. 0.003 m).",
    )
    umbral_minimo_retal = models.DecimalField(
        max_digits=10,
        decimal_places=4,
        default=Decimal("0.5000"),
        validators=[MinValueValidator(Decimal("0.0000"))],
        help_text="Medida mínima para considerar un sobrante como retal aprovechable.",
    )
    peso_unitario_kg = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        default=Decimal("0.000"),
        validators=[MinValueValidator(Decimal("0.000"))],
    )
    costo_referencia = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    stock_minimo = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    plano_tecnico = models.FileField(
        upload_to=ruta_plano_material,
        null=True,
        blank=True,
        validators=[
            FileExtensionValidator(allowed_extensions=EXTENSIONES_PLANO_PERMITIDAS),
            validar_archivo_plano,
        ],
        help_text="Plano técnico opcional (.pdf, .png o .jpg, máx. 15 MB).",
    )
    version_plano = models.CharField(
        max_length=30,
        blank=True,
        default="",
        help_text="Versión o revisión vigente del plano (ej. Rev. 01).",
    )
    activo = models.BooleanField(default=True)

    objects = CatalogoMaterialQuerySet.as_manager()

    class Meta:
        ordering = ["codigo_nuevo"]
        verbose_name = "Material / Producto"
        verbose_name_plural = "Catálogo de Materiales"

    @property
    def tiene_plano(self) -> bool:
        return bool(self.plano_tecnico and self.plano_tecnico.name)

    @property
    def tipo_plano(self) -> str:
        if not self.tiene_plano:
            return ""
        ext = Path(self.plano_tecnico.name).suffix.lower()
        if ext == ".pdf":
            return "pdf"
        if ext in (".png", ".jpg"):
            return "imagen"
        return ""

    @property
    def unidad_consumo_efectiva(self) -> str:
        return self.unidad_consumo or self.unidad_medida

    @property
    def costo_unitario_consumo(self) -> Decimal:
        """Costo proporcional real por 1 unidad de consumo (ej. costo por metro)."""
        if self.longitud_o_cantidad_comercial and self.longitud_o_cantidad_comercial > Decimal("1.0000"):
            return (self.costo_referencia / self.longitud_o_cantidad_comercial).quantize(Decimal("0.01"))
        return (self.costo_referencia or Decimal("0.00")).quantize(Decimal("0.01"))

    def __str__(self) -> str:
        return f"{self.codigo_nuevo} - {self.descripcion} ({self.unidad_medida})"


class ItemOrdenProduccion(TimeStampedModel):
    orden = models.ForeignKey(
        OrdenProduccion, on_delete=models.CASCADE, related_name="items"
    )
    producto = models.ForeignKey(
        CatalogoMaterial, on_delete=models.PROTECT, related_name="items_op"
    )
    cantidad_ofertada = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    cantidad_fabricada = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Cantidad acumulada reportada como terminada para este ítem.",
    )
    costo_unitario_bom = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    costo_total_linea = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )

    class Meta:
        verbose_name = "Ítem de Orden de Producción"
        verbose_name_plural = "Ítems de Orden de Producción"
        constraints = [
            models.UniqueConstraint(fields=["orden", "producto"], name="uq_op_producto"),
            models.CheckConstraint(
                condition=Q(cantidad_fabricada__gte=Decimal("0.00")),
                name="ck_item_op_fabricada_no_negativa",
            ),
        ]

    @property
    def cantidad_pendiente(self) -> Decimal:
        """Saldo pendiente por fabricar contra la oferta (nunca negativo)."""
        return max(
            Decimal("0.00"),
            (self.cantidad_ofertada - self.cantidad_fabricada).quantize(Decimal("0.01")),
        )

    @property
    def cantidad_excedente(self) -> Decimal:
        """Unidades fabricadas por encima de la oferta inicial (sobreproducción confirmada)."""
        return max(
            Decimal("0.00"),
            (self.cantidad_fabricada - self.cantidad_ofertada).quantize(Decimal("0.01")),
        )

    @property
    def porcentaje_avance(self) -> Decimal:
        if self.cantidad_ofertada <= Decimal("0.00"):
            return Decimal("0.00")
        pct = (self.cantidad_fabricada / self.cantidad_ofertada) * Decimal("100.00")
        return min(Decimal("100.00"), pct.quantize(Decimal("0.01")))

    def save(self, *args, **kwargs) -> None:
        self.costo_total_linea = (self.cantidad_ofertada * self.costo_unitario_bom).quantize(Decimal("0.01"))
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.orden.codigo_op} | {self.producto.codigo_nuevo} x {self.cantidad_ofertada}"


class HomologacionCodigo(TimeStampedModel):
    """Mapeo de códigos antiguos/heredados hacia el código nuevo único."""

    codigo_antiguo = models.CharField(max_length=40, unique=True, db_index=True)
    material = models.ForeignKey(
        CatalogoMaterial, on_delete=models.PROTECT, related_name="codigos_antiguos"
    )
    origen_documento = models.CharField(max_length=120, blank=True)

    class Meta:
        verbose_name = "Homologación de Código"
        verbose_name_plural = "Homologaciones de Códigos"

    def __str__(self) -> str:
        return f"{self.codigo_antiguo} -> {self.material.codigo_nuevo}"


class DespieceBOM(TimeStampedModel):
    producto_terminado = models.ForeignKey(
        CatalogoMaterial,
        on_delete=models.PROTECT,
        related_name="bom_componentes",
        limit_choices_to={"categoria": CatalogoMaterial.Categoria.PRODUCTO_TERMINADO},
    )
    insumo = models.ForeignKey(
        CatalogoMaterial,
        on_delete=models.PROTECT,
        related_name="bom_usado_en",
        limit_choices_to={"categoria__in": ["MATERIA_PRIMA", "TORNILLERIA", "CONSUMIBLE"]},
    )
    orden = models.PositiveSmallIntegerField(
        default=10,
        db_index=True,
        validators=[MinValueValidator(1)],
        help_text="Secuencia de corte o armado del insumo dentro del PT.",
    )
    cantidad_unitaria = models.DecimalField(
        max_digits=12, decimal_places=4, validators=[MinValueValidator(Decimal("0.0001"))]
    )
    unidad_consumo = models.CharField(
        max_length=15,
        choices=CatalogoMaterial.UnidadMedida.choices,
        blank=True,
        default="",
        help_text="Unidad de consumo en la receta (si se omite usa la unidad del insumo).",
    )
    medida_corte_mm = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    medida_consumo = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        default=Decimal("0.0000"),
        validators=[MinValueValidator(Decimal("0.0000"))],
        help_text="Medida parcial requerida por pieza en unidad de consumo (ej. 3.00 m).",
    )
    usar_rendimiento_comercial = models.BooleanField(
        default=False,
        help_text="Calcula costo proporcional desde la presentación comercial del insumo.",
    )
    requiere_proceso_externo = models.CharField(max_length=40, blank=True)
    observacion = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="Nota técnica de taller (ej. Corte a 45°, Soldadura MIG).",
    )

    class Meta:
        ordering = ["producto_terminado__codigo_nuevo", "orden", "insumo__codigo_nuevo"]
        verbose_name = "Despiece (BOM)"
        verbose_name_plural = "Despieces (BOM)"
        constraints = [
            models.UniqueConstraint(
                fields=["producto_terminado", "insumo"], name="uq_bom_pt_insumo"
            ),
            models.CheckConstraint(
                condition=~Q(producto_terminado=F("insumo")),
                name="ck_bom_no_autoreferencia",
            ),
        ]

    @property
    def unidad_consumo_efectiva(self) -> str:
        return self.unidad_consumo or self.insumo.unidad_consumo_efectiva

    @property
    def costo_unitario_proporcional(self) -> Decimal:
        if self.usar_rendimiento_comercial or self.insumo.longitud_o_cantidad_comercial > Decimal("1.0000"):
            return self.insumo.costo_unitario_consumo
        return (self.insumo.costo_referencia or Decimal("0.00")).quantize(Decimal("0.01"))

    @property
    def subtotal_costo(self) -> Decimal:
        return (self.cantidad_unitaria * self.costo_unitario_proporcional).quantize(Decimal("0.01"))

    def clean(self) -> None:
        if self.producto_terminado_id and self.insumo_id:
            if self.producto_terminado_id == self.insumo_id:
                raise ValidationError(
                    "Referencia circular bloqueada: un Producto Terminado no puede contenerse a sí mismo como insumo."
                )
            visitados = set()
            cola = [self.insumo_id]
            while cola:
                actual = cola.pop(0)
                if actual in visitados:
                    continue
                visitados.add(actual)
                hijos = list(
                    DespieceBOM.objects.filter(producto_terminado_id=actual).values_list("insumo_id", flat=True)
                )
                if self.producto_terminado_id in hijos:
                    raise ValidationError(
                        "Referencia circular indirecta detectada en el despiece técnico."
                    )
                cola.extend(hijos)

    def __str__(self) -> str:
        return f"{self.producto_terminado.codigo_nuevo} <- {self.insumo.codigo_nuevo} ({self.cantidad_unitaria})"


class MovimientoInventario(TimeStampedModel):
    """Kardex append-only e idempotente. Saldo = SUM(entradas) - SUM(salidas)."""

    class TipoMovimiento(models.TextChoices):
        INVENTARIO_INICIAL = "INVENTARIO_INICIAL", "Inventario Inicial"
        ENTRADA_COMPRA = "ENTRADA_COMPRA", "Entrada por Compra"
        ENTRADA_FABRICACION = "ENTRADA_FABRICACION", "Entrada por Fabricación"
        SALIDA_FABRICACION = "SALIDA_FABRICACION", "Salida a Fabricación"
        SALIDA_TERCERO = "SALIDA_TERCERO", "Salida a Proceso Externo"
        REINGRESO_TERCERO = "REINGRESO_TERCERO", "Reingreso de Proceso Externo"
        SALIDA_DESPACHO = "SALIDA_DESPACHO", "Salida por Despacho a Cliente"
        DEVOLUCION_CAMPO = "DEVOLUCION_CAMPO", "Devolución desde Campo"
        AJUSTE_CONTEO_ENTRADA = "AJUSTE_CONTEO_ENTRADA", "Ajuste Conteo Físico (+)"
        AJUSTE_CONTEO_SALIDA = "AJUSTE_CONTEO_SALIDA", "Ajuste Conteo Físico (-)"
        CONSUMO_REPROCESO = "CONSUMO_REPROCESO", "Consumo Material por Reproceso"

    numero_documento = models.CharField(max_length=50, db_index=True)
    fecha_movimiento = models.DateField(db_index=True)
    material = models.ForeignKey(
        CatalogoMaterial, on_delete=models.PROTECT, related_name="movimientos"
    )
    tipo_movimiento = models.CharField(
        max_length=30, choices=TipoMovimiento.choices, db_index=True
    )
    cantidad_entrada = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        default=Decimal("0.0000"),
        validators=[MinValueValidator(Decimal("0.0000"))],
    )
    cantidad_salida = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        default=Decimal("0.0000"),
        validators=[MinValueValidator(Decimal("0.0000"))],
    )
    costo_unitario = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    orden = models.ForeignKey(
        OrdenProduccion,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="movimientos_inventario",
    )
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="movimientos_kardex"
    )
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["-fecha_movimiento", "-id"]
        verbose_name = "Movimiento de Inventario (Kardex)"
        verbose_name_plural = "Movimientos de Inventario (Kardex)"
        constraints = [
            models.UniqueConstraint(
                fields=["numero_documento", "material", "tipo_movimiento"],
                name="uq_kardex_idempotente",
            ),
            models.CheckConstraint(
                condition=(
                    (Q(cantidad_entrada__gt=Decimal("0")) & Q(cantidad_salida=Decimal("0")))
                    | (Q(cantidad_salida__gt=Decimal("0")) & Q(cantidad_entrada=Decimal("0")))
                ),
                name="ck_kardex_xor_entrada_salida",
            ),
        ]
        indexes = [models.Index(fields=["material", "fecha_movimiento"])]

    def __str__(self) -> str:
        return f"{self.numero_documento} | {self.material.codigo_nuevo} ({self.tipo_movimiento})"


class AjusteConteoFisico(TimeStampedModel):
    """Acta de conteo físico que genera movimiento de ajuste sin borrar historial."""

    codigo_acta = models.CharField(max_length=35, unique=True)
    fecha_conteo = models.DateField()
    material = models.ForeignKey(
        CatalogoMaterial, on_delete=models.PROTECT, related_name="conteos_fisicos"
    )
    saldo_sistema_previo = models.DecimalField(max_digits=12, decimal_places=4)
    cantidad_fisica_contada = models.DecimalField(
        max_digits=12, decimal_places=4, validators=[MinValueValidator(Decimal("0.0000"))]
    )
    diferencia_aplicada = models.DecimalField(max_digits=12, decimal_places=4)
    motivo = models.TextField()
    movimiento_generado = models.OneToOneField(
        MovimientoInventario,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="acta_conteo",
    )
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="conteos_registrados"
    )

    class Meta:
        ordering = ["-fecha_conteo", "-id"]
        verbose_name = "Ajuste por Conteo Físico"
        verbose_name_plural = "Ajustes por Conteo Físico"

    def __str__(self) -> str:
        return f"{self.codigo_acta} | {self.material.codigo_nuevo} (Dif: {self.diferencia_aplicada})"


# ==============================================================================
# 3. MÓDULO DE DESPACHOS, NOVEDADES, TRASLADOS Y FLETES COMPARTIDOS
# ==============================================================================


class RemisionDespacho(TimeStampedModel):
    class Estado(models.TextChoices):
        ALISTAMIENTO = "ALISTAMIENTO", "En Alistamiento"
        DESPACHO_PARCIAL = "DESPACHO_PARCIAL", "Despacho Parcial"
        DESPACHADA = "DESPACHADA", "Despachada en Tránsito"
        ENTREGADA_CONFORME = "ENTREGADA_CONFORME", "Entregada Conforme"
        ANULADA = "ANULADA", "Anulada"

    numero_remision = models.CharField(max_length=30, unique=True, db_index=True)
    orden = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="remisiones"
    )
    destino = models.ForeignKey(
        UbicacionDestino, on_delete=models.PROTECT, related_name="remisiones"
    )
    fecha_despacho = models.DateField()
    estado = models.CharField(
        max_length=20, choices=Estado.choices, default=Estado.ALISTAMIENTO, db_index=True
    )
    firmado_supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="remisiones_firmadas",
    )
    fecha_firma_supervisor = models.DateTimeField(null=True, blank=True)
    recibido_por_nombre = models.CharField(max_length=120, blank=True)
    recibido_por_identificacion = models.CharField(max_length=40, blank=True)
    fecha_entrega_campo = models.DateTimeField(null=True, blank=True)
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["-fecha_despacho", "-numero_remision"]
        verbose_name = "Remisión de Despacho"
        verbose_name_plural = "Remisiones de Despacho"

    def clean(self) -> None:
        if self.estado == self.Estado.ENTREGADA_CONFORME:
            if not self.firmado_supervisor_id or not self.recibido_por_nombre.strip():
                raise ValidationError(
                    "El cierre como ENTREGADA_CONFORME exige firma del supervisor y recepción en campo."
                )
            if self.pk and self.novedades.exclude(estado=NovedadDespacho.Estado.RESUELTA).exists():
                raise ValidationError(
                    "Existen novedades/faltantes abiertos; la remisión debe permanecer en DESPACHO_PARCIAL."
                )

    def __str__(self) -> str:
        return f"{self.numero_remision} ({self.orden.codigo_op} - {self.get_estado_display()})"


class DetalleRemisionDespacho(models.Model):
    remision = models.ForeignKey(
        RemisionDespacho, on_delete=models.CASCADE, related_name="detalles"
    )
    material = models.ForeignKey(CatalogoMaterial, on_delete=models.PROTECT)
    cantidad_solicitada = models.DecimalField(max_digits=10, decimal_places=2)
    cantidad_despachada = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.00"))]
    )
    observacion_linea = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = "Detalle de Remisión"
        verbose_name_plural = "Detalles de Remisión"
        constraints = [
            models.UniqueConstraint(fields=["remision", "material"], name="uq_remision_material"),
        ]


class NovedadDespacho(TimeStampedModel):
    """Faltantes, sobrantes y novedades de última hora antes o durante la salida."""

    class Tipo(models.TextChoices):
        FALTANTE_MP = "FALTANTE_MP", "Faltante por Materia Prima"
        NOVEDAD_ULTIMA_HORA = "NOVEDAD_ULTIMA_HORA", "Novedad de Última Hora Pre-Salida"
        SOBRANTE_CAMPO = "SOBRANTE_CAMPO", "Sobrante / Devolución"
        TORNILLERIA_INCOMPLETA = "TORNILLERIA_INCOMPLETA", "Tornillería Faltante"

    class Prioridad(models.TextChoices):
        ALTA = "ALTA", "Alta"
        MEDIA = "MEDIA", "Media"
        BAJA = "BAJA", "Baja"

    class Estado(models.TextChoices):
        ABIERTA = "ABIERTA", "Abierta / Pendiente Reposición"
        EN_GESTION = "EN_GESTION", "En Fabricación / Gestión"
        RESUELTA = "RESUELTA", "Resuelta"

    orden = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="novedades_despacho"
    )
    remision = models.ForeignKey(
        RemisionDespacho, on_delete=models.PROTECT, related_name="novedades"
    )
    material = models.ForeignKey(CatalogoMaterial, on_delete=models.PROTECT)
    tipo_novedad = models.CharField(max_length=25, choices=Tipo.choices, db_index=True)
    cantidad_afectada = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.00"))]
    )
    prioridad = models.CharField(max_length=10, choices=Prioridad.choices, default=Prioridad.ALTA)
    estado = models.CharField(
        max_length=15, choices=Estado.choices, default=Estado.ABIERTA, db_index=True
    )
    area_responsable = models.CharField(
        max_length=20,
        choices=[("ALMACEN", "Almacén"), ("PRODUCCION", "Producción"), ("AMBOS", "Almacén y Producción")],
        default="AMBOS",
    )
    descripcion = models.TextField()
    reportado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    fecha_resolucion = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-creado_en"]
        verbose_name = "Novedad de Despacho"
        verbose_name_plural = "Novedades de Despacho"


class TrasladoOrden(TimeStampedModel):
    """
    Reclasificación y traslado de costos, materia prima, retales, piezas o conjuntos entre órdenes (-origen / +destino).
    NO genera salida adicional en MovimientoInventario (efecto físico neto en bodega = 0).
    """

    class TipoCosto(models.TextChoices):
        PIEZAS = "PIEZAS", "Piezas / Material"
        SERVICIO_EXTERNO = "SERVICIO_EXTERNO", "Servicio Externo (Zincado/Galvanizado)"

    class CategoriaTraslado(models.TextChoices):
        CONTABLE_REMISION = "CONTABLE_REMISION", "Reclasificación desde Remisión"
        MATERIA_PRIMA = "MATERIA_PRIMA", "Materia Prima Asignada"
        RETAL = "RETAL", "Retal Aprovechable"
        PIEZA_PENDIENTE = "PIEZA_PENDIENTE", "Pieza Pendiente de Fabricar"
        PIEZA_FABRICADA = "PIEZA_FABRICADA", "Pieza Ya Fabricada"
        CONJUNTO = "CONJUNTO", "Conjunto Explotado"

    fecha_traslado = models.DateField()
    remision_origen = models.ForeignKey(
        RemisionDespacho,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="traslados_generados",
    )
    orden_origen = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="traslados_salientes"
    )
    orden_destino = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="traslados_entrantes"
    )
    material = models.ForeignKey(
        CatalogoMaterial, on_delete=models.PROTECT, null=True, blank=True
    )
    tipo_costo = models.CharField(max_length=20, choices=TipoCosto.choices, default=TipoCosto.PIEZAS)
    categoria_traslado = models.CharField(
        max_length=25,
        choices=CategoriaTraslado.choices,
        default=CategoriaTraslado.CONTABLE_REMISION,
        db_index=True,
    )
    item_origen = models.ForeignKey(
        ItemOrdenProduccion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="traslados_como_origen",
    )
    item_destino = models.ForeignKey(
        ItemOrdenProduccion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="traslados_como_destino",
    )
    retal = models.ForeignKey(
        "RetalMaterial",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="traslados",
    )
    conjunto_origen = models.ForeignKey(
        "Conjunto",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="traslados_conjunto",
    )
    descripcion = models.CharField(max_length=200)
    cantidad = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    cantidad_fabricada_trasladada = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    costo_unitario = models.DecimalField(
        max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.00"))]
    )
    costo_total = models.DecimalField(
        max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    afecta_items_orden = models.BooleanField(
        default=False,
        help_text="True cuando el traslado ya movió ítems/retales y no debe volver a sumarse/restarse en rentabilidad.",
    )
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["-fecha_traslado", "-id"]
        verbose_name = "Traslado entre Órdenes"
        verbose_name_plural = "Traslados entre Órdenes"
        constraints = [
            models.CheckConstraint(
                condition=~Q(orden_origen=F("orden_destino")),
                name="ck_traslado_ordenes_distintas",
            ),
            models.CheckConstraint(
                condition=Q(cantidad__gt=Decimal("0"), costo_total__gt=Decimal("0")),
                name="ck_traslado_positivos",
            ),
        ]

    def save(self, *args, **kwargs) -> None:
        if not (self.categoria_traslado == self.CategoriaTraslado.RETAL and self.costo_total and self.costo_total > Decimal("0.00")):
            self.costo_total = (self.cantidad * self.costo_unitario).quantize(Decimal("0.01"))
        super().save(*args, **kwargs)


class ViajeFlete(TimeStampedModel):
    """Viaje de transporte contratado por ruta (sin gestión de vehículos en renting)."""

    class TipoProrrateo(models.TextChoices):
        MONTO_PESOS = "PESOS", "Prorrateo Manual en Pesos"
        PORCENTAJE = "PORCENTAJE", "Prorrateo Manual en Porcentaje"

    fecha_viaje = models.DateField(db_index=True)
    ruta_descripcion = models.CharField(max_length=200)
    transportista_nombre = models.CharField(max_length=120)
    incluye_ayudante = models.BooleanField(default=False)
    valor_total_viaje = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    tipo_prorrateo = models.CharField(
        max_length=15, choices=TipoProrrateo.choices, default=TipoProrrateo.MONTO_PESOS
    )
    es_urgencia_facturable_cliente = models.BooleanField(
        default=False,
        help_text="Marcar si el cliente autorizó cobro adicional por urgencia fuera del tope ofertado.",
    )
    documento_soporte = models.CharField(max_length=60, blank=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        ordering = ["-fecha_viaje", "-id"]
        verbose_name = "Viaje / Flete Compartido"
        verbose_name_plural = "Viajes / Fletes Compartidos"

    def __str__(self) -> str:
        return f"{self.fecha_viaje} | {self.ruta_descripcion} (${self.valor_total_viaje:,.0f})"


class ProrrateoFlete(models.Model):
    viaje = models.ForeignKey(
        ViajeFlete, on_delete=models.CASCADE, related_name="prorrateos"
    )
    orden = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="prorrateos_flete"
    )
    destino = models.ForeignKey(UbicacionDestino, on_delete=models.PROTECT)
    porcentaje_asignado = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00")), MaxValueValidator(Decimal("100.00"))],
    )
    monto_asignado = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.00"))]
    )

    class Meta:
        verbose_name = "Prorrateo de Flete"
        verbose_name_plural = "Prorrateos de Flete"
        constraints = [
            models.UniqueConstraint(fields=["viaje", "orden"], name="uq_viaje_orden"),
        ]


# ==============================================================================
# 4. MÓDULO DE PLANTA, TERCEROS, CUSTODIA DE HERRAMIENTAS Y CONTRATISTAS
# ==============================================================================


class Operario(TimeStampedModel):
    codigo_operario = models.CharField(max_length=20, unique=True)
    nombre_completo = models.CharField(max_length=140, unique=True)
    cargo = models.CharField(max_length=80, default="Operario Metalmecánico")
    tarifa_hora_prestacional = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.00"))]
    )
    activo = models.BooleanField(default=True)

    class Meta:
        ordering = ["nombre_completo"]
        verbose_name = "Operario"
        verbose_name_plural = "Operarios"

    def __str__(self) -> str:
        return f"{self.codigo_operario} - {self.nombre_completo}"


class Maquina(TimeStampedModel):
    class EstadoOperativo(models.TextChoices):
        OPERATIVA = "OPERATIVA", "Operativa"
        EN_MANTENIMIENTO = "EN_MANTENIMIENTO", "En Mantenimiento"
        INACTIVA = "INACTIVA", "Inactiva"
        DADA_DE_BAJA = "DADA_DE_BAJA", "Dada de Baja"

    codigo_maquina = models.CharField(max_length=20, unique=True, db_index=True)
    nombre = models.CharField(max_length=120)
    area_proceso = models.CharField(max_length=80)
    marca_modelo = models.CharField(max_length=120, blank=True)
    numero_serie = models.CharField(max_length=80, blank=True)
    fecha_adquisicion = models.DateField(null=True, blank=True)
    costo_hora_maquina = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    estado_operativo = models.CharField(
        max_length=20,
        choices=EstadoOperativo.choices,
        default=EstadoOperativo.OPERATIVA,
        db_index=True,
    )

    class Meta:
        ordering = ["codigo_maquina"]
        verbose_name = "Máquina"
        verbose_name_plural = "Máquinas"

    def __str__(self) -> str:
        return f"{self.codigo_maquina} - {self.nombre}"


class AsignacionPlanta(TimeStampedModel):
    class Complejidad(models.TextChoices):
        ALTA = "ALTA", "Alta (Prioridad Superior)"
        MEDIA = "MEDIA", "Media"
        BAJA = "BAJA", "Baja (Menor Prioridad)"

    class EstadoTarea(models.TextChoices):
        PROGRAMADA = "PROGRAMADA", "Programada"
        EN_EJECUCION = "EN_EJECUCION", "En Ejecución"
        PAUSADA = "PAUSADA", "Pausada"
        TERMINADA = "TERMINADA", "Terminada"

    orden = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="asignaciones_planta"
    )
    item_orden = models.ForeignKey(
        ItemOrdenProduccion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="asignaciones",
        help_text="Ítem específico del BOM de la orden (opcional).",
    )
    operario = models.ForeignKey(Operario, on_delete=models.PROTECT, related_name="asignaciones")
    maquina = models.ForeignKey(Maquina, on_delete=models.PROTECT, related_name="asignaciones")
    fecha_trabajo = models.DateField(db_index=True)
    complejidad = models.CharField(max_length=10, choices=Complejidad.choices, default=Complejidad.MEDIA)
    actividad = models.CharField(max_length=180)
    horas_invertidas = models.DecimalField(
        max_digits=6, decimal_places=2, validators=[MinValueValidator(Decimal("0.25"))]
    )
    cantidad_producida = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    costo_total_asignacion = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    estado_tarea = models.CharField(
        max_length=15, choices=EstadoTarea.choices, default=EstadoTarea.PROGRAMADA, db_index=True
    )

    class Meta:
        ordering = ["-fecha_trabajo", "-id"]
        verbose_name = "Asignación de Planta"
        verbose_name_plural = "Asignaciones de Planta"

    def clean(self) -> None:
        if self.maquina_id and self.maquina.estado_operativo != Maquina.EstadoOperativo.OPERATIVA:
            raise ValidationError("No se puede asignar trabajo a una máquina fuera de estado OPERATIVA.")
        if self.item_orden_id and self.orden_id and self.item_orden.orden_id != self.orden_id:
            raise ValidationError("El ítem del BOM seleccionado no pertenece a la Orden de Producción indicada.")

    def save(self, *args, **kwargs) -> None:
        tarifa = self.operario.tarifa_hora_prestacional + self.maquina.costo_hora_maquina
        self.costo_total_asignacion = (self.horas_invertidas * tarifa).quantize(Decimal("0.01"))
        super().save(*args, **kwargs)


class ServicioExternoOrden(TimeStampedModel):
    """Control de envíos a terceros (zincado, galvanizado, temple) imputados a la orden."""

    class TipoProceso(models.TextChoices):
        ZINCADO = "ZINCADO", "Zincado"
        GALVANIZADO = "GALVANIZADO", "Galvanizado en Caliente"
        TEMPLE = "TEMPLE", "Temple / Tratamiento Térmico"

    orden = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="servicios_externos"
    )
    numero_remision_tercero = models.CharField(max_length=35, unique=True)
    proveedor_servicio = models.CharField(max_length=140)
    tipo_proceso = models.CharField(max_length=20, choices=TipoProceso.choices)
    fecha_envio = models.DateField()
    fecha_retorno = models.DateField(null=True, blank=True)
    peso_total_kg = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    costo_total = models.DecimalField(
        max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.00"))]
    )
    estado = models.CharField(
        max_length=20,
        choices=[("EN_TERCERO", "En Proceso Externo"), ("REINGRESADO", "Reingresado a Planta")],
        default="EN_TERCERO",
    )

    class Meta:
        ordering = ["-fecha_envio", "-id"]
        verbose_name = "Servicio Externo"
        verbose_name_plural = "Servicios Externos"


class Contratista(TimeStampedModel):
    codigo = models.CharField(max_length=20, unique=True)
    nombre_razon_social = models.CharField(max_length=140, unique=True)
    identificacion_fiscal = models.CharField(max_length=30, unique=True)
    especialidad = models.CharField(max_length=80, default="Montaje en Campo")
    telefono = models.CharField(max_length=40, blank=True)
    activo = models.BooleanField(default=True)

    class Meta:
        ordering = ["nombre_razon_social"]
        verbose_name = "Contratista"
        verbose_name_plural = "Contratistas"

    def __str__(self) -> str:
        return f"{self.codigo} - {self.nombre_razon_social}"


class HerramientaCustodia(TimeStampedModel):
    """Herramientas retornables separadas 100 % del Kardex de consumo."""

    class Estado(models.TextChoices):
        DISPONIBLE = "DISPONIBLE", "Disponible en Almacén"
        ASIGNADA_PLANTA = "ASIGNADA_PLANTA", "Asignada en Planta"
        EN_POSESION_CONTRATISTA = "EN_POSESION_CONTRATISTA", "En Posesión de Contratista"
        EN_REVISION = "EN_REVISION", "En Revisión / Calibración"
        EXTRAVIADA = "EXTRAVIADA", "Extraviada"
        DADA_DE_BAJA = "DADA_DE_BAJA", "Dada de Baja"

    codigo_activo = models.CharField(max_length=30, unique=True, db_index=True)
    descripcion = models.CharField(max_length=160)
    marca_serie = models.CharField(max_length=120, blank=True)
    valor_reposicion = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    estado = models.CharField(
        max_length=25, choices=Estado.choices, default=Estado.DISPONIBLE, db_index=True
    )
    operario_custodio = models.ForeignKey(
        Operario, on_delete=models.SET_NULL, null=True, blank=True, related_name="herramientas_a_cargo"
    )
    contratista_custodio = models.ForeignKey(
        Contratista, on_delete=models.SET_NULL, null=True, blank=True, related_name="herramientas_a_cargo"
    )
    motivo_baja_o_extravio = models.TextField(blank=True)
    fecha_baja_o_extravio = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["codigo_activo"]
        verbose_name = "Herramienta en Custodia"
        verbose_name_plural = "Herramientas en Custodia"
        constraints = [
            models.CheckConstraint(
                condition=~(Q(operario_custodio__isnull=False) & Q(contratista_custodio__isnull=False)),
                name="ck_herramienta_un_solo_custodio",
            ),
        ]

    def clean(self) -> None:
        if self.estado in (self.Estado.EXTRAVIADA, self.Estado.DADA_DE_BAJA):
            if not self.motivo_baja_o_extravio.strip():
                raise ValidationError(
                    "Debe registrar motivo obligatorio para dar de baja o marcar como extraviada."
                )

    def __str__(self) -> str:
        return f"{self.codigo_activo} - {self.descripcion} [{self.get_estado_display()}]"


class MovimientoHerramientaCustodia(TimeStampedModel):
    herramienta = models.ForeignKey(
        HerramientaCustodia, on_delete=models.PROTECT, related_name="historial_movimientos"
    )
    tipo_evento = models.CharField(
        max_length=30,
        choices=[
            ("ALTA", "Alta de Activo"),
            ("ENTREGA_PLANTA", "Entrega a Operario"),
            ("DEVOLUCION_PLANTA", "Devolución de Operario"),
            ("PRESTAMO_CONTRATISTA", "Préstamo a Contratista"),
            ("DEVOLUCION_CONTRATISTA", "Devolución de Contratista"),
            ("REVISION", "Envío a Revisión"),
            ("EXTRAVIO", "Reporte de Extravío"),
            ("BAJA", "Baja Definitiva"),
        ],
    )
    responsable_nombre = models.CharField(max_length=140, blank=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    observacion = models.TextField(blank=True)

    class Meta:
        ordering = ["-creado_en"]
        verbose_name = "Movimiento de Herramienta"
        verbose_name_plural = "Movimientos de Herramientas"


class RemisionHerramientaContratista(TimeStampedModel):
    """Préstamo temporal a contratistas en campo ligado a una orden."""

    class Estado(models.TextChoices):
        EN_POSESION_CONTRATISTA = "EN_POSESION_CONTRATISTA", "En Posesión de Contratista"
        DEVOLUCION_PARCIAL = "DEVOLUCION_PARCIAL", "Devolución Parcial"
        CERRADA_DEVUELTA = "CERRADA_DEVUELTA", "Cerrada con Acta de Devolución"
        CERRADA_CON_REPOSICION = "CERRADA_CON_REPOSICION", "Cerrada con Reposición / Descuento"

    numero_remision = models.CharField(max_length=35, unique=True)
    contratista = models.ForeignKey(
        Contratista, on_delete=models.PROTECT, related_name="remisiones_herramienta"
    )
    orden = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="remisiones_contratistas"
    )
    fecha_entrega = models.DateField()
    fecha_limite_devolucion = models.DateField()
    estado = models.CharField(
        max_length=25, choices=Estado.choices, default=Estado.EN_POSESION_CONTRATISTA, db_index=True
    )
    numero_acta_cierre = models.CharField(max_length=50, blank=True)
    fecha_cierre = models.DateField(null=True, blank=True)
    autorizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        ordering = ["-fecha_entrega", "-id"]
        verbose_name = "Remisión de Herramienta a Contratista"
        verbose_name_plural = "Remisiones de Herramientas a Contratistas"

    def clean(self) -> None:
        if self.estado in (self.Estado.CERRADA_DEVUELTA, self.Estado.CERRADA_CON_REPOSICION):
            if not self.numero_acta_cierre.strip():
                raise ValidationError(
                    "Se requiere número de acta de devolución o reposición para cerrar responsabilidad."
                )
            if self.pk and self.detalles.filter(estado_item="EN_POSESION_CONTRATISTA").exists():
                raise ValidationError(
                    "No se puede cerrar la remisión mientras existan herramientas en estado EN_POSESION_CONTRATISTA."
                )

    def __str__(self) -> str:
        return f"{self.numero_remision} | {self.contratista.nombre_razon_social} ({self.orden.codigo_op})"


class DetalleRemisionContratista(models.Model):
    remision = models.ForeignKey(
        RemisionHerramientaContratista, on_delete=models.CASCADE, related_name="detalles"
    )
    herramienta = models.ForeignKey(HerramientaCustodia, on_delete=models.PROTECT)
    estado_item = models.CharField(
        max_length=25,
        choices=[
            ("EN_POSESION_CONTRATISTA", "En Posesión de Contratista"),
            ("DEVUELTA_CONFORME", "Devuelta Conforme"),
            ("REPUESTA_FISICA", "Repuesta Físicamente"),
            ("COBRADA_REPOSICION", "Cobrada / Descontada"),
        ],
        default="EN_POSESION_CONTRATISTA",
    )
    valor_reposicion_aplicado = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal("0.00")
    )
    observacion = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = "Herramienta Prestada a Contratista"
        verbose_name_plural = "Herramientas Prestadas a Contratistas"
        constraints = [
            models.UniqueConstraint(
                fields=["remision", "herramienta"], name="uq_remision_contr_herramienta"
            ),
        ]


class CostoMontajeContratista(TimeStampedModel):
    """Mano de obra de contratistas en montaje en campo, sumada automáticamente a la orden."""

    orden = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="costos_montaje"
    )
    contratista = models.ForeignKey(Contratista, on_delete=models.PROTECT)
    fecha_actividad = models.DateField()
    concepto = models.CharField(max_length=180)
    costo_mano_obra = models.DecimalField(
        max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    documento_soporte = models.CharField(max_length=60, blank=True)
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        ordering = ["-fecha_actividad", "-id"]
        verbose_name = "Costo de Montaje (Contratista)"
        verbose_name_plural = "Costos de Montaje (Contratistas)"


class ReclamoNoCalidad(TimeStampedModel):
    """Reclamos de piezas mal hechas / reprocesos, sumados al costo real de la orden."""

    orden = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="reclamos_no_calidad"
    )
    pieza = models.ForeignKey(
        CatalogoMaterial, on_delete=models.PROTECT, null=True, blank=True
    )
    contratista_reporta = models.ForeignKey(
        Contratista, on_delete=models.SET_NULL, null=True, blank=True
    )
    fecha_reclamo = models.DateField()
    descripcion_defecto = models.TextField()
    requiere_material_extra = models.BooleanField(default=False)
    autorizado_material_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reprocesos_autorizados",
    )
    movimiento_material_extra = models.OneToOneField(
        MovimientoInventario,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reclamo_reproceso",
    )
    costo_material_adicional = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    costo_mano_obra_reproceso = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    costo_total_reproceso = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    estado = models.CharField(
        max_length=15,
        choices=[("ABIERTO", "Abierto"), ("EN_REPROCESO", "En Reproceso"), ("CERRADO", "Cerrado")],
        default="ABIERTO",
        db_index=True,
    )

    class Meta:
        ordering = ["-fecha_reclamo", "-id"]
        verbose_name = "Reclamo de No Calidad / Reproceso"
        verbose_name_plural = "Reclamos de No Calidad / Reprocesos"

    def clean(self) -> None:
        if self.requiere_material_extra and not self.autorizado_material_por_id:
            raise ValidationError(
                "El uso de material adicional por reproceso exige autorización explícita de Gerencia o Administrador."
            )

    def save(self, *args, **kwargs) -> None:
        self.costo_total_reproceso = (
            self.costo_material_adicional + self.costo_mano_obra_reproceso
        ).quantize(Decimal("0.01"))
        super().save(*args, **kwargs)


# ==============================================================================
# 5. MÓDULO DE MANTENIMIENTO Y HOJA DE VIDA DE MAQUINARIA
# ==============================================================================


class OrdenMantenimiento(TimeStampedModel):
    """Intervenciones preventivas y correctivas que alimentan la Hoja de Vida por máquina."""

    class Tipo(models.TextChoices):
        PREVENTIVO = "PREVENTIVO", "Preventivo"
        CORRECTIVO = "CORRECTIVO", "Correctivo"

    class Estado(models.TextChoices):
        PROGRAMADO = "PROGRAMADO", "Programado"
        EN_EJECUCION = "EN_EJECUCION", "En Ejecución"
        COMPLETADO = "COMPLETADO", "Completado"
        CANCELADO = "CANCELADO", "Cancelado"

    codigo_ot = models.CharField(max_length=30, unique=True, db_index=True)
    maquina = models.ForeignKey(
        Maquina, on_delete=models.PROTECT, related_name="ordenes_mantenimiento"
    )
    tipo = models.CharField(max_length=15, choices=Tipo.choices, db_index=True)
    fecha_programada = models.DateField(db_index=True)
    fecha_ejecucion = models.DateField(null=True, blank=True)
    descripcion_trabajos = models.TextField()
    repuestos_utilizados = models.TextField(blank=True)
    costo_intervencion = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    responsable_tecnico = models.CharField(max_length=120)
    horas_parada = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    estado = models.CharField(
        max_length=15, choices=Estado.choices, default=Estado.PROGRAMADO, db_index=True
    )
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        ordering = ["-fecha_programada", "-id"]
        verbose_name = "Orden de Mantenimiento"
        verbose_name_plural = "Órdenes de Mantenimiento"
        indexes = [models.Index(fields=["maquina", "estado", "fecha_programada"])]

    def __str__(self) -> str:
        return f"{self.codigo_ot} | {self.maquina.codigo_maquina} ({self.get_tipo_display()})"


class Conjunto(TimeStampedModel):
    """Plantilla virtual (Kit) para explosión de materiales. No mueve Kardex por sí sola."""

    codigo = models.CharField(max_length=30, unique=True, db_index=True)
    nombre = models.CharField(max_length=200, unique=True)
    descripcion = models.TextField(blank=True)
    activo = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["codigo"]
        verbose_name = "Conjunto (Kit / Plantilla BOM)"
        verbose_name_plural = "Conjuntos (Kits / Plantillas BOM)"

    def __str__(self) -> str:
        return f"{self.codigo} - {self.nombre}"


class ComponenteConjunto(TimeStampedModel):
    """Componente real del catálogo perteneciente a una plantilla de Conjunto."""

    conjunto = models.ForeignKey(
        Conjunto,
        on_delete=models.CASCADE,
        related_name="componentes",
    )
    material = models.ForeignKey(
        CatalogoMaterial,
        on_delete=models.PROTECT,
        related_name="en_conjuntos",
    )
    cantidad_base = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        validators=[MinValueValidator(Decimal("0.0001"))],
        help_text="Cantidad por cada 1 unidad del conjunto.",
    )
    cantidad_fija = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        default=Decimal("0.0000"),
        validators=[MinValueValidator(Decimal("0.0000"))],
        help_text="Cantidad fija adicional al explotar (ej. +1 torre de cierre). Dejar en 0 si es lineal.",
    )
    observaciones = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["conjunto__codigo", "material__codigo_nuevo"]
        verbose_name = "Componente de Conjunto"
        verbose_name_plural = "Componentes de Conjunto"
        constraints = [
            models.UniqueConstraint(
                fields=["conjunto", "material"],
                name="uq_conjunto_material",
            ),
        ]

    def __str__(self) -> str:
        fijo = f" + {self.cantidad_fija} fijo" if self.cantidad_fija > 0 else ""
        return f"{self.conjunto.codigo} -> {self.material.codigo_nuevo} ({self.cantidad_base}{fijo})"


class HistorialCambioItemOrden(TimeStampedModel):
    """Bitácora append-only de modificaciones sobre el BOM de una Orden de Producción activa."""

    class TipoCambio(models.TextChoices):
        AGREGADO = "AGREGADO", "Ítem Agregado"
        EXPLOSION_CONJUNTO = "EXPLOSION_CONJUNTO", "Explosión de Conjunto"
        CANTIDAD_AJUSTADA = "CANTIDAD_AJUSTADA", "Cantidad Ofertada Ajustada"
        ELIMINADO = "ELIMINADO", "Ítem Eliminado"

    orden = models.ForeignKey(
        OrdenProduccion,
        on_delete=models.PROTECT,
        related_name="historial_cambios_bom",
    )
    item = models.ForeignKey(
        ItemOrdenProduccion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="historial_cambios",
    )
    producto = models.ForeignKey(
        CatalogoMaterial,
        on_delete=models.PROTECT,
        related_name="historial_cambios_op",
    )
    conjunto_origen = models.ForeignKey(
        Conjunto,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="explosiones_registradas",
    )
    tipo_cambio = models.CharField(
        max_length=25, choices=TipoCambio.choices, db_index=True
    )
    cantidad_anterior = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    cantidad_nueva = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    motivo = models.CharField(max_length=250)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="cambios_bom_registrados",
    )

    class Meta:
        ordering = ["-creado_en", "-id"]
        verbose_name = "Historial de Cambio en BOM de Orden"
        verbose_name_plural = "Historial de Cambios en BOM de Órdenes"
        indexes = [models.Index(fields=["orden", "creado_en"])]

    def __str__(self) -> str:
        return (
            f"{self.orden.codigo_op} | {self.producto.codigo_nuevo} "
            f"({self.get_tipo_cambio_display()}: {self.cantidad_anterior} -> {self.cantidad_nueva})"
        )


class ReporteProduccionItem(TimeStampedModel):
    """Reporte append-only de unidades terminadas contra la oferta de un ítem de OP."""

    item_orden = models.ForeignKey(
        ItemOrdenProduccion,
        on_delete=models.PROTECT,
        related_name="reportes_produccion",
    )
    asignacion_planta = models.ForeignKey(
        AsignacionPlanta,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reportes_item",
    )
    fecha_reporte = models.DateField(db_index=True)
    cantidad_reportada = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    es_sobreproduccion_confirmada = models.BooleanField(default=False)
    justificacion_sobreproduccion = models.CharField(max_length=250, blank=True)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="reportes_produccion_registrados",
    )
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["-fecha_reporte", "-id"]
        verbose_name = "Reporte de Producción por Ítem"
        verbose_name_plural = "Reportes de Producción por Ítem"
        constraints = [
            models.CheckConstraint(
                condition=Q(cantidad_reportada__gt=Decimal("0.00")),
                name="ck_reporte_prod_cant_positiva",
            ),
        ]
        indexes = [models.Index(fields=["item_orden", "fecha_reporte"])]

    def clean(self) -> None:
        if self.es_sobreproduccion_confirmada and not self.justificacion_sobreproduccion.strip():
            raise ValidationError(
                "Debe indicar una justificación explícita cuando se confirma sobreproducción."
            )
        if self.asignacion_planta_id and self.item_orden_id:
            if self.asignacion_planta.orden_id != self.item_orden.orden_id:
                raise ValidationError(
                    "La asignación de planta seleccionada no corresponde a la misma Orden de Producción."
                )

    def __str__(self) -> str:
        return (
            f"{self.item_orden.orden.codigo_op} | {self.item_orden.producto.codigo_nuevo} "
            f"+{self.cantidad_reportada} ({self.fecha_reporte})"
        )


class RetalMaterial(TimeStampedModel):
    """Sobrante aprovechable generado en cortes de materia prima con costo proporcional."""

    class Estado(models.TextChoices):
        DISPONIBLE = "DISPONIBLE", "Disponible"
        ASIGNADO = "ASIGNADO", "Asignado / Usado"
        MERMA_CHATARRA = "MERMA_CHATARRA", "Merma / Chatarra"

    codigo_retal = models.CharField(max_length=40, unique=True, db_index=True)
    material = models.ForeignKey(
        CatalogoMaterial, on_delete=models.PROTECT, related_name="retales"
    )
    orden_origen = models.ForeignKey(
        OrdenProduccion, on_delete=models.PROTECT, related_name="retales_generados"
    )
    orden_destino = models.ForeignKey(
        OrdenProduccion,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="retales_consumidos",
    )
    retal_padre = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subretales",
    )
    medida_inicial = models.DecimalField(
        max_digits=10,
        decimal_places=4,
        validators=[MinValueValidator(Decimal("0.0001"))],
    )
    medida_disponible = models.DecimalField(
        max_digits=10,
        decimal_places=4,
        validators=[MinValueValidator(Decimal("0.0000"))],
    )
    unidad_consumo = models.CharField(
        max_length=15,
        choices=CatalogoMaterial.UnidadMedida.choices,
        default=CatalogoMaterial.UnidadMedida.MT,
    )
    costo_proporcional = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Costo proporcional acreditado a la orden origen y transferible a la orden destino.",
    )
    estado = models.CharField(
        max_length=20,
        choices=Estado.choices,
        default=Estado.DISPONIBLE,
        db_index=True,
    )
    ubicacion_bodega = models.CharField(max_length=80, blank=True)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="retales_registrados"
    )
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ["-creado_en", "-id"]
        verbose_name = "Retal Aprovechable"
        verbose_name_plural = "Retales Aprovechables"
        constraints = [
            models.CheckConstraint(
                condition=Q(medida_disponible__gte=Decimal("0.0000")),
                name="ck_retal_medida_gte_0",
            ),
            models.CheckConstraint(
                condition=Q(costo_proporcional__gte=Decimal("0.00")),
                name="ck_retal_costo_gte_0",
            ),
        ]
        indexes = [models.Index(fields=["material", "estado", "medida_disponible"])]

    def __str__(self) -> str:
        return (
            f"{self.codigo_retal} | {self.material.codigo_nuevo} "
            f"({self.medida_disponible} {self.unidad_consumo} - {self.get_estado_display()})"
        )


class DespieceItemOrden(TimeStampedModel):
    """Snapshot inmutable del despiece técnico de un PT al momento de incorporarlo a una OP."""

    item_orden = models.ForeignKey(
        ItemOrdenProduccion,
        on_delete=models.CASCADE,
        related_name="despiece_snapshot",
    )
    insumo = models.ForeignKey(
        CatalogoMaterial,
        on_delete=models.PROTECT,
        related_name="snapshots_bom_orden",
    )
    orden_secuencia = models.PositiveSmallIntegerField(default=10, validators=[MinValueValidator(1)])
    cantidad_unitaria = models.DecimalField(
        max_digits=12, decimal_places=4, validators=[MinValueValidator(Decimal("0.0001"))]
    )
    unidad_consumo = models.CharField(
        max_length=15,
        choices=CatalogoMaterial.UnidadMedida.choices,
        default=CatalogoMaterial.UnidadMedida.UND,
    )
    medida_corte_mm = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"))
    costo_unitario_insumo = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    requiere_proceso_externo = models.CharField(max_length=40, blank=True)
    observacion = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        ordering = ["item_orden_id", "orden_secuencia", "insumo__codigo_nuevo"]
        verbose_name = "Despiece Snapshot de Ítem de OP"
        verbose_name_plural = "Despieces Snapshot de Ítems de OP"
        constraints = [
            models.UniqueConstraint(
                fields=["item_orden", "insumo"], name="uq_snapshot_item_insumo"
            ),
        ]

    @property
    def subtotal_unitario(self) -> Decimal:
        return (self.cantidad_unitaria * self.costo_unitario_insumo).quantize(Decimal("0.01"))

    def __str__(self) -> str:
        return (
            f"{self.item_orden.orden.codigo_op} | {self.item_orden.producto.codigo_nuevo} "
            f"<- {self.insumo.codigo_nuevo} ({self.cantidad_unitaria} {self.unidad_consumo})"
        )
