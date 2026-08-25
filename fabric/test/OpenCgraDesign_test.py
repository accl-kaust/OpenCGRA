"""Focused conformance and FIR tests for the Grail/OpenCGRA boundary."""

from pathlib import Path

import pytest
from pymtl3 import Component, SimulationPass, clog2, connect, mk_bits
from pymtl3.stdlib.test.test_srcs import TestSrcRTL

from ...cgra.CGRAFL import CGRAFL
from ...cgra.CGRARTL import CGRARTL
from ...fu.single.MemUnitRTL import MemUnitRTL
from ...lib.dfg_helper import DFG
from ..components import assert_component_conformance
from ..design import OpenCgraDesign
from ..mapping import MappingDecision, MappingPackage
from ..model import FabricError, SemanticBind, Template
from ..program import ControlWord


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


def _decision(node, instance, template, time, binds=None):
  result = {
    "node": node, "instance": instance, "template": template, "time": time,
  }
  if binds is not None:
    result["binds"] = {name: str(value) for name, value in binds.items()}
  return result


def test_component_contracts_cover_native_fu_classes():
  assert assert_component_conformance()


def test_predicated_templates_expose_routable_predicate_dependency():
  design = OpenCgraDesign(width=1, height=1)
  templates = {
    template.id: template
    for template in design._instances["tile_0_0.fu"].spec.templates
  }
  assert ("predicate", 0) in templates["PHI_in0_in1"].inputs
  assert ("predicate", 0) in templates["PHI_CONST_in0"].inputs


class _OutputlessStoreHarness(Component):
  def construct(s, design):
    native = ControlWord(
      ctrl=13,
      fu_in=(1, 2, 0, 0),
      outport=(0,) * design.num_xbar_outputs,
      predicate_in=(0,) * design.num_xbar_inputs,
    ).to_ctrl(design.CtrlType)
    s.control = TestSrcRTL(design.CtrlType, [native])
    s.inputs = [
      TestSrcRTL(design.DataType, [design.DataType(index + 3, 1)])
      for index in range(design.num_fu_inputs)
    ]
    s.dut = MemUnitRTL(
      design.DataType, design.PredicateType, design.CtrlType,
      design.num_fu_inputs, design.num_fu_outputs, design.data_mem_size,
    )
    connect(s.control.send, s.dut.recv_opt)
    for index, source in enumerate(s.inputs):
      connect(source.send, s.dut.recv_in[index])
      s.dut.recv_in_count[index] //= 1
    s.dut.recv_predicate.msg //= design.PredicateType(0, 0)
    s.dut.recv_predicate.en //= 0
    s.dut.recv_const.msg //= design.DataType(0, 0)
    s.dut.recv_const.en //= 0
    for port in s.dut.send_out:
      port.rdy //= 0
    s.dut.to_mem_raddr.rdy //= 1
    s.dut.from_mem_rdata.msg //= design.DataType(0, 0)
    s.dut.from_mem_rdata.en //= 0
    s.dut.to_mem_waddr.rdy //= 1
    s.dut.to_mem_wdata.rdy //= 1


def test_outputless_store_accepts_control_without_output_sink():
  harness = _OutputlessStoreHarness(OpenCgraDesign(width=1, height=1))
  harness.elaborate()
  harness.apply(SimulationPass())
  harness.sim_reset()
  harness.tick()
  assert harness.control.done()
  assert all(source.done() for source in harness.inputs[:2])


def test_parallel_four_input_two_output_fu_is_not_misadvertised_as_mul_add():
  with pytest.raises(FabricError, match="unsupported OpenCGRA FU components"):
    OpenCgraDesign(
      width=1,
      height=1,
      fu_components=(
        "fu.single.MemUnitRTL.MemUnitRTL",
        "fu.double.PrlMulAdderRTL.PrlMulAdderRTL",
      ),
    )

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

  native_templates = OpenCgraDesign(
    width=1, height=1,
  )._instances["tile_0_0.fu"].spec.templates
  assert all(not template.binds for template in native_templates)
  immediate = next(
    template for template in native_templates if template.id == "ADD_CONST_in0"
  )
  assert immediate.immediates == (("imm_constValue", "constValue"),)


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
  assert (
    design._instances["tile_0_0.fu"].encoder
    is design._instances["tile_0_1.fu"].encoder
  )
  assert (
    design._instances["tile_1_0.fu"].encoder
    is design._instances["tile_2_1.fu"].encoder
  )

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

  missing_node = {
    "instance": "tile_0_0.fu", "template": "ADD_CONST_in0", "time": 0,
    "binds": {"constValue": "1"},
  }
  with pytest.raises(FabricError, match="unsupported or missing fields"):
    MappingPackage.from_dict(_package(design, (missing_node,)))

  bad_bind = _package(design, (
    _decision(
      "bad-bind", "tile_0_0.fu", "ADD_CONST_in0", 0,
      {"constValue": "0x10"},
    ),
  ))
  with pytest.raises(FabricError, match="decimal string"):
    MappingPackage.from_dict(bad_bind)


def test_decision_identity_includes_stable_dfg_node():
  design = OpenCgraDesign(width=1, height=1)
  left = _decision("left", "tile_0_0.fu", "ADD_in0_in1", 0)
  right = _decision("right", "tile_0_0.fu", "ADD_in0_in1", 0)
  package = MappingPackage.from_dict(_package(design, (left, right)))
  assert tuple(decision.node for decision in package.decisions) == ("left", "right")
  with pytest.raises(FabricError, match="duplicates a committed decision"):
    MappingPackage.from_dict(_package(design, (left, left)))


def test_direct_mapping_constructors_enforce_wire_invariants():
  design = OpenCgraDesign(width=1, height=1)
  with pytest.raises(FabricError, match="node must be a nonempty string"):
    MappingDecision("", "tile_0_0.fu", "ADD_in0_in1", 0)
  with pytest.raises(FabricError, match="ii 5 exceeds declared context capacity 4"):
    MappingPackage(
      design.fingerprint,
      5,
      4,
      (),
      (),
      {"generator": "Grail.emit_mapping/1", "dfg": "direct"},
    )


def test_unsupported_operation_and_missing_bind_fail_before_execution():
  design = OpenCgraDesign(width=1, height=1)
  with pytest.raises(FabricError, match="has no template DIV_CONST_in0"):
    design.lower_mapping(_package(design, (
      _decision("unsupported", "tile_0_0.fu", "DIV_CONST_in0", 0),
    )))
  with pytest.raises(FabricError, match="requires binds.*constValue"):
    design.lower_mapping(_package(design, (
      _decision("missing-bind", "tile_0_0.fu", "ADD_CONST_in0", 0),
    )))
  with pytest.raises(FabricError, match="has no template STR_in1_in0"):
    design.lower_mapping(_package(design, (
      _decision("store", "tile_0_0.fu", "STR_in1_in0", 0),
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
    _decision("left", "tile_0_0.crossbar", "in0_to_out4", 0),
    _decision("right", "tile_0_0.crossbar", "in1_to_out4", 0),
  )
  with pytest.raises(FabricError, match="multiple logical owners"):
    design.lower_mapping(_package(design, conflict))

  impossible = (
    _decision("value", "tile_0_0.crossbar", "in0_to_out3", 0),
    _decision("value", "tile_0_0.channel_east", "bypass", 0),
  )

  ambiguous_output = (
    _decision("add", "tile_0_0.fu", "ADD_in0_in1", 0),
    _decision("add", "tile_0_0.crossbar", "in5_to_out3", 0),
    _decision("add", "tile_0_0.channel_east", "bypass", 0),
    _decision("add", "tile_1_0.crossbar", "in2_to_out4", 0),
  )
  with pytest.raises(FabricError, match="does not expose output 1"):
    design.lower_mapping(_package(design, ambiguous_output))
  with pytest.raises(FabricError, match="bypass requires an FU-output source"):
    design.lower_mapping(_package(design, impossible))

  owner_mismatch = (
    _decision("producer", "tile_0_0.fu", "ADD_in0_in1", 0),
    _decision("producer", "tile_0_0.crossbar", "in4_to_out3", 0),
    _decision("other", "tile_0_0.channel_east", "bypass", 0),
  )
  with pytest.raises(FabricError, match="logical owner other.*owner producer"):
    design.lower_mapping(_package(design, owner_mismatch))

  predicate_mismatch = (
    _decision("condition", "tile_0_0.fu", "ADD_in0_in1", 0),
    _decision("condition", "tile_0_0.crossbar", "in4_to_predicate", 0),
    _decision("other", "tile_0_0.predicate_register", "hold1", 0),
  )
  with pytest.raises(FabricError, match="logical owner other.*owner condition"):
    design.lower_mapping(_package(design, predicate_mismatch))


def test_constant_preload_phase_follows_native_dequeue_events():
  design = OpenCgraDesign(width=2, height=1, contexts=4)
  decisions = []
  for time, value in ((1, 11), (3, 33)):
    decisions.extend((
      _decision(
        f"add-{time}", "tile_0_0.fu", "ADD_CONST_in0", time,
        {"constValue": value},
      ),
      _decision(f"add-{time}", "tile_0_0.crossbar", "in4_to_out3", time),
      _decision(f"add-{time}", "tile_0_0.channel_east", "bypass", time),
      _decision(f"add-{time}", "tile_1_0.crossbar", "in2_to_out4", time),
    ))
  program = design.lower_mapping(_package(design, decisions))
  assert program.constant_preloads[0] == (11, 33)


def test_mesh_channels_require_neighbor_owner_latency_and_interior_endpoint():
  design = OpenCgraDesign(width=2, height=1)
  boundary = (
    _decision("value", "tile_0_0.fu", "ADD_in0_in1", 0),
    _decision("value", "tile_0_0.crossbar", "in4_to_out0", 0),
    _decision("value", "tile_0_0.channel_north", "bypass", 0),
  )
  with pytest.raises(FabricError, match="terminated boundary"):
    design.lower_mapping(_package(design, boundary))

  orphan = (
    _decision("value", "tile_0_0.fu", "ADD_in0_in1", 0),
    _decision("value", "tile_0_0.crossbar", "in4_to_out3", 0),
    _decision("value", "tile_0_0.channel_east", "bypass", 0),
  )
  with pytest.raises(FabricError, match="no neighbor crossbar consumer"):
    design.lower_mapping(_package(design, orphan))

  wrong_owner = orphan + (
    _decision("other", "tile_1_0.crossbar", "in2_to_out4", 0),
  )
  with pytest.raises(FabricError, match="neighbor crossbar owner other"):
    design.lower_mapping(_package(design, wrong_owner))

  bypass = orphan + (
    _decision("value", "tile_1_0.crossbar", "in2_to_out4", 0),
  )
  design.lower_mapping(_package(design, bypass))

  buffered_design = OpenCgraDesign(width=3, height=1)
  buffered = (
    _decision("value", "tile_0_0.fu", "ADD_in0_in1", 0),
    _decision("value", "tile_0_0.crossbar", "in4_to_out3", 0),
    _decision("value", "tile_0_0.channel_east", "bypass", 0),
    _decision("value", "tile_1_0.crossbar", "in2_to_out3", 0),
    _decision("value", "tile_1_0.channel_east", "buffer", 0),
    _decision("value", "tile_2_0.crossbar", "in2_to_out4", 1),
  )
  buffered_design.lower_mapping(_package(buffered_design, buffered))
  too_early = buffered[:-1] + (
    _decision("value", "tile_2_0.crossbar", "in2_to_out4", 0),
  )
  with pytest.raises(FabricError, match="consumer at time 1"):
    buffered_design.lower_mapping(_package(buffered_design, too_early))


def test_symbolic_mapping_lowers_through_native_ctrl_and_preloads():
  design = OpenCgraDesign(
    width=2, height=1, contexts=4, data_width=16, data_mem_size=8,
    data_preload=(7, -1),
  )
  decisions = (
    _decision(
      "add-node", "tile_0_0.fu", "ADD_CONST_in2", 1,
      {"constValue": -3},
    ),
    _decision("add-node", "tile_0_0.crossbar", "in4_to_out3", 1),
    _decision("add-node", "tile_0_0.channel_east", "bypass", 1),
    _decision("add-node", "tile_1_0.crossbar", "in2_to_out4", 1),
  )
  program = design.lower_mapping(_package(design, decisions))
  native = program.native_controls(design.CtrlType)
  word = native[0][1]
  assert int(word.ctrl) == 25
  assert [int(item) for item in word.fu_in] == [3, 0, 0, 0]
  assert int(word.outport[3]) == 5
  assert program.constant_preloads[0] == (0xFFFD,)
  assert program.constants[0].semantic_value == -3
  assert program.constants[0].node == "add-node"
  assert program.data_preload == (7, 0xFFFF)
  writes = program.control_writes(design.CtrlType, design.AddrType)
  assert int(writes[0][1][0]) == 1


# Symbolic form of the repository's native 4x4 FIR schedule. Route entries are
# destination -> (crossbar source, stable DFG value owner).
_FIR_SCHEDULE = (
  (1, 1, 0, None, None, None, {
    0: (3, "0"), 5: (2, "5"), 6: (3, "0"),
  }, ()),
  (2, 1, 0, "0", "PHI_CONST_in0", {"constValue": 0}, {
    2: (4, "0"), 4: (4, "0"),
  }, ()),
  (1, 2, 0, "7", "ADD_in0_in1", None, {3: (4, "7")}, ()),
  (2, 2, 0, None, None, None, {4: (2, "7")}, ()),
  (0, 1, 1, None, None, None, {4: (3, "2")}, ()),
  (1, 1, 1, "2", "ADD_CONST_in2", {"constValue": 10}, {
    2: (4, "2"),
  }, ()),
  (2, 1, 1, "8", "ADD_CONST_in0", {"constValue": 1}, {
    0: (4, "8"), 4: (4, "8"),
  }, ()),
  (1, 2, 1, None, None, None, {5: (3, "1"), 6: (1, "0")}, ()),
  (2, 2, 1, "1", "PHI_CONST_in0", {"constValue": 3}, {
    2: (4, "1"), 4: (1, "8"),
  }, ()),
  (0, 1, 2, "3", "LD_in0", None, {3: (4, "3")}, ()),
  (1, 1, 2, None, None, None, {4: (2, "3")}, ()),
  (2, 1, 2, None, None, None, {5: (0, "9")}, ()),
  (0, 2, 2, None, None, None, {4: (3, "4")}, ()),
  (1, 2, 2, "4", "ADD_CONST_in2", {"constValue": 0}, {
    2: (4, "4"),
  }, ()),
  (2, 2, 2, "9", "EQ_CONST_in0", {"constValue": 0}, {
    1: (4, "9"),
  }, ()),
  (0, 1, 3, None, None, None, {3: (0, "5")}, ()),
  (1, 1, 3, "6", "MUL_in0_in1", None, {0: (4, "6")}, ()),
  (2, 1, 3, "10", "BRH_in1", None, {0: (4, "10")}, ((4, "10"),)),
  (0, 2, 3, "5", "LD_in0", None, {1: (4, "5")}, ()),
  (1, 2, 3, None, None, None, {4: (1, "6")}, ()),
  (2, 2, 3, None, None, None, {}, ((1, "10"),)),
)
_DIRECTIONS = ("north", "south", "west", "east")


def _fir_mapping(design):
  decisions = []
  for (
    x, y, context, exec_node, operation, binds, routes, predicate_inputs,
  ) in _FIR_SCHEDULE:
    time = context if context >= 2 else context + design.contexts
    prefix = f"tile_{x}_{y}"
    if operation is not None:
      decisions.append(_decision(
        exec_node, prefix + ".fu", operation, time, binds,
      ))
    for destination, (source, node) in routes.items():
      decisions.append(_decision(
        node, prefix + ".crossbar", f"in{source}_to_out{destination}", time,
      ))
      if destination < 4:
        channel = prefix + ".channel_" + _DIRECTIONS[destination]
        channel_template = "bypass" if source >= 4 else "buffer"
      else:
        channel = prefix + f".channel_fu{destination - 4}"
        channel_template = "buffer"
      decisions.append(_decision(node, channel, channel_template, time))
    for source, node in predicate_inputs:
      decisions.append(_decision(
        node, prefix + ".crossbar", f"in{source}_to_predicate", time,
      ))
      delay = 1 if (x, y) == (2, 1) else 2
      decisions.append(_decision(
        node, prefix + ".predicate_register", f"hold{delay}", time,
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
