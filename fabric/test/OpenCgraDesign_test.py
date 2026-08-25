"""Focused conformance and FIR tests for the Grail/OpenCGRA boundary."""

from pathlib import Path

import pytest
from pymtl3 import Component, SimulationPass, clog2, connect, mk_bits
from pymtl3.stdlib.test.test_srcs import TestSrcRTL

from ...cgra.CGRAFL import CGRAFL
from ...cgra.CGRARTL import CGRARTL
from ...lib.dfg_helper import DFG
from ..components import assert_component_conformance
from ..design import OpenCgraDesign
from ..mapping import MappingPackage
from ..model import FabricError, SemanticBind, Template


def _package(design, decisions=(), *, fabric=None, ii=None, contexts=None):
  return {
    "schema": "cgra-mapping/1",
    "fabric": design.fingerprint if fabric is None else fabric,
    "ii": design.contexts if ii is None else ii,
    "contexts": design.contexts if contexts is None else contexts,
    "decisions": list(decisions),
    "io": [],
    "provenance": {"generator": "Grail.emit_mapping/1", "dfg": "focused-test"},
  }


def _decision(instance, template, time, binds=None):
  result = {"instance": instance, "template": template, "time": time}
  if binds is not None:
    result["binds"] = {name: str(value) for name, value in binds.items()}
  return result


def test_component_contracts_cover_native_fu_classes():
  assert assert_component_conformance()

def test_direct_binds_emit_explicit_sources_and_reject_legacy_strings():
  literal = Template(
    "literal", "exec", "CONST",
    binds=(SemanticBind("constValue", "node_literal"),),
  )
  parameter = Template(
    "parameter", "exec", "LOOP",
    binds=(SemanticBind("tripCount", "node_parameter", "trip_count"),),
  )
  assert literal.to_wire()["binds"] == [
    {"name": "constValue", "source": "node_literal"}
  ]
  assert parameter.to_wire()["binds"] == [{
    "name": "tripCount",
    "source": "node_parameter",
    "parameter": "trip_count",
  }]
  with pytest.raises(FabricError, match="semantic source objects"):
    Template("legacy", "exec", "CONST", binds=("constValue",))
  with pytest.raises(FabricError, match="requires parameter"):
    SemanticBind("tripCount", "node_parameter")
  with pytest.raises(FabricError, match="prohibits parameter"):
    SemanticBind("constValue", "node_literal", "legacy")


def test_design_is_single_structural_authority():
  design = OpenCgraDesign(
    width=3, height=2, contexts=4, data_width=16, data_mem_size=32,
    control_steps=12,
  )
  document = design.fabric_document()
  assert document["schema"] == "cgra-fabric/1"
  assert document["meta"]["fingerprint"] == design.fingerprint
  assert document["meta"]["context_count"] == 4
  assert document["grid"] == {"rows": 2, "cols": 3, "topology": "Mesh"}
  assert document["attrs"]["memory_column"] == 0
  assert document["attrs"]["boundary"] == "terminated"
  assert isinstance(design.rtl(), CGRARTL)

def test_preload_cannot_diverge_between_program_and_rtl():
  first = OpenCgraDesign(width=1, height=1, data_preload=(1,))
  second = OpenCgraDesign(width=1, height=1, data_preload=(2,))
  assert first.fingerprint == second.fingerprint
  program = second.lower_mapping(_package(second))
  with pytest.raises(FabricError, match="data preload conflicts"):
    first.rtl(program)


def test_strict_mapping_reader_rejects_unknown_fields_and_non_decimal_binds():
  design = OpenCgraDesign(width=1, height=1)
  package = _package(design)
  package["extra"] = True
  with pytest.raises(FabricError, match="keys must be exactly"):
    MappingPackage.from_dict(package)

  bad_bind = _package(design, (
    _decision("tile_0_0.fu", "ADD_CONST_in0", 0, {"constValue": "0x10"}),
  ))
  with pytest.raises(FabricError, match="decimal string"):
    MappingPackage.from_dict(bad_bind)


def test_unsupported_operation_and_missing_bind_fail_before_execution():
  design = OpenCgraDesign(width=1, height=1)
  with pytest.raises(FabricError, match="has no template DIV_CONST_in0"):
    design.lower_mapping(_package(design, (
      _decision("tile_0_0.fu", "DIV_CONST_in0", 0),
    )))
  with pytest.raises(FabricError, match="requires binds.*constValue"):
    design.lower_mapping(_package(design, (
      _decision("tile_0_0.fu", "ADD_CONST_in0", 0),
    )))


def test_fingerprint_context_and_native_period_must_match():
  design = OpenCgraDesign(width=1, height=1, contexts=4)
  with pytest.raises(FabricError, match="does not match OpenCGRA"):
    design.lower_mapping(_package(design, fabric="sha256:" + "0" * 64))
  with pytest.raises(FabricError, match="design has 4"):
    design.lower_mapping(_package(design, contexts=5, ii=4))
  with pytest.raises(FabricError, match="requires mapping ii to equal 4"):
    design.lower_mapping(_package(design, ii=2))
  with pytest.raises(FabricError, match="ii 5 exceeds declared context capacity 4"):
    MappingPackage.from_dict(_package(design, ii=5))


def test_conflicting_crossbar_controls_and_impossible_bypass_fail():
  design = OpenCgraDesign(width=2, height=1)
  conflict = (
    _decision("tile_0_0.crossbar", "in0_to_out4", 0),
    _decision("tile_0_0.crossbar", "in1_to_out4", 0),
  )
  with pytest.raises(FabricError, match=r"conflicting writes.*outport\[4\]"):
    design.lower_mapping(_package(design, conflict))

  impossible = (
    _decision("tile_0_0.crossbar", "in0_to_out3", 0),
    _decision("tile_0_0.channel_east", "bypass", 0),
  )
  with pytest.raises(FabricError, match="bypass requires an FU-output source"):
    design.lower_mapping(_package(design, impossible))


def test_symbolic_mapping_lowers_through_native_ctrl_and_preloads():
  design = OpenCgraDesign(
    width=1, height=1, contexts=4, data_width=16, data_mem_size=8,
    data_preload=(7, -1),
  )
  decisions = (
    _decision("tile_0_0.fu", "ADD_CONST_in2", 1, {"constValue": -3}),
    _decision("tile_0_0.crossbar", "in4_to_out3", 1),
    _decision("tile_0_0.channel_east", "bypass", 1),
  )
  program = design.lower_mapping(_package(design, decisions))
  native = program.native_controls(design.CtrlType)
  word = native[0][1]
  assert int(word.ctrl) == 25
  assert [int(item) for item in word.fu_in] == [3, 0, 0, 0]
  assert int(word.outport[3]) == 5
  assert program.constant_preloads[0] == (0xFFFD,)
  assert program.constants[0].semantic_value == -3
  assert program.data_preload == (7, 0xFFFF)
  writes = program.control_writes(design.CtrlType, design.AddrType)
  assert int(writes[0][1][0]) == 1


# Symbolic form of the repository's native 4x4 FIR schedule. Each row is
# (x, y, context, execution-template-or-None, binds, xbar routes, predicate inputs).
_FIR_SCHEDULE = (
  (1, 1, 0, None, None, {0: 3, 5: 2, 6: 3}, ()),
  (2, 1, 0, "PHI_CONST_in0", {"constValue": 0}, {2: 4, 4: 4}, ()),
  (1, 2, 0, "ADD_in0_in1", None, {3: 4}, ()),
  (2, 2, 0, None, None, {4: 2}, ()),
  (0, 1, 1, None, None, {4: 3}, ()),
  (1, 1, 1, "ADD_CONST_in2", {"constValue": 10}, {2: 4}, ()),
  (2, 1, 1, "ADD_CONST_in0", {"constValue": 1}, {0: 4, 4: 4}, ()),
  (1, 2, 1, None, None, {5: 3, 6: 1}, ()),
  (2, 2, 1, "PHI_CONST_in0", {"constValue": 3}, {2: 4, 4: 1}, ()),
  (0, 1, 2, "LD_in0", None, {3: 4}, ()),
  (1, 1, 2, None, None, {4: 2}, ()),
  (2, 1, 2, None, None, {5: 0}, ()),
  (0, 2, 2, None, None, {4: 3}, ()),
  (1, 2, 2, "ADD_CONST_in2", {"constValue": 0}, {2: 4}, ()),
  (2, 2, 2, "EQ_CONST_in0", {"constValue": 0}, {1: 4}, ()),
  (0, 1, 3, None, None, {3: 0}, ()),
  (1, 1, 3, "MUL_in0_in1", None, {0: 4}, ()),
  (2, 1, 3, "BRH_in1", None, {0: 4}, (4,)),
  (0, 2, 3, "LD_in0", None, {1: 4}, ()),
  (1, 2, 3, None, None, {4: 1}, ()),
  (2, 2, 3, None, None, {}, (1,)),
)
_DIRECTIONS = ("north", "south", "west", "east")


def _fir_mapping(design):
  decisions = []
  for x, y, context, operation, binds, routes, predicate_inputs in _FIR_SCHEDULE:
    time = context if context >= 2 else context + design.contexts
    prefix = f"tile_{x}_{y}"
    if operation is not None:
      decisions.append(_decision(prefix + ".fu", operation, time, binds))
    for destination, source in routes.items():
      decisions.append(_decision(
        prefix + ".crossbar", f"in{source}_to_out{destination}", time,
      ))
      if destination < 4:
        channel = prefix + ".channel_" + _DIRECTIONS[destination]
        channel_template = "bypass" if source >= 4 else "buffer"
      else:
        channel = prefix + f".channel_fu{destination - 4}"
        channel_template = "buffer"
      decisions.append(_decision(channel, channel_template, time))
    for source in predicate_inputs:
      decisions.append(_decision(
        prefix + ".crossbar", f"in{source}_to_predicate", time,
      ))
      delay = 1 if (x, y) == (2, 1) else 2
      decisions.append(_decision(
        prefix + ".predicate_register", f"hold{delay}", time,
      ))
  return MappingPackage.from_dict(_package(design, decisions))


class _FirHarness(Component):
  def construct(s, design, program):
    native = program.native_controls(design.CtrlType)
    AddrType = mk_bits(clog2(design.contexts))
    s.controls = [
      TestSrcRTL(design.CtrlType, native[tile])
      for tile in range(design.width * design.height)
    ]
    s.addresses = [
      TestSrcRTL(AddrType, [AddrType(slot) for slot in range(design.contexts)])
      for _ in range(design.width * design.height)
    ]
    s.dut = design.rtl(program)
    for tile in range(design.width * design.height):
      connect(s.controls[tile].send, s.dut.recv_wopt[tile])
      connect(s.addresses[tile].send, s.dut.recv_waddr[tile])


def test_real_fir_mapping_package_reaches_native_rtl_semantics():
  design = OpenCgraDesign(
    width=4, height=4, contexts=4, data_width=16, data_mem_size=100,
    control_steps=100, data_preload=(5,) * 100,
  )
  package = _fir_mapping(design)
  program = design.lower_mapping(package)
  harness = _FirHarness(design, program)
  harness.elaborate()
  harness.apply(SimulationPass())
  harness.sim_reset()
  for _ in range(18):
    harness.tick()
  target = harness.dut.tile[9].element.send_out[0].msg.payload

  test_data = Path(__file__).parents[2] / "cgra" / "test"
  constants = [design.DataType(value, 1) for value in range(6)]
  dfg = DFG(str(test_data / "dfg_fir.json"), constants, [5] * 100)
  reference = CGRAFL(dfg, design.DataType, design.CtrlType, constants)[0]
  assert target == reference
