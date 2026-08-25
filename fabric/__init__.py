"""OpenCGRA hardware/mapping authority."""

from .design import OpenCgraDesign
from .mapping import MAPPING_SCHEMA, MappingDecision, MappingIO, MappingPackage
from .model import (
  Allocation, ComponentSpec, FabricError, Resource, SemanticBind, Template,
)
from .program import ConstantRecord, ControlWord, NativeProgram

__all__ = (
  "Allocation",
  "ComponentSpec",
  "ConstantRecord",
  "ControlWord",
  "FabricError",
  "MAPPING_SCHEMA",
  "MappingDecision",
  "MappingIO",
  "MappingPackage",
  "NativeProgram",
  "OpenCgraDesign",
  "Resource",
  "SemanticBind",
  "Template",
)
