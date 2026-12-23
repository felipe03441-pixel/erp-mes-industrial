from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import (
    AjusteConteoFisico,
    AsignacionPlanta,
    AuditLog,
    CatalogoMaterial,
    Cliente,
    ComponenteConjunto,
    Conjunto,
    Contratista,
    CostoMontajeContratista,
    CotizacionComercial,
    DespieceBOM,
    DespieceItemOrden,
    DetalleRemisionContratista,
    DetalleRemisionDespacho,
    HerramientaCustodia,
    HistorialCambioItemOrden,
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
    ReporteProduccionItem,
    RetalMaterial,
    ServicioExternoOrden,
    TrasladoOrden,
    UbicacionDestino,
    Usuario,
    ViajeFlete,
)

RBAC_PERMISOS = {
    "Administrador": "__ALL__",
    "Supervisor de Producción": {
        Cliente: ["view"],
        UbicacionDestino: ["view"],
        CotizacionComercial: ["view"],
        OrdenProduccion: ["view"],
        ItemOrdenProduccion: ["view"],
        HistorialCambioItemOrden: ["view"],
        ReporteProduccionItem: ["view", "add"],
        CatalogoMaterial: ["view", "add", "change"],
        HomologacionCodigo: ["view", "add", "change"],
        DespieceBOM: ["view", "add", "change", "delete"],
        DespieceItemOrden: ["view"],
        RetalMaterial: ["view", "add", "change"],
        Conjunto: ["view", "add", "change"],
        ComponenteConjunto: ["view", "add", "change", "delete"],
        MovimientoInventario: ["view"],
        AjusteConteoFisico: ["view"],
        RemisionDespacho: ["view", "add", "change"],
        DetalleRemisionDespacho: ["view", "add", "change"],
        NovedadDespacho: ["view", "add", "change"],
        TrasladoOrden: ["view", "add"],
        ViajeFlete: ["view", "add", "change"],
        ProrrateoFlete: ["view", "add", "change"],
        Operario: ["view", "add", "change"],
        Maquina: ["view", "add", "change"],
        AsignacionPlanta: ["view", "add", "change"],
        ServicioExternoOrden: ["view", "add", "change"],
        Contratista: ["view", "add", "change"],
        HerramientaCustodia: ["view", "add", "change"],
        MovimientoHerramientaCustodia: ["view", "add"],
        RemisionHerramientaContratista: ["view", "add", "change"],
        DetalleRemisionContratista: ["view", "add", "change"],
        CostoMontajeContratista: ["view", "add", "change"],
        ReclamoNoCalidad: ["view", "add", "change"],
        OrdenMantenimiento: ["view", "add", "change"],
    },
    "Almacenista": {
        UbicacionDestino: ["view"],
        OrdenProduccion: ["view"],
        ItemOrdenProduccion: ["view"],
        HistorialCambioItemOrden: ["view"],
        ReporteProduccionItem: ["view"],
        CatalogoMaterial: ["view", "add", "change"],
        HomologacionCodigo: ["view", "add", "change"],
        RetalMaterial: ["view", "add", "change"],
        Conjunto: ["view"],
        ComponenteConjunto: ["view"],
        MovimientoInventario: ["view", "add"],
        AjusteConteoFisico: ["view", "add"],
        RemisionDespacho: ["view", "add", "change"],
        DetalleRemisionDespacho: ["view", "add", "change"],
        NovedadDespacho: ["view", "add", "change"],
        TrasladoOrden: ["view"],
        HerramientaCustodia: ["view", "add", "change"],
        MovimientoHerramientaCustodia: ["view", "add"],
        RemisionHerramientaContratista: ["view", "add", "change"],
        DetalleRemisionContratista: ["view", "add", "change"],
        ReclamoNoCalidad: ["view"],
    },
    "Gerencia / Comercial": {
        AuditLog: ["view"],
        Cliente: ["view", "add", "change"],
        UbicacionDestino: ["view", "add", "change"],
        CotizacionComercial: ["view", "add", "change"],
        OrdenProduccion: ["view", "add"],
        ItemOrdenProduccion: ["view"],
        HistorialCambioItemOrden: ["view"],
        ReporteProduccionItem: ["view"],
        CatalogoMaterial: ["view"],
        HomologacionCodigo: ["view"],
        DespieceBOM: ["view"],
        DespieceItemOrden: ["view"],
        RetalMaterial: ["view", "change"],
        Conjunto: ["view"],
        ComponenteConjunto: ["view"],
        MovimientoInventario: ["view"],
        AjusteConteoFisico: ["view"],
        RemisionDespacho: ["view"],
        DetalleRemisionDespacho: ["view"],
        NovedadDespacho: ["view"],
        TrasladoOrden: ["view", "change"],
        ViajeFlete: ["view", "add", "change"],
        ProrrateoFlete: ["view", "add", "change"],
        Operario: ["view"],
        Maquina: ["view"],
        AsignacionPlanta: ["view"],
        ServicioExternoOrden: ["view"],
        Contratista: ["view"],
        HerramientaCustodia: ["view", "change"],
        RemisionHerramientaContratista: ["view"],
        CostoMontajeContratista: ["view", "change"],
        ReclamoNoCalidad: ["view", "change"],
        OrdenMantenimiento: ["view"],
    },
}

USUARIOS_DEMO = [
    ("admin_erp", "Admin@2026!", Usuario.Rol.ADMINISTRADOR, "Administrador", True, True),
    ("supervisor_planta", "Super@2026!", Usuario.Rol.SUPERVISOR_PRODUCCION, "Supervisor de Producción", False, False),
    ("almacenista_bodega", "Almac@2026!", Usuario.Rol.ALMACENISTA, "Almacenista", False, False),
    ("gerencia_comercial", "Geren@2026!", Usuario.Rol.GERENCIA_COMERCIAL, "Gerencia / Comercial", False, False),
]


class Command(BaseCommand):
    help = "Crea y sincroniza los 4 grupos RBAC con sus permisos exactos de Django."

    def add_arguments(self, parser):
        parser.add_argument(
            "--seed-users",
            action="store_true",
            help="Crea además 4 usuarios locales de prueba (1 por rol) solo para desarrollo.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        all_core_perms = Permission.objects.filter(content_type__app_label="core")

        for nombre_grupo, spec in RBAC_PERMISOS.items():
            grupo, _ = Group.objects.get_or_create(name=nombre_grupo)
            if spec == "__ALL__":
                perms = list(all_core_perms)
            else:
                perms = []
                for model_cls, actions in spec.items():
                    ct = ContentType.objects.get_for_model(model_cls)
                    codenames = [f"{act}_{model_cls._meta.model_name}" for act in actions]
                    perms.extend(Permission.objects.filter(content_type=ct, codename__in=codenames))
            grupo.permissions.set(perms)
            self.stdout.write(self.style.SUCCESS(f"[OK] Grupo '{nombre_grupo}': {len(perms)} permisos asignados."))

        if options["seed_users"]:
            for username, password, rol, nombre_grupo, is_staff, is_super in USUARIOS_DEMO:
                user, created = Usuario.objects.get_or_create(
                    username=username,
                    defaults={"rol": rol, "is_staff": is_staff, "is_superuser": is_super},
                )
                if created:
                    user.set_password(password)
                    user.save()
                grupo = Group.objects.get(name=nombre_grupo)
                user.groups.set([grupo])
                self.stdout.write(f"  -> Usuario '{username}' ({rol}) sincronizado con '{nombre_grupo}'.")
