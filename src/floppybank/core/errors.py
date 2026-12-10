"""Jerarquía de errores de la aplicación."""
from __future__ import annotations


class FloppyBankError(Exception):
    """Error base."""


class SafetyError(FloppyBankError):
    """Una comprobación de seguridad ha impedido la operación."""


class BoundsError(SafetyError):
    """Acceso fuera de los límites o de las regiones autorizadas."""


class DeviceChangedError(SafetyError):
    """El destino no es el mismo que se seleccionó."""


class Cancelled(FloppyBankError):
    """El usuario canceló la operación."""


class FormatError(FloppyBankError):
    """Los datos no tienen el formato esperado."""


class NotConvertible(FormatError):
    """El formato se reconoce pero no puede convertirse con garantías."""
