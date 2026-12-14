from decimal import Decimal
from django import forms
from django.utils import timezone

from .forms_comercial import BootstrapFormMixin
from .models import Maquina, OrdenMantenimiento


class OrdenMantenimientoForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = OrdenMantenimiento
        fields = [
            "codigo_ot",
            "maquina",
            "tipo",
            "fecha_programada",
            "fecha_ejecucion",
            "estado",
            "responsable_tecnico",
            "costo_intervencion",
            "horas_parada",
            "descripcion_trabajos",
            "repuestos_utilizados",
        ]
        widgets = {
            "fecha_programada": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "fecha_ejecucion": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "descripcion_trabajos": forms.Textarea(attrs={"rows": 3}),
            "repuestos_utilizados": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        qs_maq = Maquina.objects.exclude(estado_operativo=Maquina.EstadoOperativo.DADA_DE_BAJA).order_by(
            "codigo_maquina"
        )
        if self.instance and self.instance.pk and self.instance.maquina_id:
            qs_maq = (Maquina.objects.filter(pk=self.instance.maquina_id) | qs_maq).distinct().order_by(
                "codigo_maquina"
            )
        self.fields["maquina"].queryset = qs_maq
        if not self.instance.pk:
            self.fields["fecha_programada"].initial = timezone.localdate()

    def clean_codigo_ot(self):
        return self.cleaned_data["codigo_ot"].strip().upper()


class CambiarEstadoMantenimientoForm(BootstrapFormMixin, forms.Form):
    estado = forms.ChoiceField(choices=OrdenMantenimiento.Estado.choices, label="Estado")
    fecha_ejecucion = forms.DateField(
        required=False,
        label="Fecha Ejecución",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    costo_intervencion = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        label="Costo Intervención (COP)",
    )
    horas_parada = forms.DecimalField(
        max_digits=6,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        label="Horas de Parada",
    )
