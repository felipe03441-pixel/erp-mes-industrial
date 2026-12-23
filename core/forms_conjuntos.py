import re
from decimal import Decimal
from django import forms

from .forms_comercial import BootstrapFormMixin
from .models import CatalogoMaterial, ComponenteConjunto, Conjunto


def siguiente_codigo_conjunto(prefijo: str = "KIT") -> str:
    pref = prefijo.strip().upper()
    patron = re.compile(rf"^{re.escape(pref)}-(\d+)$")
    codigos = Conjunto.objects.filter(codigo__istartswith=f"{pref}-").values_list("codigo", flat=True)
    max_num = 0
    for cod in codigos:
        m = patron.match((cod or "").strip().upper())
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"{pref}-{max_num + 1:03d}"


class ConjuntoForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Conjunto
        fields = ["codigo", "nombre", "descripcion", "activo"]
        widgets = {
            "descripcion": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not (self.instance and self.instance.pk):
            self.fields["codigo"].initial = siguiente_codigo_conjunto("KIT")
            self.fields["codigo"].help_text = "Sugerido automáticamente (ej. KIT-001)."

    def clean_codigo(self):
        return self.cleaned_data["codigo"].strip().upper()

    def clean_nombre(self):
        return self.cleaned_data["nombre"].strip()


class ComponenteConjuntoForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = ComponenteConjunto
        fields = ["material", "cantidad_base", "cantidad_fija", "observaciones"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["material"].queryset = CatalogoMaterial.objects.filter(activo=True).order_by("codigo_nuevo")
        self.fields["material"].label = "Material / Componente del Catálogo"
        self.fields["cantidad_base"].label = "Cantidad por 1 Conjunto"
        self.fields["cantidad_fija"].label = "Cantidad Fija Adicional (ej. +1 cierre, opcional)"
        self.fields["cantidad_fija"].required = False

    def clean_cantidad_fija(self):
        val = self.cleaned_data.get("cantidad_fija")
        return val if val is not None else Decimal("0.0000")
