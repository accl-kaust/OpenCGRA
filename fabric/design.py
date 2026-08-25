"""One authority constructs OpenCGRA RTL, fabric ABI, and native controls."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional, Union

from pymtl3 import mk_bits

from ..lib.messages import mk_ctrl, mk_data, mk_predicate
from .components import (
  COMPONENT_OPERATIONS,
  DEFAULT_FU_COMPONENTS,
  MEMORY_COMPONENT,
  RtlFactory,
  channel_spec,
  compute_encoder,
  compute_spec,
  crossbar_spec,
  memory_column_spec,
  predicate_register_spec,
)
from .mapping import MappingPackage
from .model import ComponentSpec, FabricError
from .program import ConstantRecord, ControlWord, NativeProgram

FABRIC_SCHEMA = "cgra-fabric/1"
_DIRECTIONS = (
  ("north", 0, 1, "south"),
  ("south", 0, -1, "north"),
  ("west", -1, 0, "east"),
  ("east", 1, 0, "west"),
)
_OPPOSITE_INPUT = (1, 0, 3, 2)
_ROUTE = re.compile(r"^in([0-9]+)_to_out([0-9]+)$")
_PREDICATE_ROUTE = re.compile(r"^in([0-9]+)_to_predicate$")
_HOLD = re.compile(r"^hold([1-9][0-9]*)$")


@dataclass(frozen=True)
class _Instance:
  spec: ComponentSpec
  tile: Optional[int]
  kind: str
  encoder: Optional[Callable] = None
  channel_destination: Optional[int] = None


class OpenCgraDesign:
  """Exact structural and native-programming authority for ``CGRARTL``."""

  num_fu_inputs = 4
  num_fu_outputs = 2
  num_mesh_ports = 4
  num_xbar_inputs = 6
  num_xbar_outputs = 8

  def __init__(
    self,
    width=4,
    height=4,
    contexts=4,
    data_width=16,
    data_mem_size=100,
    control_steps=100,
    fu_components=DEFAULT_FU_COMPONENTS,
    data_preload=None,
  ):
    for name, value in (
      ("width", width),
      ("height", height),
      ("contexts", contexts),
      ("data_width", data_width),
      ("data_mem_size", data_mem_size),
      ("control_steps", control_steps),
    ):
      if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise FabricError(f"{name} must be a positive integer")
    if contexts < 2:
      raise FabricError("contexts must be at least 2 for CtrlMemRTL")
    if data_mem_size < 2:
      raise FabricError("data_mem_size must be at least 2 for DataMemRTL")
    if control_steps < contexts:
      raise FabricError("control_steps must cover at least one complete context rotation")
    components = tuple(fu_components)
    if not components or len(components) != len(set(components)):
      raise FabricError("fu_components must be nonempty and contain no duplicates")
    unknown = sorted(set(components) - set(COMPONENT_OPERATIONS))
    if unknown:
      raise FabricError(f"unsupported OpenCGRA FU components: {unknown}")
    if MEMORY_COMPONENT not in components:
      raise FabricError("native TileRTL requires MemUnitRTL in fu_components")

    if data_preload is not None:
      if not isinstance(data_preload, (tuple, list)):
        raise FabricError("data_preload must be a sequence of integers or None")
      if len(data_preload) > data_mem_size:
        raise FabricError("data_preload exceeds DataMemRTL depth")
      for index, value in enumerate(data_preload):
        if isinstance(value, bool) or not isinstance(value, int):
          raise FabricError(f"data_preload[{index}] must be an integer")

    self.width = width
    self.height = height
    self.contexts = contexts
    self.data_width = data_width
    self.data_mem_size = data_mem_size
    self.control_steps = control_steps
    self.fu_components = components
    self.address_width = (data_mem_size - 1).bit_length()
    mask = (1 << data_width) - 1
    self._data_preload = (
      None if data_preload is None else tuple(value & mask for value in data_preload)
    )

    self.DataType = mk_data(data_width, 1)
    self.PredicateType = mk_predicate(1, 1)
    self.CtrlType = mk_ctrl(
      self.num_fu_inputs, self.num_xbar_inputs, self.num_xbar_outputs,
    )
    self.AddrType = mk_bits((contexts - 1).bit_length())
    self._document, self._instances = self._compose()
    self.fingerprint = self._fingerprint(self._document)
    self._document["meta"]["fingerprint"] = self.fingerprint

  @staticmethod
  def _type_id(spec):
    wire = json.dumps(spec.to_wire(), sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(wire.encode()).hexdigest()[:12]
    name = re.sub(r"[^A-Za-z0-9_.]", "_", spec.name).lower()
    return f"{name}_{digest}"

  @staticmethod
  def _fingerprint(document):
    structural = {
      key: value for key, value in document.items() if key not in ("meta", "tech")
    }
    canonical = json.dumps(
      structural, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()

  def _compose(self):
    full_fu = compute_spec(
      self.fu_components,
      self.data_width,
      self.address_width,
      self.num_fu_inputs,
      self.num_fu_outputs,
    )
    interior_components = tuple(
      component for component in self.fu_components if component != MEMORY_COMPONENT
    )
    interior_fu = compute_spec(
      interior_components,
      self.data_width,
      self.address_width,
      self.num_fu_inputs,
      self.num_fu_outputs,
    )
    full_fu_encoder = compute_encoder(full_fu, self.data_width)
    interior_fu_encoder = compute_encoder(interior_fu, self.data_width)
    crossbar = crossbar_spec(
      self.num_xbar_inputs, self.num_xbar_outputs, self.data_width,
    )
    mesh_channel = channel_spec(self.data_width, allow_bypass=True)
    fu_channel = channel_spec(self.data_width, allow_bypass=False)
    predicate_register = predicate_register_spec(self.contexts)
    memory = memory_column_spec(
      self.height, self.address_width, self.data_width, self.data_mem_size,
    )
    specs = (
      full_fu, interior_fu, crossbar, mesh_channel, fu_channel,
      predicate_register, memory,
    )
    types = {self._type_id(spec): spec.to_wire() for spec in specs}
    instances = []
    runtime = {}
    nets = []

    def add(
      instance_id, spec, tile, kind, attrs=None, encoder=None,
      channel_destination=None,
    ):
      instances.append({
        "id": instance_id,
        "type": self._type_id(spec),
        "attrs": attrs or {},
      })
      runtime[instance_id] = _Instance(
        spec, tile, kind, encoder, channel_destination,
      )

    direction_index = {name: index for index, (name, _, _, _) in enumerate(_DIRECTIONS)}
    for y in range(self.height):
      for x in range(self.width):
        tile = y * self.width + x
        prefix = f"tile_{x}_{y}"
        attrs = {"x": x, "y": y, "tile": tile}
        tile_fu = full_fu if x == 0 else interior_fu
        tile_encoder = full_fu_encoder if x == 0 else interior_fu_encoder
        add(prefix + ".fu", tile_fu, tile, "fu", attrs, tile_encoder)
        add(prefix + ".crossbar", crossbar, tile, "crossbar", attrs)
        add(
          prefix + ".predicate_register", predicate_register, tile,
          "predicate_register", attrs,
        )
        nets.extend((
          {
            "w": 1,
            "pins": [
              prefix + ".crossbar.predicate",
              prefix + ".predicate_register.in",
            ],
          },
          {
            "w": 1,
            "pins": [
              prefix + ".predicate_register.out",
              prefix + ".fu.predicate",
            ],
          },
        ))
        for output in range(self.num_fu_outputs):
          nets.append({
            "w": self.data_width,
            "pins": [
              f"{prefix}.fu.out{output}",
              f"{prefix}.crossbar.in{self.num_mesh_ports + output}",
            ],
          })
        for destination, (direction, dx, dy, opposite) in enumerate(_DIRECTIONS):
          nx, ny = x + dx, y + dy
          channel_id = prefix + ".channel_" + direction
          channel_attrs = dict(attrs)
          channel_attrs.update({
            "direction": direction,
            "boundary": not (0 <= nx < self.width and 0 <= ny < self.height),
          })
          add(
            channel_id, mesh_channel, tile, "channel", channel_attrs,
            channel_destination=destination,
          )
          nets.append({
            "w": self.data_width,
            "pins": [
              f"{prefix}.crossbar.out{destination}", channel_id + ".in",
            ],
          })
          if 0 <= nx < self.width and 0 <= ny < self.height:
            nets.append({
              "w": self.data_width,
              "pins": [
                channel_id + ".out",
                f"tile_{nx}_{ny}.crossbar.in{direction_index[opposite]}",
              ],
            })
        for input_index in range(self.num_fu_inputs):
          destination = self.num_mesh_ports + input_index
          channel_id = f"{prefix}.channel_fu{input_index}"
          add(
            channel_id, fu_channel, tile, "channel", attrs,
            channel_destination=destination,
          )
          nets.extend((
            {
              "w": self.data_width,
              "pins": [f"{prefix}.crossbar.out{destination}", channel_id + ".in"],
            },
            {
              "w": self.data_width,
              "pins": [channel_id + ".out", f"{prefix}.fu.in{input_index}"],
            },
          ))

    memory_id = "memory_column_0"
    add(
      memory_id, memory, None, "memory", {"column": 0, "depth": self.data_mem_size},
    )
    for row in range(self.height):
      prefix = f"tile_0_{row}.fu"
      for suffix, width in (
        ("raddr", self.address_width),
        ("rdata", self.data_width),
        ("waddr", self.address_width),
        ("wdata", self.data_width),
      ):
        nets.append({
          "w": width,
          "pins": [f"{prefix}.mem_{suffix}", f"{memory_id}.{suffix}{row}"],
        })

    document = {
      "schema": FABRIC_SCHEMA,
      "meta": {
        "generator": "OpenCGRA",
        "name": "opencgra",
        "context_count": self.contexts,
        "data_width": self.data_width,
      },
      "types": dict(sorted(types.items())),
      "instances": sorted(instances, key=lambda item: item["id"]),
      "nets": sorted(nets, key=lambda item: tuple(item["pins"])),
      "attrs": {
        "boundary": "terminated",
        "context_count": self.contexts,
        "data_mem_size": self.data_mem_size,
        "data_width": self.data_width,
        "memory_column": 0,
      },
      "grid": {"rows": self.height, "cols": self.width, "topology": "Mesh"},
    }
    return document, runtime

  def fabric_document(self):
    return json.loads(json.dumps(self._document))

  def write_fabric(self, path: Union[str, Path]):
    path = Path(path)
    with path.open("w", encoding="utf-8") as stream:
      json.dump(self._document, stream, indent=2, sort_keys=True)
      stream.write("\n")
    return path

  def rtl(self, program=None):
    """Construct native ``CGRARTL`` using only this authority's parameters."""
    if program is not None:
      if not isinstance(program, NativeProgram):
        raise TypeError("program must be NativeProgram or None")
      if program.fabric != self.fingerprint:
        raise FabricError("native program targets a different OpenCGRA design")
      if program.context_capacity != self.contexts or program.ii != self.contexts:
        raise FabricError("native program context period conflicts with OpenCGRA design")
      expected_tiles = set(range(self.width * self.height))
      if set(program.controls) != expected_tiles or any(
        len(words) != self.contexts for words in program.controls.values()
      ):
        raise FabricError("native program control image conflicts with OpenCGRA tiles")
      if (
        set(program.constant_preloads) != expected_tiles
        or any(not values for values in program.constant_preloads.values())
      ):
        raise FabricError("native program constant queues are incomplete")
      if program.data_preload != self._data_preload:
        raise FabricError("native program data preload conflicts with OpenCGRA design")
      constant_messages = program.constant_messages(self.DataType)
      preload_const = tuple(
        constant_messages[tile]
        for tile in range(self.width * self.height)
      )
      preload_data = program.data_messages(self.DataType)
    else:
      preload_const = tuple(
        (self.DataType(0, 0),) for _ in range(self.width * self.height)
      )
      preload_data = (
        None if self._data_preload is None
        else tuple(self.DataType(value, 1) for value in self._data_preload)
      )

    factory = RtlFactory("cgra.CGRARTL.CGRARTL").resolve()
    function_unit = RtlFactory("fu.flexible.FlexibleFuRTL.FlexibleFuRTL").resolve()
    fu_list = [RtlFactory(path).resolve() for path in self.fu_components]
    return factory(
      self.DataType,
      self.PredicateType,
      self.CtrlType,
      self.width,
      self.height,
      self.contexts,
      self.data_mem_size,
      self.control_steps,
      function_unit,
      fu_list,
      preload_data,
      preload_const,
    )

  def _blank_control(self):
    return ControlWord(
      fu_in=(0,) * self.num_fu_inputs,
      outport=(0,) * self.num_xbar_outputs,
      predicate_in=(0,) * self.num_xbar_inputs,
    )

  @staticmethod
  def _expected_binds(template):
    return {bind.name for bind in template.binds} | {
      bind for _, bind in template.immediates
    }

  def _validate_storage_paths(self, decisions):
    routes = {}
    executions = {}
    for decision in decisions:
      instance = self._instances[decision.instance]
      if instance.kind != "fu":
        continue
      template = next(
        item for item in instance.spec.templates if item.id == decision.template
      )
      executions[(instance.tile, decision.time)] = (
        decision.node, len(template.outputs),
      )
    input_owners = {}

    def own_input(tile, time, source, node):
      key = (tile, time, source)
      previous = input_owners.get(key)
      if previous is not None and previous != node:
        raise FabricError(
          f"tile {tile} input {source} at time {time} "
          "has multiple logical owners"
        )
      input_owners[key] = node

    def validate_fu_output(tile, time, source, node):
      if source < self.num_mesh_ports:
        return
      execution = executions.get((tile, time))
      if execution is None or execution[0] != node:
        raise FabricError(
          f"tile {tile} output route at time {time} "
          f"has no execution for logical owner {node}"
        )
      output = source - self.num_mesh_ports
      if output >= execution[1]:
        raise FabricError(
          f"tile {tile} execution {node} does not expose output {output}"
        )
    predicate_routes = {}
    holds = {}
    predicated_exec = []
    for decision in decisions:
      instance = self._instances[decision.instance]
      if instance.kind == "crossbar":
        route = _ROUTE.match(decision.template)
        if route is not None:
          source, destination = map(int, route.groups())
          key = (instance.tile, decision.time, destination)
          value = (source, decision.node)
          previous = routes.get(key)
          if previous is not None and previous != value:
            raise FabricError(
              f"tile {instance.tile} route at time {decision.time} "
              f"to output {destination} has multiple logical owners"
            )
          routes[key] = value
          own_input(instance.tile, decision.time, source, decision.node)
          validate_fu_output(
            instance.tile, decision.time, source, decision.node,
          )
        else:
          predicate_route = _PREDICATE_ROUTE.match(decision.template)
          if predicate_route is not None:
            source = int(predicate_route.group(1))
            key = (instance.tile, decision.time)
            previous = predicate_routes.get(key)
            if previous is not None and previous != decision.node:
              raise FabricError(
                f"tile {instance.tile} predicate route at time {decision.time} "
                "has multiple logical owners"
              )
            predicate_routes[key] = decision.node
            own_input(instance.tile, decision.time, source, decision.node)
            validate_fu_output(
              instance.tile, decision.time, source, decision.node,
            )
      elif instance.kind == "predicate_register":
        delay = int(_HOLD.match(decision.template).group(1))
        key = (instance.tile, decision.time)
        value = (decision.time + delay, decision.node)
        previous = holds.get(key)
        if previous is not None and previous != value:
          raise FabricError(
            f"tile {instance.tile} predicate hold at time {decision.time} "
            "has multiple logical owners"
          )
        holds[key] = value
      elif instance.kind == "fu" and decision.template.startswith(("PHI_", "PHI_CONST_")):
        predicated_exec.append((instance.tile, decision.time, decision.template))

    delivered_inputs = {}
    for decision in decisions:
      instance = self._instances[decision.instance]
      if instance.kind != "channel":
        continue
      route = routes.get(
        (instance.tile, decision.time, instance.channel_destination)
      )
      if route is None:
        raise FabricError(
          f"{decision.instance}.{decision.template} has no matching crossbar route"
        )
      source, route_node = route
      if route_node != decision.node:
        raise FabricError(
          f"{decision.instance}.{decision.template} logical owner "
          f"{decision.node} does not match crossbar owner {route_node}"
        )
      if decision.template == "bypass" and source < self.num_mesh_ports:
        raise FabricError(
          f"{decision.instance} bypass requires an FU-output source"
        )
      if (
        decision.template == "buffer"
        and instance.channel_destination < self.num_mesh_ports
        and source >= self.num_mesh_ports
      ):
        raise FabricError(
          f"{decision.instance} buffer conflicts with native FU-output bypass"
        )
      if instance.channel_destination >= self.num_mesh_ports:
        continue
      x = instance.tile % self.width
      y = instance.tile // self.width
      _, dx, dy, _ = _DIRECTIONS[instance.channel_destination]
      nx, ny = x + dx, y + dy
      if not (0 <= nx < self.width and 0 <= ny < self.height):
        raise FabricError(
          f"{decision.instance}.{decision.template} targets a terminated boundary"
        )
      arrival_time = decision.time + (
        0 if decision.template == "bypass" else 1
      )
      neighbor_tile = ny * self.width + nx
      neighbor_input = _OPPOSITE_INPUT[instance.channel_destination]
      neighbor_key = (neighbor_tile, arrival_time, neighbor_input)
      neighbor_owner = input_owners.get(neighbor_key)
      if neighbor_owner is None:
        raise FabricError(
          f"{decision.instance}.{decision.template} has no neighbor crossbar "
          f"consumer at time {arrival_time}"
        )
      if neighbor_owner != decision.node:
        raise FabricError(
          f"{decision.instance}.{decision.template} logical owner "
          f"{decision.node} does not match neighbor crossbar owner "
          f"{neighbor_owner} at time {arrival_time}"
        )
      previous = delivered_inputs.get(neighbor_key, decision.node)
      if previous != decision.node:
        raise FabricError(
          f"tile {neighbor_tile} mesh input {neighbor_input} at time "
          f"{arrival_time} has multiple physical producers"
        )
      delivered_inputs[neighbor_key] = decision.node

    for key, node in input_owners.items():
      _, _, source = key
      if source >= self.num_mesh_ports:
        continue
      delivered_node = delivered_inputs.get(key)
      if delivered_node is None:
        tile, time, _ = key
        raise FabricError(
          f"tile {tile} mesh input {source} at time {time} "
          "has no upstream channel"
        )
      if delivered_node != node:
        tile, time, _ = key
        raise FabricError(
          f"tile {tile} mesh input {source} at time {time} logical owner "
          f"{node} does not match upstream owner {delivered_node}"
        )

    for key, (_, node) in holds.items():
      route_node = predicate_routes.get(key)
      if route_node is None:
        tile, time = key
        raise FabricError(
          f"tile {tile} predicate hold at time {time} has no crossbar predicate capture"
        )
      if route_node != node:
        tile, time = key
        raise FabricError(
          f"tile {tile} predicate hold at time {time} logical owner {node} "
          f"does not match crossbar owner {route_node}"
        )
    delivered = {(tile, output) for (tile, _), (output, _) in holds.items()}
    for tile, time, template in predicated_exec:
      if (tile, time) not in delivered:
        raise FabricError(
          f"tile {tile} {template} at time {time} has no predicate state delivery"
        )

  def _constant_preloads(self, constants, decisions, ii):
    dequeue_slots = {
      tile: {} for tile in range(self.width * self.height)
    }
    for decision in decisions:
      instance = self._instances[decision.instance]
      if instance.kind != "crossbar":
        continue
      route = _ROUTE.match(decision.template)
      if route is None:
        continue
      source = int(route.group(1))
      if source >= self.num_mesh_ports:
        slot = decision.time % ii
        previous = dequeue_slots[instance.tile].get(slot, decision.time)
        dequeue_slots[instance.tile][slot] = min(previous, decision.time)

    by_tile = {
      tile: {} for tile in range(self.width * self.height)
    }
    for record in constants:
      slot = record.time % ii
      if slot not in dequeue_slots[record.tile]:
        raise FabricError(
          f"tile {record.tile} immediate at time {record.time} "
          "has no native constant dequeue"
        )
      previous = by_tile[record.tile].get(slot, record.encoded_value)
      if previous != record.encoded_value:
        raise FabricError(
          f"tile {record.tile} has conflicting constants in slot {slot}"
        )
      by_tile[record.tile][slot] = record.encoded_value

    result = {}
    for tile, assignments in by_tile.items():
      if not assignments:
        result[tile] = (0,)
        continue
      ordered_slots = sorted(
        dequeue_slots[tile], key=dequeue_slots[tile].get,
      )
      result[tile] = tuple(
        assignments.get(slot, 0) for slot in ordered_slots
      )
    return result

  def lower_mapping(self, mapping: Union[MappingPackage, str, Path, Mapping]):
    if isinstance(mapping, (str, Path)):
      mapping = MappingPackage.read(mapping)
    elif isinstance(mapping, Mapping):
      mapping = MappingPackage.from_dict(dict(mapping))
    if not isinstance(mapping, MappingPackage):
      raise TypeError("mapping must be MappingPackage, dict, or JSON path")
    if mapping.fabric != self.fingerprint:
      raise FabricError(
        f"mapping fabric {mapping.fabric} does not match OpenCGRA design {self.fingerprint}"
      )
    if mapping.contexts != self.contexts:
      raise FabricError(
        f"mapping declares {mapping.contexts} contexts; design has {self.contexts}"
      )
    if mapping.ii != self.contexts:
      raise FabricError(
        f"native CtrlMemRTL requires mapping ii to equal {self.contexts}, got {mapping.ii}"
      )
    if mapping.io:
      raise FabricError("OpenCGRA CGRARTL has terminated data boundaries and no mapping I/O pads")

    grouped = {}
    for decision in mapping.decisions:
      instance = self._instances.get(decision.instance)
      if instance is None:
        raise FabricError(f"mapping decision names unknown instance {decision.instance}")
      template = next(
        (item for item in instance.spec.templates if item.id == decision.template),
        None,
      )
      if template is None:
        raise FabricError(
          f"instance {decision.instance} has no template {decision.template}"
        )
      expected_binds = self._expected_binds(template)
      if set(decision.binds) != expected_binds:
        raise FabricError(
          f"{decision.instance}.{decision.template} requires binds "
          f"{sorted(expected_binds)}, got {sorted(decision.binds)}"
        )
      grouped.setdefault(decision.instance, []).append(decision)

    self._validate_storage_paths(mapping.decisions)
    controls = {
      tile: [self._blank_control() for _ in range(mapping.ii)]
      for tile in range(self.width * self.height)
    }
    claims = {
      tile: [dict() for _ in range(mapping.ii)]
      for tile in range(self.width * self.height)
    }
    constants = []

    def claim(instance_id, tile, slot, fields):
      for field, value in fields.items():
        entries = value.items() if isinstance(value, dict) else ((None, value),)
        for index, selected in entries:
          key = (field, index)
          previous = claims[tile][slot].get(key, selected)
          if previous != selected:
            suffix = "" if index is None else f"[{index}]"
            raise FabricError(
              f"{instance_id} slot {slot}: conflicting writes to native field {field}{suffix}"
            )
          claims[tile][slot][key] = selected

    for instance_id, decisions in sorted(grouped.items()):
      instance = self._instances[instance_id]
      if instance.kind == "fu":
        encoded = instance.encoder(tuple(decisions), mapping.ii)
        for slot, fields in encoded.fragments:
          claim(instance_id, instance.tile, slot, fields)
        constants.extend(
          ConstantRecord(node, instance.tile, time, semantic, native)
          for node, time, semantic, native in encoded.constants
        )
      elif instance.kind == "crossbar":
        for decision in decisions:
          route = _ROUTE.match(decision.template)
          if route is not None:
            source, destination = map(int, route.groups())
            fields = {"outport": {destination: source + 1}}
          else:
            source = int(_PREDICATE_ROUTE.match(decision.template).group(1))
            fields = {"predicate_in": {source: 1}}
          claim(instance_id, instance.tile, decision.time % mapping.ii, fields)

    for tile, slots in claims.items():
      for slot, assigned in enumerate(slots):
        fields = {}
        for (field, index), value in assigned.items():
          if index is None:
            fields[field] = value
          else:
            fields.setdefault(field, {})[index] = value
        controls[tile][slot] = controls[tile][slot].merge(
          fields, f"tile {tile} slot {slot}",
        )
    constants = tuple(sorted(
      constants,
      key=lambda item: (item.tile, item.time, item.node, item.encoded_value),
    ))
    return NativeProgram(
      self.fingerprint,
      mapping.ii,
      self.contexts,
      {tile: tuple(words) for tile, words in controls.items()},
      self._constant_preloads(constants, mapping.decisions, mapping.ii),
      self._data_preload,
      constants,
      mapping.io,
    )
