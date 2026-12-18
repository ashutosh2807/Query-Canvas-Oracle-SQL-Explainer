from django import template


register = template.Library()


@register.filter
def storage_size(value):
    amount = int(value)
    unit = "bytes"
    for next_unit in ("KiB", "MiB", "GiB", "TiB", "PiB", "EiB"):
        if amount < 1024:
            break
        amount /= 1024
        unit = next_unit
    number = f"{amount:,.1f}".removesuffix(".0")
    return f"{number} {unit}"
