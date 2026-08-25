"""OpenCGRA component RM/AM declarations and native encoders."""

import importlib
import itertools
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Tuple

from .mapping import MappingDecision
from .model import Allocation, ComponentSpec, FabricError, Resource, Template, pins

# OpenCGRA's native lib.opt_type ABI. Grail sees semantic operation names and
# target-issued template IDs, never these control encodings.
OPCODES = {
  "PAS": 31,
  "ADD": 2,
  "ADD_CONST": 25,
  "INC": 3,
  "SUB": 4,
  "LLS": 5,
  "LRS": 6,
  "MUL": 7,
  "DIV": 26,
  "OR": 8,
  "XOR": 9,
  "AND": 10,
  "NOT": 11,
  "LD": 12,
  "STR": 13,
  "EQ": 14,
  "EQ_CONST": 33,
  "LE": 15,
  "RET": 35,
  "BRH": 16,
  "BRH_START": 34,
  "PHI": 17,
  "PHI_CONST": 32,
  "SEL": 27,
  "LD_CONST": 28,
  "MUL_ADD": 18,
  "MUL_CONST": 29,
  "MUL_CONST_ADD": 30,
  "MUL_SUB": 19,
  "MUL_LLS": 20,
  "MUL_LRS": 21,
  "MUL_ADD_LLS": 22,
  "MUL_SUB_LLS": 23,
  "MUL_SUB_LRS": 24,
}

COMPONENT_OPERATIONS = {
  "fu.single.MemUnitRTL.MemUnitRTL": ("LD", "LD_CONST", "STR"),
  "fu.single.AdderRTL.AdderRTL": ("ADD", "ADD_CONST", "INC", "PAS", "SUB"),
  "fu.single.PhiRTL.PhiRTL": ("PHI", "PHI_CONST"),
  "fu.single.CompRTL.CompRTL": ("EQ", "EQ_CONST", "LE"),
  "fu.single.MulRTL.MulRTL": ("DIV", "MUL", "MUL_CONST"),
  "fu.single.BranchRTL.BranchRTL": ("BRH", "BRH_START"),
  "fu.single.LogicRTL.LogicRTL": ("AND", "NOT", "OR", "XOR"),
  "fu.single.RetRTL.RetRTL": ("RET",),
  "fu.single.SelRTL.SelRTL": ("SEL",),
  "fu.single.ShifterRTL.ShifterRTL": ("LLS", "LRS"),
  "fu.double.PrlMulAdderRTL.PrlMulAdderRTL": ("MUL_ADD", "MUL_SUB"),
  "fu.double.SeqMulAdderRTL.SeqMulAdderRTL": (
    "MUL_ADD", "MUL_CONST", "MUL_CONST_ADD", "MUL_SUB",
  ),
  "fu.double.SeqMulShifterRTL.SeqMulShifterRTL": ("MUL_LLS", "MUL_LRS"),
  "fu.triple.ThreeMulAdderShifterRTL.ThreeMulAdderShifterRTL": (
    "MUL_ADD_LLS", "MUL_SUB_LLS", "MUL_SUB_LRS",
  ),
}

DEFAULT_FU_COMPONENTS = (
  "fu.single.MemUnitRTL.MemUnitRTL",
  "fu.single.AdderRTL.AdderRTL",
  "fu.single.PhiRTL.PhiRTL",
  "fu.single.CompRTL.CompRTL",
  "fu.single.MulRTL.MulRTL",
  "fu.single.BranchRTL.BranchRTL",
)
MEMORY_COMPONENT = "fu.single.MemUnitRTL.MemUnitRTL"

SIGNATURES = {
  "PAS": (1, 1),
  "ADD": (2, 1),
  "ADD_CONST": (1, 1),
  "INC": (1, 1),
  "SUB": (2, 1),
  "LLS": (2, 1),
  "LRS": (2, 1),
  "MUL": (2, 1),
  "DIV": (2, 1),
  "OR": (2, 1),
  "XOR": (2, 1),
  "AND": (2, 1),
  "NOT": (1, 1),
  "LD": (1, 1),
  "STR": (2, 0),
  "EQ": (2, 1),
  "EQ_CONST": (1, 1),
  "LE": (2, 1),
  "RET": (1, 1),
  "BRH": (1, 2),
  "BRH_START": (0, 2),
  "PHI": (2, 1),
  "PHI_CONST": (1, 1),
  "SEL": (3, 1),
  "LD_CONST": (0, 1),
  "MUL_ADD": (3, 1),
  "MUL_CONST": (1, 1),
  "MUL_CONST_ADD": (2, 1),
  "MUL_SUB": (3, 1),
  "MUL_LLS": (3, 1),
  "MUL_LRS": (3, 1),
  "MUL_ADD_LLS": (4, 1),
  "MUL_SUB_LLS": (4, 1),
  "MUL_SUB_LRS": (4, 1),
}
COMPONENT_SIGNATURES = {
  "fu.double.PrlMulAdderRTL.PrlMulAdderRTL": {
    "MUL_ADD": (4, 2), "MUL_SUB": (4, 2),
  },
  "fu.triple.ThreeMulAdderShifterRTL.ThreeMulAdderShifterRTL": {
    "MUL_ADD_LLS": (4, 2), "MUL_SUB_LLS": (4, 2), "MUL_SUB_LRS": (4, 2),
  },
}
COMPONENT_INPUT_INDICES = {
  "fu.double.PrlMulAdderRTL.PrlMulAdderRTL": {
    "MUL_ADD": (0, 1, 2, 3), "MUL_SUB": (0, 1, 2, 3),
  },
  "fu.double.SeqMulAdderRTL.SeqMulAdderRTL": {
    "MUL_ADD": (0, 1, 2),
    "MUL_CONST": (0,),
    "MUL_CONST_ADD": (0, 2),
    "MUL_SUB": (0, 1, 2),
  },
  "fu.double.SeqMulShifterRTL.SeqMulShifterRTL": {
    "MUL_LLS": (0, 1, 2), "MUL_LRS": (0, 1, 2),
  },
  "fu.triple.ThreeMulAdderShifterRTL.ThreeMulAdderShifterRTL": {
    "MUL_ADD_LLS": (0, 1, 2, 3),
    "MUL_SUB_LLS": (0, 1, 2, 3),
    "MUL_SUB_LRS": (0, 1, 2, 3),
  },
}
COMMUTATIVE = {"ADD", "AND", "EQ", "MUL", "OR", "XOR"}
IMMEDIATE_OPERATIONS = {
  "ADD_CONST", "EQ_CONST", "LD_CONST", "MUL_CONST", "MUL_CONST_ADD", "PHI_CONST",
}
PREDICATED_OPERATIONS = {"PHI", "PHI_CONST"}
SEMANTIC_OPERATIONS = {
  "ADD_CONST": "ADD",
  "EQ_CONST": "EQ",
  "LD_CONST": "LD",
  "LE": "LT",
  "MUL_CONST": "MUL",
  "PHI_CONST": "PHI",
}
_MEMORY_OPERATIONS = {"LD", "LD_CONST", "STR"}
_TEMPLATE_INPUTS = re.compile(r"(?:^|_)(in[0-9]+)(?=_|$)")


@dataclass(frozen=True)
class RtlFactory:
  path: str

  def resolve(self):
    module, name = self.path.rsplit(".", 1)
    try:
      imported = importlib.import_module(f"..{module}", __package__)
    except (ImportError, TypeError, ValueError):
      imported = importlib.import_module(module)
    return getattr(imported, name)


@dataclass(frozen=True)
class ComponentEncoding:
  fragments: Tuple[Tuple[int, Mapping[str, object]], ...]
  constants: Tuple[Tuple[str, int, int, int], ...] = ()


def _input_selections(operation, input_count, num_inputs):
  if input_count == 0:
    return ((),)
  if input_count > num_inputs:
    raise FabricError(
      f"{operation} needs {input_count} inputs but FlexibleFuRTL exposes {num_inputs}"
    )
  indices = range(num_inputs)
  if operation in COMMUTATIVE and input_count == 2:
    return tuple(itertools.combinations(indices, input_count))
  return tuple(itertools.permutations(indices, input_count))


def _operation_templates(
  operation, data_width, num_inputs, num_outputs, signature, fixed_inputs=None,
):
  input_count, output_count = signature
  if output_count > num_outputs:
    raise FabricError(
      f"{operation} needs {output_count} outputs but FlexibleFuRTL exposes {num_outputs}"
    )
  selections = _input_selections(operation, input_count, num_inputs)
  if operation == "STR":
    # MemUnitRTL selects write data through fu_in[1], but its address payload
    # is natively wired to recv_in[0].
    selections = tuple((0, index) for index in range(1, num_inputs))
  if fixed_inputs is not None:
    if len(fixed_inputs) != input_count or any(
      index < 0 or index >= num_inputs for index in fixed_inputs
    ):
      raise FabricError(f"{operation} has invalid fixed composite inputs")
    selections = (tuple(fixed_inputs),)
  result = []
  for selection in selections:
    suffix = "" if not selection else "_" + "_".join(f"in{index}" for index in selection)
    template_id = operation + suffix
    inputs = tuple((f"in{index}", 0) for index in selection)
    immediates = ()
    if operation in IMMEDIATE_OPERATIONS:
      inputs += (("imm_constValue", 0),)
      immediates = (("imm_constValue", "constValue"),)
    outputs = tuple((f"out{index}", 0) for index in range(output_count))
    allocations = [Allocation("issue", at=0)]
    allocations.extend(Allocation(pin, at=dt) for pin, dt in inputs + outputs)
    if operation in PREDICATED_OPERATIONS:
      allocations.append(Allocation("predicate", at=0))
    if operation in _MEMORY_OPERATIONS:
      if operation in ("LD", "LD_CONST"):
        allocations.extend((
          Allocation("mem_raddr", at=0), Allocation("mem_rdata", at=0),
        ))
      else:
        allocations.extend((
          Allocation("mem_waddr", at=0), Allocation("mem_wdata", at=0),
        ))
    symmetric = ()
    if operation in COMMUTATIVE and len(selection) == 2:
      symmetric = ((f"in{selection[0]}", f"in{selection[1]}"),)
    attrs = {"predicate_state": "consume"} if operation in PREDICATED_OPERATIONS else {}
    result.append(Template(
      template_id,
      "exec",
      SEMANTIC_OPERATIONS.get(operation, operation),
      inputs,
      outputs,
      tuple(allocations),
      symmetric,
      (),
      immediates,
      attrs=attrs,
    ))
  return tuple(result)


def compute_spec(
  components: Iterable[str], data_width: int, address_width: int,
  num_inputs=4, num_outputs=2,
):
  components = tuple(components)
  templates = {}
  operations = {}
  for component in components:
    if component not in COMPONENT_OPERATIONS:
      raise FabricError(f"no OpenCGRA component contract for {component}")
    overrides = COMPONENT_SIGNATURES.get(component, {})
    fixed_inputs = COMPONENT_INPUT_INDICES.get(component, {})
    for operation in COMPONENT_OPERATIONS[component]:
      signature = overrides.get(operation, SIGNATURES[operation])
      previous = operations.get(operation)
      if previous is not None:
        raise FabricError(
          f"ambiguous native operation {operation} across {previous} and {component}"
        )
      operations[operation] = component
      for template in _operation_templates(
        operation, data_width, num_inputs, num_outputs, signature,
        fixed_inputs.get(operation),
      ):
        templates[template.id] = template
  resources = pins("in", num_inputs, data_width) + pins("out", num_outputs, data_width)
  resources += (
    Resource("predicate", "pin", width=1),
    Resource("imm_constValue", "pin", width=data_width),
    Resource("issue", "internal", capacity=1),
  )
  if MEMORY_COMPONENT in components:
    resources += (
      Resource("mem_raddr", "pin", width=address_width),
      Resource("mem_rdata", "pin", width=data_width),
      Resource("mem_waddr", "pin", width=address_width),
      Resource("mem_wdata", "pin", width=data_width),
    )
  return ComponentSpec(
    "FlexibleFuRTL",
    resources,
    tuple(templates[key] for key in sorted(templates)),
    {"rtl_components": list(components)},
  )


def _native_operation(template_id):
  candidates = [
    operation for operation in OPCODES
    if template_id == operation or template_id.startswith(operation + "_in")
  ]
  if not candidates:
    raise FabricError(f"unknown OpenCGRA execution template {template_id}")
  return max(candidates, key=len)


def compute_encoder(spec: ComponentSpec, data_width: int):
  templates = {template.id: template for template in spec.templates}
  native_mask = (1 << data_width) - 1

  def encode(decisions, ii):
    fragments = []
    constants = []
    used_slots = set()
    for decision in decisions:
      template = templates.get(decision.template)
      if template is None:
        raise FabricError(f"{spec.name} has no template {decision.template}")
      expected_binds = (
        {bind.name for bind in template.binds}
        | {bind for _, bind in template.immediates}
      )
      if set(decision.binds) != expected_binds:
        raise FabricError(
          f"{spec.name}.{decision.template} requires binds {sorted(expected_binds)}"
        )
      slot = decision.time % ii
      if slot in used_slots:
        raise FabricError(f"{spec.name} has multiple execution decisions in slot {slot}")
      used_slots.add(slot)
      operation = _native_operation(decision.template)
      selected_inputs = tuple(
        int(pin[2:]) for pin in _TEMPLATE_INPUTS.findall(decision.template)
      )
      fragments.append((slot, {
        "ctrl": OPCODES[operation],
        "predicate": 1 if operation in PREDICATED_OPERATIONS else 0,
        "fu_in": {operand: pin + 1 for operand, pin in enumerate(selected_inputs)},
      }))
      if "constValue" in decision.binds:
        semantic = decision.binds["constValue"]
        constants.append((
          decision.node, decision.time, semantic, semantic & native_mask,
        ))
    return ComponentEncoding(tuple(fragments), tuple(constants))

  return encode


def crossbar_spec(num_inputs, num_outputs, data_width):
  resources = pins("in", num_inputs, data_width) + pins("out", num_outputs, data_width)
  resources += (Resource("predicate", "pin", width=1),)
  resources += tuple(
    Resource(f"select{output}", "internal", capacity=1)
    for output in range(num_outputs)
  )
  resources += (Resource("predicate_select", "internal", capacity=1),)
  templates = []
  for source in range(num_inputs):
    for destination in range(num_outputs):
      templates.append(Template(
        f"in{source}_to_out{destination}", "route", "ROUTE",
        ((f"in{source}", 0),), ((f"out{destination}", 0),),
        (
          Allocation(f"in{source}", at=0),
          Allocation(f"out{destination}", at=0),
          Allocation(f"select{destination}", at=0),
        ),
        hop_weight=1,
      ))
    templates.append(Template(
      f"in{source}_to_predicate", "route", "ROUTE",
      ((f"in{source}", 0),), (("predicate", 0),),
      (
        Allocation(f"in{source}", at=0),
        Allocation("predicate", at=0),
        Allocation("predicate_select", at=0),
      ),
      hop_weight=1,
    ))
  return ComponentSpec("CrossbarRTL", resources, tuple(templates))


def channel_spec(data_width, allow_bypass):
  resources = (
    Resource("in", "pin", width=data_width),
    Resource("out", "pin", width=data_width),
    Resource("entries", "internal", capacity=2),
  )
  templates = [Template(
    "buffer", "route", "ROUTE", (("in", 0),), (("out", 1),),
    (
      Allocation("in", at=0), Allocation("entries", at=0),
      Allocation("out", at=1),
    ),
    hop_weight=0,
  )]
  if allow_bypass:
    templates.append(Template(
      "bypass", "route", "ROUTE", (("in", 0),), (("out", 0),),
      (Allocation("in", at=0), Allocation("out", at=0)),
      hop_weight=0,
    ))
  return ComponentSpec(
    "ChannelRTL", tuple(resources), tuple(templates),
    {"native_bypass": "fu-output-to-mesh"} if allow_bypass else {},
  )


def predicate_register_spec(contexts):
  resources = (
    Resource("in", "pin", width=1),
    Resource("out", "pin", width=1),
    Resource("entries", "internal", capacity=2),
  )
  templates = []
  for delay in range(1, contexts + 1):
    templates.append(Template(
      f"hold{delay}", "route", "ROUTE", (("in", 0),), (("out", delay),),
      (
        Allocation("in", at=0),
        Allocation("entries", span=(0, delay - 1)),
        Allocation("out", at=delay),
      ),
      hop_weight=0,
    ))
  return ComponentSpec("RegisterRTL", resources, tuple(templates), {"predicate_state": True})


def memory_column_spec(height, address_width, data_width, data_mem_size):
  resources = (Resource("words", "internal", capacity=data_mem_size),)
  for row in range(height):
    resources += (
      Resource(f"raddr{row}", "pin", width=address_width),
      Resource(f"rdata{row}", "pin", width=data_width),
      Resource(f"waddr{row}", "pin", width=address_width),
      Resource(f"wdata{row}", "pin", width=data_width),
      Resource(f"read_port{row}", "internal", capacity=1),
      Resource(f"write_port{row}", "internal", capacity=1),
    )
  return ComponentSpec(
    "DataMemRTL", resources, (),
    {"depth": data_mem_size, "read_ports": height, "write_ports": height},
  )


def assert_component_conformance():
  missing = sorted({
    operation
    for operations in COMPONENT_OPERATIONS.values() for operation in operations
    if operation not in OPCODES or operation not in SIGNATURES
  })
  if missing:
    raise FabricError(f"component operations lack native contracts: {missing}")
  owned = {
    operation
    for operations in COMPONENT_OPERATIONS.values() for operation in operations
  }
  unowned = sorted(set(OPCODES) - owned)
  if unowned:
    raise FabricError(f"native encodings lack FU component owners: {unowned}")
  for path, operations in COMPONENT_OPERATIONS.items():
    RtlFactory(path).resolve()
    spec = compute_spec((path,), 16, 7)
    declared = {_native_operation(template.id) for template in spec.templates}
    if declared != set(operations):
      raise FabricError(f"component contract drift for {path}")
  return True
