from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import (
    AjusteConteoFisico,
    AsignacionPlanta,
    AuditLog,
    CatalogoMaterial,
    Cliente,
    Contratista,
    CostoMontajeContratista,
    CotizacionComercial,
    DespieceBOM,
    DespieceItemOrden,
    DetalleRemisionContratista,
    DetalleRemisionDespacho,
    HerramientaCustodia,
    HomologacionCodigo,
    ItemOrdenProduccion,
    Maquina,
    MovimientoHerramientaCustodia,
    MovimientoInventario,
    NovedadDespacho,
    Operario,
    OrdenMantenimiento,
    OrdenProduccion,
    ProrrateoFlete,
    ReclamoNoCalidad,
    RemisionDespacho,
    RemisionHerramientaContratista,
    RetalMaterial,
    ServicioExternoOrden,
    TrasladoOrden,
    UbicacionDestino,
    Usuario,
    ViajeFlete,
)

admin.site.site_header = "ERP / MES Industrial — Administración"
admin.site.site_title = "ERP / MES Industrial"
admin.site.index_title = "Panel de Control Maestro"


@admin.register(Usuario)
class UsuarioAdmin(UserAdmin):
    list_display = ("username", "email", "first_name", "last_name", "rol", "is_active", "is_staff")
    list_filter = ("rol", "is_active", "is_staff")
    fieldsets = UserAdmin.fieldsets + (("Rol Operativo (RBAC)", {"fields": ("rol", "cargo")}),)
    add_fieldsets = UserAdmin.add_fieldsets + (("Rol Operativo (RBAC)", {"fields": ("rol", "cargo")}),)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("fecha_hora", "usuario", "modulo", "accion", "entidad", "objeto_id")
    list_filter = ("modulo", "accion", "entidad")
    search_fields = ("objeto_id", "entidad", "usuario__username")
    readonly_fields = ("fecha_hora", "usuario", "modulo", "accion", "entidad", "objeto_id", "detalle")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ItemOrdenInline(admin.TabularInline):
    model = ItemOrdenProduccion
    extra = 1
    readonly_fields = ("costo_total_linea",)


@admin.register(Cliente)
class ClienteAdmin(admin.ModelAdmin):
    list_display = ("codigo", "razon_social", "identificacion_fiscal", "contacto_principal", "activo")
    search_fields = ("codigo", "razon_social", "identificacion_fiscal")
    list_filter = ("activo",)


@admin.register(UbicacionDestino)
class UbicacionDestinoAdmin(admin.ModelAdmin):
    list_display = ("codigo_ubicacion", "nombre_destino", "cliente", "municipio", "departamento", "distancia_planta_km", "activa")
    list_filter = ("departamento", "activa")
    search_fields = ("codigo_ubicacion", "nombre_destino", "municipio", "cliente__razon_social")


@admin.register(CotizacionComercial)
class CotizacionComercialAdmin(admin.ModelAdmin):
    list_display = ("codigo_cotizacion", "version", "cliente", "destino", "valor_venta_sin_iva", "tope_flete_ofertado", "estado")
    list_filter = ("estado", "fecha_emision")
    search_fields = ("codigo_cotizacion", "numero_orden_servicio", "cliente__razon_social")


@admin.register(OrdenProduccion)
class OrdenProduccionAdmin(admin.ModelAdmin):
    list_display = ("codigo_op", "cliente", "destino", "fecha_compromiso_entrega", "valor_venta_aprobado", "meta_margen_pct", "estado")
    list_filter = ("estado", "fecha_compromiso_entrega")
    search_fields = ("codigo_op", "cliente__razon_social", "destino__nombre_destino")
    inlines = [ItemOrdenInline]


@admin.register(CatalogoMaterial)
class CatalogoMaterialAdmin(admin.ModelAdmin):
    list_display = (
        "codigo_nuevo",
        "descripcion",
        "categoria",
        "unidad_compra",
        "longitud_o_cantidad_comercial",
        "unidad_medida",
        "version_plano",
        "costo_referencia",
        "stock_minimo",
        "activo",
    )
    list_filter = ("categoria", "unidad_compra", "activo")
    search_fields = ("codigo_nuevo", "descripcion", "descripcion_canonica", "version_plano")


@admin.register(HomologacionCodigo)
class HomologacionCodigoAdmin(admin.ModelAdmin):
    list_display = ("codigo_antiguo", "material", "origen_documento")
    search_fields = ("codigo_antiguo", "material__codigo_nuevo", "material__descripcion")


@admin.register(DespieceBOM)
class DespieceBOMAdmin(admin.ModelAdmin):
    list_display = ("producto_terminado", "orden", "insumo", "cantidad_unitaria", "unidad_consumo", "medida_corte_mm", "observacion")
    list_filter = ("producto_terminado",)
    search_fields = ("producto_terminado__codigo_nuevo", "insumo__codigo_nuevo", "observacion")


@admin.register(DespieceItemOrden)
class DespieceItemOrdenAdmin(admin.ModelAdmin):
    list_display = ("item_orden", "orden_secuencia", "insumo", "cantidad_unitaria", "unidad_consumo", "costo_unitario_insumo")
    search_fields = ("item_orden__orden__codigo_op", "item_orden__producto__codigo_nuevo", "insumo__codigo_nuevo")


@admin.register(RetalMaterial)
class RetalMaterialAdmin(admin.ModelAdmin):
    list_display = ("codigo_retal", "material", "orden_origen", "orden_destino", "medida_disponible", "unidad_consumo", "costo_proporcional", "estado")
    list_filter = ("estado", "unidad_consumo")
    search_fields = ("codigo_retal", "material__codigo_nuevo", "orden_origen__codigo_op", "orden_destino__codigo_op")


@admin.register(MovimientoInventario)
class MovimientoInventarioAdmin(admin.ModelAdmin):
    list_display = ("fecha_movimiento", "numero_documento", "material", "tipo_movimiento", "cantidad_entrada", "cantidad_salida", "orden")
    list_filter = ("tipo_movimiento", "fecha_movimiento")
    search_fields = ("numero_documento", "material__codigo_nuevo", "orden__codigo_op")
    readonly_fields = ("creado_en", "actualizado_en")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AjusteConteoFisico)
class AjusteConteoFisicoAdmin(admin.ModelAdmin):
    list_display = ("codigo_acta", "fecha_conteo", "material", "saldo_sistema_previo", "cantidad_fisica_contada", "diferencia_aplicada")
    list_filter = ("fecha_conteo",)
    search_fields = ("codigo_acta", "material__codigo_nuevo")


class DetalleRemisionInline(admin.TabularInline):
    model = DetalleRemisionDespacho
    extra = 1


@admin.register(RemisionDespacho)
class RemisionDespachoAdmin(admin.ModelAdmin):
    list_display = ("numero_remision", "orden", "destino", "fecha_despacho", "estado", "firmado_supervisor", "recibido_por_nombre")
    list_filter = ("estado", "fecha_despacho")
    search_fields = ("numero_remision", "orden__codigo_op", "destino__nombre_destino")
    inlines = [DetalleRemisionInline]


@admin.register(NovedadDespacho)
class NovedadDespachoAdmin(admin.ModelAdmin):
    list_display = ("orden", "remision", "material", "tipo_novedad", "cantidad_afectada", "prioridad", "estado")
    list_filter = ("tipo_novedad", "prioridad", "estado", "area_responsable")
    search_fields = ("orden__codigo_op", "remision__numero_remision", "material__codigo_nuevo")


@admin.register(TrasladoOrden)
class TrasladoOrdenAdmin(admin.ModelAdmin):
    list_display = ("fecha_traslado", "remision_origen", "orden_origen", "orden_destino", "tipo_costo", "cantidad", "costo_total")
    list_filter = ("tipo_costo", "fecha_traslado")
    search_fields = ("orden_origen__codigo_op", "orden_destino__codigo_op", "descripcion")
    readonly_fields = ("costo_total",)


class ProrrateoFleteInline(admin.TabularInline):
    model = ProrrateoFlete
    extra = 2


@admin.register(ViajeFlete)
class ViajeFleteAdmin(admin.ModelAdmin):
    list_display = ("fecha_viaje", "ruta_descripcion", "transportista_nombre", "valor_total_viaje", "tipo_prorrateo", "es_urgencia_facturable_cliente")
    list_filter = ("tipo_prorrateo", "es_urgencia_facturable_cliente", "fecha_viaje")
    search_fields = ("ruta_descripcion", "transportista_nombre", "documento_soporte")
    inlines = [ProrrateoFleteInline]


@admin.register(Operario)
class OperarioAdmin(admin.ModelAdmin):
    list_display = ("codigo_operario", "nombre_completo", "cargo", "tarifa_hora_prestacional", "activo")
    list_filter = ("activo",)
    search_fields = ("codigo_operario", "nombre_completo")


@admin.register(Maquina)
class MaquinaAdmin(admin.ModelAdmin):
    list_display = ("codigo_maquina", "nombre", "area_proceso", "costo_hora_maquina", "estado_operativo")
    list_filter = ("estado_operativo", "area_proceso")
    search_fields = ("codigo_maquina", "nombre", "numero_serie")


@admin.register(AsignacionPlanta)
class AsignacionPlantaAdmin(admin.ModelAdmin):
    list_display = ("fecha_trabajo", "orden", "operario", "maquina", "complejidad", "horas_invertidas", "costo_total_asignacion", "estado_tarea")
    list_filter = ("estado_tarea", "complejidad", "fecha_trabajo")
    search_fields = ("orden__codigo_op", "operario__nombre_completo", "maquina__codigo_maquina")
    readonly_fields = ("costo_total_asignacion",)


@admin.register(ServicioExternoOrden)
class ServicioExternoOrdenAdmin(admin.ModelAdmin):
    list_display = ("numero_remision_tercero", "orden", "proveedor_servicio", "tipo_proceso", "costo_total", "estado")
    list_filter = ("tipo_proceso", "estado")
    search_fields = ("numero_remision_tercero", "orden__codigo_op", "proveedor_servicio")


@admin.register(Contratista)
class ContratistaAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre_razon_social", "identificacion_fiscal", "especialidad", "activo")
    list_filter = ("activo",)
    search_fields = ("codigo", "nombre_razon_social", "identificacion_fiscal")


@admin.register(HerramientaCustodia)
class HerramientaCustodiaAdmin(admin.ModelAdmin):
    list_display = ("codigo_activo", "descripcion", "estado", "operario_custodio", "contratista_custodio", "valor_reposicion")
    list_filter = ("estado",)
    search_fields = ("codigo_activo", "descripcion", "marca_serie")


@admin.register(MovimientoHerramientaCustodia)
class MovimientoHerramientaCustodiaAdmin(admin.ModelAdmin):
    list_display = ("creado_en", "herramienta", "tipo_evento", "responsable_nombre", "registrado_por")
    list_filter = ("tipo_evento",)
    search_fields = ("herramienta__codigo_activo", "responsable_nombre")


class DetalleRemisionContratistaInline(admin.TabularInline):
    model = DetalleRemisionContratista
    extra = 1


@admin.register(RemisionHerramientaContratista)
class RemisionHerramientaContratistaAdmin(admin.ModelAdmin):
    list_display = ("numero_remision", "contratista", "orden", "fecha_entrega", "fecha_limite_devolucion", "estado", "numero_acta_cierre")
    list_filter = ("estado", "fecha_entrega")
    search_fields = ("numero_remision", "contratista__nombre_razon_social", "orden__codigo_op")
    inlines = [DetalleRemisionContratistaInline]


@admin.register(CostoMontajeContratista)
class CostoMontajeContratistaAdmin(admin.ModelAdmin):
    list_display = ("fecha_actividad", "orden", "contratista", "concepto", "costo_mano_obra")
    list_filter = ("fecha_actividad",)
    search_fields = ("orden__codigo_op", "contratista__nombre_razon_social", "concepto")


@admin.register(ReclamoNoCalidad)
class ReclamoNoCalidadAdmin(admin.ModelAdmin):
    list_display = ("fecha_reclamo", "orden", "pieza", "requiere_material_extra", "costo_total_reproceso", "estado")
    list_filter = ("estado", "requiere_material_extra", "fecha_reclamo")
    search_fields = ("orden__codigo_op", "descripcion_defecto")
    readonly_fields = ("costo_total_reproceso",)


@admin.register(OrdenMantenimiento)
class OrdenMantenimientoAdmin(admin.ModelAdmin):
    list_display = ("codigo_ot", "maquina", "tipo", "fecha_programada", "costo_intervencion", "responsable_tecnico", "estado")
    list_filter = ("tipo", "estado", "fecha_programada")
    search_fields = ("codigo_ot", "maquina__codigo_maquina", "responsable_tecnico")


from .models import (
    ComponenteConjunto,
    Conjunto,
    HistorialCambioItemOrden,
    ReporteProduccionItem,
)


class ComponenteConjuntoInline(admin.TabularInline):
    model = ComponenteConjunto
    extra = 1
    autocomplete_fields = ["material"]


@admin.register(Conjunto)
class ConjuntoAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre", "activo", "actualizado_en")
    list_filter = ("activo",)
    search_fields = ("codigo", "nombre", "descripcion")
    inlines = [ComponenteConjuntoInline]


@admin.register(HistorialCambioItemOrden)
class HistorialCambioItemOrdenAdmin(admin.ModelAdmin):
    list_display = (
        "creado_en",
        "orden",
        "producto",
        "tipo_cambio",
        "cantidad_anterior",
        "cantidad_nueva",
        "conjunto_origen",
        "registrado_por",
    )
    list_filter = ("tipo_cambio", "creado_en")
    search_fields = ("orden__codigo_op", "producto__codigo_nuevo", "motivo", "registrado_por__username")
    readonly_fields = (
        "creado_en",
        "actualizado_en",
        "orden",
        "item",
        "producto",
        "conjunto_origen",
        "tipo_cambio",
        "cantidad_anterior",
        "cantidad_nueva",
        "motivo",
        "registrado_por",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ReporteProduccionItem)
class ReporteProduccionItemAdmin(admin.ModelAdmin):
    list_display = (
        "fecha_reporte",
        "item_orden",
        "cantidad_reportada",
        "es_sobreproduccion_confirmada",
        "registrado_por",
    )
    list_filter = ("es_sobreproduccion_confirmada", "fecha_reporte")
    search_fields = (
        "item_orden__orden__codigo_op",
        "item_orden__producto__codigo_nuevo",
        "justificacion_sobreproduccion",
        "registrado_por__username",
    )
    readonly_fields = ("creado_en", "actualizado_en")

    def has_delete_permission(self, request, obj=None):
        return False
