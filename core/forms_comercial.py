from django import forms
from django.core.exceptions import ValidationError

from .models import (
    CatalogoMaterial,
    Cliente,
    CotizacionComercial,
    ItemOrdenProduccion,
    OrdenProduccion,
    UbicacionDestino,
)


class BootstrapFormMixin:
    """Aplica clases Bootstrap 5 automáticamente a todos los controles del formulario."""

    def _aplicar_estilos_bootstrap(self) -> None:
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs.setdefault("class", "form-check-input")
            elif isinstance(widget, (forms.Select, forms.SelectMultiple)):
                widget.attrs.setdefault("class", "form-select")
            else:
                widget.attrs.setdefault("class", "form-control")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._aplicar_estilos_bootstrap()


class ClienteForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Cliente
        fields = [
            "codigo",
            "razon_social",
            "identificacion_fiscal",
            "contacto_principal",
            "correo_contacto",
            "activo",
        ]


class UbicacionDestinoForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = UbicacionDestino
        fields = [
            "cliente",
            "codigo_ubicacion",
            "nombre_destino",
            "municipio",
            "departamento",
            "direccion_referencia",
            "distancia_planta_km",
            "activa",
        ]


class CotizacionComercialForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = CotizacionComercial
        fields = [
            "codigo_cotizacion",
            "version",
            "cliente",
            "destino",
            "fecha_emision",
            "numero_orden_servicio",
            "valor_venta_sin_iva",
            "tope_flete_ofertado",
            "estado",
            "observaciones",
        ]
        widgets = {
            "fecha_emision": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "observaciones": forms.Textarea(attrs={"rows": 3}),
        }


class OrdenProduccionForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = OrdenProduccion
        fields = [
            "codigo_op",
            "cotizacion",
            "cliente",
            "destino",
            "fecha_inicio",
            "fecha_compromiso_entrega",
            "valor_venta_aprobado",
            "meta_margen_pct",
            "estado",
            "observaciones",
        ]
        widgets = {
            "fecha_inicio": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "fecha_compromiso_entrega": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "observaciones": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs_cot = CotizacionComercial.objects.filter(estado=CotizacionComercial.Estado.APROBADA)
        if self.instance and self.instance.pk and self.instance.cotizacion_id:
            qs_cot = CotizacionComercial.objects.filter(
                pk=self.instance.cotizacion_id
            ) | qs_cot
        self.fields["cotizacion"].queryset = qs_cot.select_related("cliente", "destino").distinct()

    def clean(self):
        cleaned = super().clean()
        cot = cleaned.get("cotizacion")
        cli = cleaned.get("cliente")
        dest = cleaned.get("destino")
        if cot and cli and cot.cliente_id != cli.id:
            raise ValidationError("El cliente debe coincidir con el de la cotización comercial seleccionada.")
        if cot and dest and cot.destino_id != dest.id:
            raise ValidationError("El destino debe coincidir con el de la cotización comercial seleccionada.")
        return cleaned


class ItemOrdenProduccionForm(BootstrapFormMixin, forms.ModelForm):
    motivo = forms.CharField(
        max_length=250,
        required=False,
        label="Motivo de adición (trazabilidad)",
        help_text="Opcional al crear; recomendado si modificas una orden en curso.",
    )

    class Meta:
        model = ItemOrdenProduccion
        fields = ["producto", "cantidad_ofertada", "costo_unitario_bom"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["producto"].queryset = CatalogoMaterial.objects.filter(
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            activo=True,
        ).order_by("codigo_nuevo")
        self.fields["costo_unitario_bom"].required = False
        self.fields["costo_unitario_bom"].help_text = "Déjalo en 0 para calcularlo automáticamente desde el BOM."
