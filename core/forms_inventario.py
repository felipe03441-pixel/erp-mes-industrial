from decimal import Decimal
from django import forms
from django.utils import timezone

from .forms_comercial import BootstrapFormMixin
from .models import (
    CatalogoMaterial,
    DespieceBOM,
    HomologacionCodigo,
    MovimientoInventario,
    OrdenProduccion,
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
            "peso_unitario_kg",
            "costo_referencia",
            "stock_minimo",
            "activo",
        ]

    def clean_codigo_nuevo(self):
        return self.cleaned_data["codigo_nuevo"].strip().upper()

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
            "insumo",
            "cantidad_unitaria",
            "medida_corte_mm",
            "requiere_proceso_externo",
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
