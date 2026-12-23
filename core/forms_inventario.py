from decimal import Decimal
from django import forms
from django.forms import BaseInlineFormSet, inlineformset_factory
from django.utils import timezone

from .forms_comercial import BootstrapFormMixin
from .models import (
    CatalogoMaterial,
    DespieceBOM,
    HomologacionCodigo,
    MovimientoInventario,
    OrdenProduccion,
    RetalMaterial,
)
from .services import normalizar_texto_canonico


class CatalogoMaterialForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = CatalogoMaterial
        fields = [
            "codigo_nuevo",
            "descripcion",
            "categoria",
            "unidad_medida",
            "unidad_compra",
            "longitud_o_cantidad_comercial",
            "unidad_consumo",
            "merma_corte_kerf",
            "umbral_minimo_retal",
            "peso_unitario_kg",
            "costo_referencia",
            "stock_minimo",
            "plano_tecnico",
            "version_plano",
            "activo",
        ]
        widgets = {
            "plano_tecnico": forms.ClearableFileInput(attrs={"accept": ".pdf,.png,.jpg"}),
            "version_plano": forms.TextInput(attrs={"placeholder": "Ej. Rev. 01"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for opt_field in (
            "unidad_compra",
            "longitud_o_cantidad_comercial",
            "merma_corte_kerf",
            "umbral_minimo_retal",
        ):
            if opt_field in self.fields:
                self.fields[opt_field].required = False

    def clean_unidad_compra(self):
        return self.cleaned_data.get("unidad_compra") or CatalogoMaterial.UnidadCompra.UNIDAD

    def clean_longitud_o_cantidad_comercial(self):
        val = self.cleaned_data.get("longitud_o_cantidad_comercial")
        return val if val is not None else Decimal("1.0000")

    def clean_merma_corte_kerf(self):
        val = self.cleaned_data.get("merma_corte_kerf")
        return val if val is not None else Decimal("0.0000")

    def clean_umbral_minimo_retal(self):
        val = self.cleaned_data.get("umbral_minimo_retal")
        return val if val is not None else Decimal("0.5000")

    def clean_codigo_nuevo(self):
        return self.cleaned_data["codigo_nuevo"].strip().upper()

    def clean_version_plano(self):
        return (self.cleaned_data.get("version_plano") or "").strip()

    def clean(self):
        cleaned = super().clean()
        desc = cleaned.get("descripcion", "")
        canon = normalizar_texto_canonico(desc)
        qs = CatalogoMaterial.objects.filter(descripcion_canonica=canon)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if canon and qs.exists():
            self.add_error(
                "descripcion",
                "Ya existe otro material en catálogo con la misma descripción normalizada.",
            )
        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.descripcion_canonica = normalizar_texto_canonico(obj.descripcion)
        if commit:
            obj.save()
        return obj


class HomologacionCodigoForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = HomologacionCodigo
        fields = ["codigo_antiguo", "material", "origen_documento"]

    def clean_codigo_antiguo(self):
        return self.cleaned_data["codigo_antiguo"].strip().upper()


class DespieceBOMForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = DespieceBOM
        fields = [
            "producto_terminado",
            "orden",
            "insumo",
            "cantidad_unitaria",
            "unidad_consumo",
            "medida_corte_mm",
            "requiere_proceso_externo",
            "observacion",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["producto_terminado"].queryset = CatalogoMaterial.objects.filter(
            categoria=CatalogoMaterial.Categoria.PRODUCTO_TERMINADO,
            activo=True,
        ).order_by("codigo_nuevo")
        self.fields["insumo"].queryset = CatalogoMaterial.objects.filter(
            categoria__in=[
                CatalogoMaterial.Categoria.MATERIA_PRIMA,
                CatalogoMaterial.Categoria.TORNILLERIA,
                CatalogoMaterial.Categoria.CONSUMIBLE,
            ],
            activo=True,
        ).order_by("codigo_nuevo")
        self.fields["orden"].required = False

    def clean_orden(self):
        val = self.cleaned_data.get("orden")
        return val if val is not None else 10


class DespiecePTLineaForm(BootstrapFormMixin, forms.ModelForm):
    """Fila estructurada del inline formset para editar la receta técnica de un Producto Terminado."""

    class Meta:
        model = DespieceBOM
        fields = [
            "orden",
            "insumo",
            "cantidad_unitaria",
            "unidad_consumo",
            "observacion",
        ]
        widgets = {
            "orden": forms.NumberInput(attrs={"min": 1, "step": 1, "class": "form-control form-control-sm text-center"}),
            "cantidad_unitaria": forms.NumberInput(attrs={"min": "0.0001", "step": "0.0001", "class": "form-control form-control-sm text-end js-bom-qty"}),
            "unidad_consumo": forms.Select(attrs={"class": "form-select form-select-sm js-bom-unit"}),
            "observacion": forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Ej. Corte a 45°, Soldadura MIG"}),
        }

    def __init__(self, *args, producto_terminado=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = CatalogoMaterial.objects.filter(
            categoria__in=[
                CatalogoMaterial.Categoria.MATERIA_PRIMA,
                CatalogoMaterial.Categoria.TORNILLERIA,
                CatalogoMaterial.Categoria.CONSUMIBLE,
            ],
            activo=True,
        ).order_by("codigo_nuevo")
        if producto_terminado is not None:
            qs = qs.exclude(pk=producto_terminado.pk)
        self.fields["insumo"].queryset = qs
        self.fields["insumo"].widget.attrs["class"] = "form-select form-select-sm js-bom-insumo"
        self.fields["unidad_consumo"].required = False


class BaseDespiecePTFormSet(BaseInlineFormSet):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.queryset = self.queryset.select_related("insumo").order_by("orden", "insumo__codigo_nuevo")

    def get_form_kwargs(self, index):
        kw = super().get_form_kwargs(index)
        kw["producto_terminado"] = self.instance
        return kw


DespiecePTFormSet = inlineformset_factory(
    CatalogoMaterial,
    DespieceBOM,
    form=DespiecePTLineaForm,
    formset=BaseDespiecePTFormSet,
    fk_name="producto_terminado",
    extra=1,
    can_delete=True,
)


class RegistrarRetalForm(BootstrapFormMixin, forms.Form):
    material = forms.ModelChoiceField(
        queryset=CatalogoMaterial.objects.filter(
            categoria__in=[
                CatalogoMaterial.Categoria.MATERIA_PRIMA,
                CatalogoMaterial.Categoria.CONSUMIBLE,
            ],
            activo=True,
        ).order_by("codigo_nuevo"),
        label="Material / Materia Prima",
    )
    orden_origen = forms.ModelChoiceField(
        queryset=OrdenProduccion.objects.exclude(
            estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA]
        ).order_by("-fecha_inicio"),
        label="Orden donde se generó el sobrante",
    )
    medida_sobrante = forms.DecimalField(
        max_digits=10,
        decimal_places=4,
        min_value=Decimal("0.0001"),
        label="Medida Sobrante (en unidad de consumo)",
    )
    ubicacion_bodega = forms.CharField(
        max_length=80,
        required=False,
        label="Ubicación en Bodega / Rack (opcional)",
        widget=forms.TextInput(attrs={"placeholder": "Ej. Rack Retales B-2"}),
    )
    observaciones = forms.CharField(
        required=False,
        label="Observaciones del corte",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class AsignarRetalOrdenForm(BootstrapFormMixin, forms.Form):
    orden_destino = forms.ModelChoiceField(
        queryset=OrdenProduccion.objects.exclude(
            estado__in=[OrdenProduccion.Estado.CERRADA, OrdenProduccion.Estado.ANULADA]
        ).order_by("fecha_compromiso_entrega"),
        label="Orden Destino",
    )
    medida_a_consumir = forms.DecimalField(
        max_digits=10,
        decimal_places=4,
        min_value=Decimal("0.0001"),
        required=False,
        label="Medida a consumir (vacío = usar todo el retal)",
    )
    observaciones = forms.CharField(max_length=200, required=False, label="Observaciones")


class MovimientoInventarioForm(BootstrapFormMixin, forms.Form):
    """Formulario seguro de registro Kardex (traduce tipo + cantidad a entrada o salida XOR)."""

    TIPOS_MANUALES = [
        (MovimientoInventario.TipoMovimiento.INVENTARIO_INICIAL, "Inventario Inicial (+)"),
        (MovimientoInventario.TipoMovimiento.ENTRADA_COMPRA, "Entrada por Compra (+)"),
        (MovimientoInventario.TipoMovimiento.ENTRADA_FABRICACION, "Entrada por Fabricación (+)"),
        (MovimientoInventario.TipoMovimiento.SALIDA_FABRICACION, "Salida a Fabricación (-)"),
        (MovimientoInventario.TipoMovimiento.SALIDA_TERCERO, "Salida a Proceso Externo (-)"),
        (MovimientoInventario.TipoMovimiento.REINGRESO_TERCERO, "Reingreso de Proceso Externo (+)"),
        (MovimientoInventario.TipoMovimiento.SALIDA_DESPACHO, "Salida por Despacho a Cliente (-)"),
        (MovimientoInventario.TipoMovimiento.DEVOLUCION_CAMPO, "Devolución desde Campo (+)"),
    ]

    numero_documento = forms.CharField(max_length=50, label="Número de Documento / Remisión")
    fecha_movimiento = forms.DateField(
        initial=timezone.localdate,
        label="Fecha de Movimiento",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    material = forms.ModelChoiceField(
        queryset=CatalogoMaterial.objects.filter(activo=True).order_by("codigo_nuevo"),
        label="Material (Código Nuevo)",
    )
    tipo_movimiento = forms.ChoiceField(choices=TIPOS_MANUALES, label="Tipo de Movimiento")
    cantidad = forms.DecimalField(
        max_digits=12, decimal_places=4, min_value=Decimal("0.0001"), label="Cantidad"
    )
    costo_unitario = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        label="Costo Unitario (opcional: usa catálogo)",
    )
    orden = forms.ModelChoiceField(
        queryset=OrdenProduccion.objects.exclude(estado=OrdenProduccion.Estado.ANULADA).order_by("-fecha_inicio"),
        required=False,
        label="Orden de Producción Asociada (opcional)",
    )
    observaciones = forms.CharField(
        required=False,
        label="Observaciones",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class AjusteConteoFisicoForm(BootstrapFormMixin, forms.Form):
    codigo_acta = forms.CharField(max_length=35, label="Código de Acta de Conteo")
    fecha_conteo = forms.DateField(
        initial=timezone.localdate,
        label="Fecha de Conteo",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    material = forms.ModelChoiceField(
        queryset=CatalogoMaterial.objects.filter(activo=True).order_by("codigo_nuevo"),
        label="Material a Ajustar",
    )
    cantidad_fisica_contada = forms.DecimalField(
        max_digits=12,
        decimal_places=4,
        min_value=Decimal("0.0000"),
        label="Cantidad Física Contada en Bodega",
    )
    motivo = forms.CharField(
        label="Motivo / Justificación del Conteo",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
