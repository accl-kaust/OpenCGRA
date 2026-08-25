"""OpenCGRA-native controls and preload images lowered from Grail decisions."""

from dataclasses import dataclass, replace
from typing import Mapping, Optional, Tuple

from .model import FabricError


@dataclass(frozen=True)
class ControlWord:
  ctrl: int = 1
  predicate: int = 0
  fu_in: Tuple[int, ...] = (0, 0, 0, 0)
  outport: Tuple[int, ...] = (0, 0, 0, 0, 0, 0, 0, 0)
  predicate_in: Tuple[int, ...] = (0, 0, 0, 0, 0, 0)

  def merge(self, fields: Mapping[str, object], source: str):
    result = self
    for name, value in fields.items():
      if not hasattr(result, name):
        raise FabricError(f"{source}: unknown native control field {name}")
      current = getattr(result, name)
      if isinstance(current, tuple) and isinstance(value, dict):
        merged = list(current)
        for index, selected in value.items():
          if not isinstance(index, int) or index < 0 or index >= len(merged):
            raise FabricError(f"{source}: {name}[{index}] is out of range")
          if merged[index] not in (0, selected):
            raise FabricError(
              f"{source}: conflicting writes to native field {name}[{index}]"
            )
          merged[index] = selected
        value = tuple(merged)
      else:
        default = 1 if name == "ctrl" else 0
        if current != default and current != value:
          raise FabricError(f"{source}: conflicting writes to native field {name}")
      result = replace(result, **{name: value})
    return result

  def to_ctrl(self, CtrlType):
    native = CtrlType()

    def scalar(name, value):
      return getattr(native, name).__class__(value)

    def vector(name, values):
      fields = getattr(native, name)
      if len(fields) != len(values):
        raise FabricError(
          f"native CtrlType {name} has length {len(fields)}, expected {len(values)}"
        )
      return [item.__class__(value) for item, value in zip(fields, values)]

    return CtrlType(
      scalar("ctrl", self.ctrl),
      scalar("predicate", self.predicate),
      vector("fu_in", self.fu_in),
      vector("outport", self.outport),
      vector("predicate_in", self.predicate_in),
    )


@dataclass(frozen=True)
class ConstantRecord:
  node: str
  tile: int
  time: int
  semantic_value: int
  encoded_value: int


@dataclass(frozen=True)
class NativeProgram:
  fabric: str
  ii: int
  context_capacity: int
  controls: Mapping[int, Tuple[ControlWord, ...]]
  constant_preloads: Mapping[int, Tuple[int, ...]]
  data_preload: Optional[Tuple[int, ...]]
  constants: Tuple[ConstantRecord, ...] = ()
  io: Tuple[object, ...] = ()

  def native_controls(self, CtrlType):
    return {
      tile: tuple(word.to_ctrl(CtrlType) for word in words)
      for tile, words in self.controls.items()
    }

  def control_writes(self, CtrlType, AddrType=None):
    address = (lambda value: value) if AddrType is None else AddrType
    return {
      tile: tuple(
        (address(slot), word) for slot, word in enumerate(words)
      )
      for tile, words in self.native_controls(CtrlType).items()
    }

  def packed_controls(self, CtrlType):
    return {
      tile: tuple(int(word.to_bits()) for word in words)
      for tile, words in self.native_controls(CtrlType).items()
    }

  def constant_messages(self, DataType):
    return {
      tile: tuple(DataType(value, 1) for value in values)
      for tile, values in self.constant_preloads.items()
    }

  def data_messages(self, DataType):
    if self.data_preload is None:
      return None
    return tuple(DataType(value, 1) for value in self.data_preload)
