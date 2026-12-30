"""All checks. Importing this package registers every check in REGISTRY."""
from . import delivery, money, search, tracking  # noqa: F401  (registration side effects)
from .base import REGISTRY, Check, Ctx, Finding, register

__all__ = ["REGISTRY", "Check", "Ctx", "Finding", "register"]
