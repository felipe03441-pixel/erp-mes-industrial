import json
from django import template
from core.models import Conjunto, Usuario

register = template.Library()


def _build_conjuntos_context():
    conjuntos = list(
        Conjunto.objects.filter(activo=True)
        .prefetch_related("componentes__material")
        .order_by("codigo")
    )
    preview_map = {}
    for c in conjuntos:
        preview_map[str(c.pk)] = [
            {
                "codigo": comp.material.codigo_nuevo,
                "desc": comp.material.descripcion,
                "und": comp.material.unidad_medida,
                "base": float(comp.cantidad_base),
                "fija": float(comp.cantidad_fija),
            }
            for comp in c.componentes.all()
        ]
    return conjuntos, json.dumps(preview_map)


@register.inclusion_tag("core/inventario/_panel_explotar_conjunto.html", takes_context=True)
def panel_explotar_conjunto_orden(context, orden):
    request = context.get("request")
    user = getattr(request, "user", None)
    # Solo el Administrador puede modificar la OP (explotar conjuntos o ajustar/quitar ítems)
    puede = bool(
        user
        and user.is_authenticated
        and (user.is_superuser or getattr(user, "rol", "") == Usuario.Rol.ADMINISTRADOR)
        and orden.estado not in ("CERRADA", "ANULADA")
    )
    conjuntos, preview_json = _build_conjuntos_context()
    return {
        "puede_explotar": puede,
        "modo": "orden",
        "objeto": orden,
        "items_orden": orden.items.select_related("producto").order_by("producto__codigo_nuevo"),
        "conjuntos": conjuntos,
        "preview_json": preview_json,
        "csrf_token": context.get("csrf_token"),
    }


@register.inclusion_tag("core/inventario/_panel_explotar_conjunto.html", takes_context=True)
def panel_explotar_conjunto_remision(context, remision):
    request = context.get("request")
    user = getattr(request, "user", None)
    puede = bool(
        user
        and user.is_authenticated
        and (user.is_superuser or getattr(user, "rol", "") in ("ADMIN", "SUPERVISOR", "ALMACEN"))
        and remision.estado in ("ALISTAMIENTO", "DESPACHO_PARCIAL")
    )
    conjuntos, preview_json = _build_conjuntos_context()
    return {
        "puede_explotar": puede,
        "modo": "remision",
        "objeto": remision,
        "items_orden": [],
        "conjuntos": conjuntos,
        "preview_json": preview_json,
        "csrf_token": context.get("csrf_token"),
    }
