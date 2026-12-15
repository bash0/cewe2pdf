"""Numeric attributes in CEWE XML."""

from math import isfinite


def mcfFloat(element, name, default=None):
    """Accept either decimal separator without changing the process locale."""
    value = element.get(name, default)
    if value is None:
        raise ValueError(f'Missing {element.tag} attribute {name}')
    try:
        number = float(value.replace(',', '.'))
    except ValueError as error:
        raise ValueError(f'Invalid {element.tag} attribute {name}={value!r}') from error
    if not isfinite(number):
        raise ValueError(f'Non-finite {element.tag} attribute {name}={value!r}')
    return number
