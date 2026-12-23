from decimal import Decimal
from django import forms
from django.utils import timezone

from .forms_comercial import BootstrapFormMixin
from .models import (
    AsignacionPlanta,
    CatalogoMaterial,
    Contratista,
    CostoMontajeContratista,
    HerramientaCustodia,
    ItemOrdenProduccion,
    Maquina,
    Operario,
    OrdenProduccion,
    ReclamoNoCalidad,
    RemisionHerramientaContratista,
    ServicioExternoOrden,
)


class OperarioForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Operario
        fields = ["codigo_operario", "nombre_completo", "cargo", "tarifa_hora_prestacional", "activo"]


class MaquinaForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Maquina
        fields = [
            "codigo_maquina",
            "nombre",
            "area_proceso",
            "marca_modelo",
            "numero_serie",
            "fecha_adquisicion",
            "costo_hora_maquina",
            "estado_operativo",
        ]
        widgets = {
            "fecha_adquisicion": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }


class AsignacionPlantaForm(BootstrapFormMixin, forms.Form):
    orden = forms.ModelChoiceField(
        queryset=OrdenProduccion.objects.exclude(
            estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA]
        ).order_by("fecha_compromiso_entrega"),
        label="Orden de Producción",
    )
    item_orden = forms.ModelChoiceField(
        queryset=ItemOrdenProduccion.objects.select_related("orden", "producto")
        .exclude(orden__estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA])
        .order_by("orden__codigo_op", "producto__codigo_nuevo"),
        required=False,
        label="Ítem de la OP (opcional)",
    )
    operario = forms.ModelChoiceField(
        queryset=Operario.objects.filter(activo=True).order_by("nombre_completo"),
        label="Operario",
    )
    maquina = forms.ModelChoiceField(
        queryset=Maquina.objects.filter(estado_operativo=Maquina.EstadoOperativo.OPERATIVA).order_by("codigo_maquina"),
        label="Máquina (Operativa)",
    )
    fecha_trabajo = forms.DateField(
        initial=timezone.localdate,
        label="Fecha de Trabajo",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    complejidad = forms.ChoiceField(
        choices=AsignacionPlanta.Complejidad.choices,
        initial=AsignacionPlanta.Complejidad.MEDIA,
        label="Complejidad (Prioridad)",
    )
    actividad = forms.CharField(max_length=180, label="Pieza / Operación en Taller")
    horas_invertidas = forms.DecimalField(
        max_digits=6, decimal_places=2, min_value=Decimal("0.25"), initial=Decimal("4.00"), label="Horas"
    )
    cantidad_producida = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.00"), initial=Decimal("0.00"), label="Piezas Producidas"
    )
    estado_tarea = forms.ChoiceField(
        choices=AsignacionPlanta.EstadoTarea.choices,
        initial=AsignacionPlanta.EstadoTarea.EN_EJECUCION,
        label="Estado Inicial",
    )

    def clean(self):
        cleaned = super().clean()
        orden = cleaned.get("orden")
        item_orden = cleaned.get("item_orden")
        if orden and item_orden and item_orden.orden_id != orden.id:
            self.add_error("item_orden", "El ítem seleccionado no pertenece a la Orden de Producción elegida.")
        return cleaned


class ServicioExternoForm(BootstrapFormMixin, forms.Form):
    orden = forms.ModelChoiceField(
        queryset=OrdenProduccion.objects.exclude(estado=OrdenProduccion.Estado.ANULADA).order_by("-fecha_inicio"),
        label="Orden de Producción",
    )
    numero_remision_tercero = forms.CharField(max_length=35, label="Remisión a Tercero")
    proveedor_servicio = forms.CharField(max_length=140, label="Empresa Tercera (Zincado/Galv./Temple)")
    tipo_proceso = forms.ChoiceField(choices=ServicioExternoOrden.TipoProceso.choices, label="Proceso Externo")
    fecha_envio = forms.DateField(
        initial=timezone.localdate,
        label="Fecha de Envío",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    peso_total_kg = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.00"), initial=Decimal("0.00"), label="Peso Total (kg)"
    )
    costo_total = forms.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.00"), label="Costo Total Servicio (COP)"
    )


class HerramientaCustodiaForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = HerramientaCustodia
        fields = ["codigo_activo", "descripcion", "marca_serie", "valor_reposicion"]

    def clean_codigo_activo(self):
        return self.cleaned_data["codigo_activo"].strip().upper()


class MovimientoHerramientaForm(BootstrapFormMixin, forms.Form):
    ACCIONES = [
        ("ENTREGA_PLANTA", "Entregar a Operario en Planta"),
        ("DEVOLUCION_PLANTA", "Registrar Devolución de Planta"),
        ("REVISION", "Enviar a Revisión / Calibración"),
        ("EXTRAVIO", "Marcar como Extraviada (Solo Gerencia/Admin)"),
        ("BAJA", "Dar de Baja Definitiva (Solo Gerencia/Admin)"),
    ]

    herramienta = forms.ModelChoiceField(
        queryset=HerramientaCustodia.objects.exclude(
            estado=HerramientaCustodia.Estado.DADA_DE_BAJA
        ).order_by("codigo_activo"),
        label="Herramienta en Custodia",
    )
    accion = forms.ChoiceField(choices=ACCIONES, label="Movimiento / Acción")
    operario = forms.ModelChoiceField(
        queryset=Operario.objects.filter(activo=True).order_by("nombre_completo"),
        required=False,
        label="Operario (obligatorio para entrega en planta)",
    )
    observacion = forms.CharField(
        required=False,
        label="Observación / Motivo (obligatorio en baja o extravío)",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class ContratistaForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Contratista
        fields = ["codigo", "nombre_razon_social", "identificacion_fiscal", "especialidad", "telefono", "activo"]


class RemisionContratistaForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = RemisionHerramientaContratista
        fields = ["numero_remision", "contratista", "orden", "fecha_entrega", "fecha_limite_devolucion"]
        widgets = {
            "fecha_entrega": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "fecha_limite_devolucion": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contratista"].queryset = Contratista.objects.filter(activo=True)
        self.fields["orden"].queryset = OrdenProduccion.objects.exclude(
            estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA]
        )
        self.fields["fecha_entrega"].initial = timezone.localdate()

    def clean_numero_remision(self):
        return self.cleaned_data["numero_remision"].strip().upper()


class AgregarHerramientaContratistaForm(BootstrapFormMixin, forms.Form):
    herramienta = forms.ModelChoiceField(
        queryset=HerramientaCustodia.objects.filter(estado=HerramientaCustodia.Estado.DISPONIBLE).order_by("codigo_activo"),
        label="Herramienta Disponible",
    )
    observacion = forms.CharField(max_length=200, required=False, label="Estado / Observación a la entrega")


class CerrarRemisionContratistaForm(BootstrapFormMixin, forms.Form):
    numero_acta_cierre = forms.CharField(
        max_length=50, label="Número de Acta de Devolución / Reposición"
    )


class CostoMontajeForm(BootstrapFormMixin, forms.Form):
    orden = forms.ModelChoiceField(
        queryset=OrdenProduccion.objects.exclude(estado=OrdenProduccion.Estado.ANULADA).order_by("-fecha_inicio"),
        label="Orden de Producción",
    )
    contratista = forms.ModelChoiceField(
        queryset=Contratista.objects.filter(activo=True).order_by("nombre_razon_social"),
        label="Contratista",
    )
    fecha_actividad = forms.DateField(
        initial=timezone.localdate,
        label="Fecha de Actividad",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    concepto = forms.CharField(max_length=180, label="Concepto de Montaje en Campo")
    costo_mano_obra = forms.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.01"), label="Costo Mano de Obra (COP)"
    )
    documento_soporte = forms.CharField(max_length=60, required=False, label="Cuenta de Cobro / Soporte")


class ReclamoNoCalidadForm(BootstrapFormMixin, forms.Form):
    orden = forms.ModelChoiceField(
        queryset=OrdenProduccion.objects.exclude(estado=OrdenProduccion.Estado.ANULADA).order_by("-fecha_inicio"),
        label="Orden de Producción Afectada",
    )
    pieza = forms.ModelChoiceField(
        queryset=CatalogoMaterial.objects.filter(activo=True).order_by("codigo_nuevo"),
        required=False,
        label="Pieza Defectuosa (opcional)",
    )
    contratista_reporta = forms.ModelChoiceField(
        queryset=Contratista.objects.filter(activo=True).order_by("nombre_razon_social"),
        required=False,
        label="Contratista que Reporta (opcional)",
    )
    fecha_reclamo = forms.DateField(
        initial=timezone.localdate,
        label="Fecha de Reclamo",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    descripcion_defecto = forms.CharField(
        label="Descripción del Defecto / Reproceso",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    costo_mano_obra_reproceso = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.00"),
        initial=Decimal("0.00"),
        label="Costo Mano de Obra Reproceso (COP)",
    )


class AutorizarMaterialReprocesoForm(BootstrapFormMixin, forms.Form):
    material_insumo = forms.ModelChoiceField(
        queryset=CatalogoMaterial.objects.filter(
            categoria__in=[
                CatalogoMaterial.Categoria.MATERIA_PRIMA,
                CatalogoMaterial.Categoria.TORNILLERIA,
                CatalogoMaterial.Categoria.CONSUMIBLE,
            ],
            activo=True,
        ).order_by("codigo_nuevo"),
        label="Material / Insumo a Descontar del Kardex",
    )
    cantidad = forms.DecimalField(
        max_digits=12, decimal_places=4, min_value=Decimal("0.0001"), label="Cantidad Adicional"
    )
    numero_nota_descuento = forms.CharField(
        max_length=50, label="Número de Nota de Descuento / Autorización"
    )
    observaciones = forms.CharField(max_length=200, required=False, label="Observaciones")
