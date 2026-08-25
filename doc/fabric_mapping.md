# Grail mapping boundary

`fabric.OpenCgraDesign` is the authority for one native OpenCGRA instance. Its
parameters construct `CGRARTL`, produce the structural `cgra-fabric/1`
document, define `CtrlType`, and lower a matching `cgra-mapping/1` package.
Callers cannot override the RTL dimensions, context memory, data width, memory
depth, FU list, or preload image independently.

```python
from OpenCGRA.fabric import MappingPackage, OpenCgraDesign

design = OpenCgraDesign(
  width=4, height=4, contexts=4, data_width=16,
  data_mem_size=100, data_preload=(5,) * 100,
)
design.write_fabric("opencgra-fabric.json")
program = design.lower_mapping(MappingPackage.read("mapping.json"))
rtl = design.rtl(program)
writes = program.control_writes(design.CtrlType, design.AddrType)
```

`writes[tile]` contains `(control-memory address, CtrlType)` pairs for the
existing `recv_waddr`/`recv_wopt` loader ports. `design.rtl(program)` installs
the program's constant queues and the design-owned `DataMemRTL` preload.
`packed_controls` is available for inspection, but only `ControlWord.to_ctrl`
owns the native bitstruct conversion.

## Declared hardware

Each tile exposes one `FlexibleFuRTL`, its 6-input/8-output `CrossbarRTL`, four
mesh channels, four FU-input channels, and one predicate `RegisterRTL`. Mesh
neighbors follow native north/south/west/east wiring. Boundary receive pins and
sends are terminated exactly as in `CGRARTL`; therefore mapping packages with
external I/O records are rejected. Column 0 owns the `MemUnitRTL` connections
to the shared, height-port `DataMemRTL`; memory operations are absent from all
other tile FU types.

Native FU input selection is explicit in stable template IDs such as
`ADD_in0_in1` and `ADD_CONST_in2`. The declared contracts cover every operation
implemented by the selectable single, double, and triple FU classes:

- arithmetic and logic: `PAS`, `ADD`, `ADD_CONST`, `INC`, `SUB`, `MUL`,
  `MUL_CONST`, `DIV`, `AND`, `OR`, `XOR`, `NOT`, `LLS`, and `LRS`;
- compare/control: `EQ`, `EQ_CONST`, native `LE` (semantic `LT`), `PHI`,
  `PHI_CONST`, `SEL`, `BRH`, `BRH_START`, and `RET`;
- memory: `LD`, `LD_CONST`, and `STR` on column 0;
- fused native units: `MUL_ADD`, `MUL_CONST_ADD`, `MUL_SUB`, `MUL_LLS`,
  `MUL_LRS`, `MUL_ADD_LLS`, `MUL_SUB_LLS`, and `MUL_SUB_LRS` when their owning
  RTL class is present in `fu_components`.

Operations are combinational at the FU boundary. Normal `ChannelRTL` traversal
has one-cycle latency and two-entry storage. The native zero-cycle bypass is
declared only for FU-output-to-mesh routes; inconsistent channel/crossbar
choices fail during lowering. Predicate captures are explicit crossbar routes,
and `holdN` predicate-register decisions must deliver state to every predicated
`PHI` execution.

## Lowering rules

The reader requires the exact `cgra-mapping/1` key set, target-issued instance
and template IDs, a nonempty stable DFG `node` on every decision, absolute
nonnegative times, decimal-string binds, matching fingerprint, and matching
declared context capacity. Execution decisions name the mapped node; route and
storage decisions name the logical source/value owner. `CtrlMemRTL` rotates its
full physical depth and has no active-context register, so `mapping.ii` must
equal `design.contexts`; absolute times are folded only after validation.

The schema supports explicitly sourced direct binds, but OpenCGRA execution
templates do not use them. Native immediate operand capabilities are declared
only as input-specific `immediates`, so Grail resolves them from literal operand
nodes rather than treating the mapped arithmetic node as a literal.


Execution decisions set native `ctrl`, `predicate`, and `fu_in` fields. PHI
templates expose the native predicate pin as a routable input dependency.
Crossbar routes set `outport`; predicate captures set `predicate_in`. An FU
output route must originate at a matching execution and a semantic output that
the selected template actually exposes. Crossbar and channel/storage decisions
on one path must retain the same logical owner. Mesh bypasses must reach the
opposite neighbor input at the same absolute time; buffered channels reach it
one time later, and terminated-boundary channels are rejected. Native stores
always select address input 0 while write data may use any other FU input.
Multiple symbolic decisions that write different values to one native
field/context are rejected.

Immediate values remain signed semantic integers and retain their DFG node
association in the lowered program. The target masks values only when forming
its native queue and orders that queue by actual FU-output dequeue events in
absolute mapping time, not by physical control-slot number. Unsupported IDs,
missing or extra binds, impossible bypasses, logical-owner mismatches, orphan
predicate storage, nonempty I/O, context mismatch, and preload overflow all
fail before RTL construction or execution.

Controllers, launch duration (`control_steps`), loader handshakes, control
addresses, and packed control bits remain OpenCGRA-private and are not emitted
as schedulable fabric resources.
