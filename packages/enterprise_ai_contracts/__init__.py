"""Provider-neutral contracts shared by the enterprise AI portfolio services.

Pydantic models in this package are the source of truth. The JSON Schema files
under ``schemas/`` are generated from them and committed so that consumers in
other repositories can validate without importing Python code.
"""

CONTRACT_VERSION = "1.0.0"
CONTRACT_MAJOR = "v1"

__all__ = ["CONTRACT_MAJOR", "CONTRACT_VERSION"]
