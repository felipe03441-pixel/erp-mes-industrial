from decimal import Decimal
from django import forms
from django.forms import formset_factory
from django.utils import timezone

from .forms_comercial import BootstrapFormMixin
from .models import (
    CatalogoMaterial,
    DetalleRemisionDespacho,
    NovedadDespacho,
    OrdenProduccion,
    RemisionDespacho,
    TrasladoOrden,
    UbicacionDestino,
    ViajeFlete,
)


class RemisionDespachoForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = RemisionDespacho
        fields = [
            "numero_remision",
            "orden",
            "destino",
            "fecha_despacho",
            "observaciones",
        ]
        widgets = {
            "fecha_despacho": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "observaciones": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["orden"].queryset = OrdenProduccion.objects.exclude(
            estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA]
        ).select_related("cliente", "destino")
        self.fields["destino"].queryset = UbicacionDestino.objects.filter(activa=True).select_related("cliente")
        self.fields["fecha_despacho"].initial = timezone.localdate()

    def clean_numero_remision(self):
        return self.cleaned_data["numero_remision"].strip().upper()


class DetalleRemisionForm(BootstrapFormMixin, forms.Form):
    material = forms.ModelChoiceField(
        queryset=CatalogoMaterial.objects.filter(activo=True).order_by("codigo_nuevo"),
        label="Pieza / Material",
    )
    cantidad_solicitada = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.01"), label="Cantidad Solicitada"
    )
    cantidad_despachada = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.00"), label="Cantidad Despachada"
    )
    observacion_linea = forms.CharField(
        max_length=200, required=False, label="Observación (ej. Sin tornillería / parcial)"
    )


class ConfirmarEntregaCampoForm(BootstrapFormMixin, forms.Form):
    recibido_por_nombre = forms.CharField(max_length=120, label="Nombre de quien recibe en campo")
    recibido_por_identificacion = forms.CharField(
        max_length=40, required=False, label="Documento / C.C. de quien recibe"
    )
    intentar_cierre_conforme = forms.BooleanField(
        required=False,
        initial=True,
        label="Intentar cerrar como ENTREGADA_CONFORME (si no existen faltantes ni novedades abiertas)",
    )


class NovedadDespachoForm(BootstrapFormMixin, forms.Form):
    remision = forms.ModelChoiceField(
        queryset=RemisionDespacho.objects.exclude(estado=RemisionDespacho.Estado.ANULADA).select_related("orden"),
        label="Remisión de Despacho",
    )
    material = forms.ModelChoiceField(
        queryset=CatalogoMaterial.objects.filter(activo=True).order_by("codigo_nuevo"),
        label="Pieza / Material Afectado",
    )
    tipo_novedad = forms.ChoiceField(choices=NovedadDespacho.Tipo.choices, label="Tipo de Novedad")
    cantidad_afectada = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.00"), label="Cantidad Faltante / Afectada"
    )
    prioridad = forms.ChoiceField(choices=NovedadDespacho.Prioridad.choices, label="Prioridad")
    area_responsable = forms.ChoiceField(
        choices=[("ALMACEN", "Almacén"), ("PRODUCCION", "Producción"), ("AMBOS", "Almacén y Producción")],
        label="Área Responsable",
    )
    descripcion = forms.CharField(
        label="Descripción de la novedad / reclamo",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class TrasladoOrdenForm(BootstrapFormMixin, forms.Form):
    fecha_traslado = forms.DateField(
        initial=timezone.localdate,
        label="Fecha de Traslado",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    remision_origen = forms.ModelChoiceField(
        queryset=RemisionDespacho.objects.exclude(estado=RemisionDespacho.Estado.ANULADA).select_related("orden"),
        label="Remisión Origen (determina Orden Origen)",
    )
    orden_destino = forms.ModelChoiceField(
        queryset=OrdenProduccion.objects.exclude(estado=OrdenProduccion.Estado.ANULADA).select_related("cliente", "destino"),
        label="Orden Destino (recibe el costo +)",
    )
    tipo_costo = forms.ChoiceField(choices=TrasladoOrden.TipoCosto.choices, label="Tipo de Costo")
    material = forms.ModelChoiceField(
        queryset=CatalogoMaterial.objects.filter(activo=True).order_by("codigo_nuevo"),
        required=False,
        label="Material / Pieza (opcional si es Servicio Externo)",
    )
    descripcion = forms.CharField(max_length=200, label="Descripción del traslado")
    cantidad = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.01"), label="Cantidad Trasladada"
    )
    costo_unitario = forms.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.00"), label="Costo Unitario (COP)"
    )
    observaciones = forms.CharField(
        required=False, label="Observaciones", widget=forms.Textarea(attrs={"rows": 2})
    )


class ViajeFleteForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = ViajeFlete
        fields = [
            "fecha_viaje",
            "ruta_descripcion",
            "transportista_nombre",
            "incluye_ayudante",
            "valor_total_viaje",
            "tipo_prorrateo",
            "es_urgencia_facturable_cliente",
            "documento_soporte",
        ]
        widgets = {
            "fecha_viaje": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.fields["fecha_viaje"].initial = timezone.localdate()


class ProrrateoFleteLineaForm(BootstrapFormMixin, forms.Form):
    orden = forms.ModelChoiceField(
        queryset=OrdenProduccion.objects.exclude(estado=OrdenProduccion.Estado.ANULADA).select_related("cliente", "destino"),
        label="Orden de Producción",
    )
    destino = forms.ModelChoiceField(
        queryset=UbicacionDestino.objects.filter(activa=True).select_related("cliente"),
        required=False,
        label="Destino (opcional: toma el de la OP)",
    )
    porcentaje_asignado = forms.DecimalField(
        max_digits=5,
        decimal_places=2,
        min_value=Decimal("0.00"),
        max_value=Decimal("100.00"),
        required=False,
        initial=Decimal("0.00"),
        label="% Asignado",
    )
    monto_asignado = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        initial=Decimal("0.00"),
        label="Monto (COP)",
    )


ProrrateoFleteFormSet = formset_factory(
    ProrrateoFleteLineaForm,
    extra=2,
    min_num=1,
    validate_min=True,
    can_delete=True,
)
