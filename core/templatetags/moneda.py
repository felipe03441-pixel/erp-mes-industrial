from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from django import template

register = template.Library()


def formatear_cop(value, decimales: int = 0) -> str:
    """
    Formatea valores numéricos en moneda estilo colombiano sin depender del locale del SO:
    - decimales=0 -> $6.500, $1.175.000, -$125.000
    - decimales=2 -> $6.500,50
    """
    try:
        dec = int(decimales)
        if dec < 0:
            dec = 0
    except (TypeError, ValueError):
        dec = 0

    if value is None or value == "":
        return "$0" if dec == 0 else f"$0,{('0' * dec)}"

    try:
        num = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return str(value)

    signo = "-" if num < 0 else ""
    num_abs = abs(num)

    if dec == 0:
        cuantizado = num_abs.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        entero = int(cuantizado)
        if entero == 0:
            signo = ""
        formateado = f"{entero:,}".replace(",", ".")
        return f"{signo}${formateado}"

    patron = Decimal("1." + ("0" * dec))
    cuantizado = num_abs.quantize(patron, rounding=ROUND_HALF_UP)
    if cuantizado == 0:
        signo = ""
    parte_entera, parte_dec = f"{cuantizado:.{dec}f}".split(".")
    entero_fmt = f"{int(parte_entera):,}".replace(",", ".")
    return f"{signo}${entero_fmt},{parte_dec}"


@register.filter(name="cop")
def cop(value, decimales=0):
    """Filtro principal de moneda colombiana: {{ valor|cop }} -> $6.500 o {{ valor|cop:2 }} -> $6.500,50."""
    return formatear_cop(value, decimales)


@register.filter(name="cop_dec")
def cop_dec(value):
    """Filtro de moneda colombiana con 2 decimales explícitos: $6.500,50."""
    return formatear_cop(value, 2)
