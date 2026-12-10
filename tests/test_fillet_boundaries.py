"""Fillet extensions on a continuous edge must stay selectable and parametric."""
from dataclasses import replace

import pytest
from OCC.Core.BRepCheck import BRepCheck_Analyzer
from OCC.Core.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCC.Core.gp import gp_Pnt

from cadastrophe.core.boss import fuse_boss
from cadastrophe.core.boundary_cleanup import restore_straight_boundaries
from cadastrophe.core.feature_model import EdgeParameters, EvaluationResult, Operation, ResultStatus
from cadastrophe.core.native_naming import NamingTrace, capture, descriptor, resolve, static_topology
from cadastrophe.core.operation_effects import checked_solids
from cadastrophe.core.topology_refs import TopologyReference
from plugins.modeling.edge_geometry import apply_edges, edge_reference, edges_of
from test_primitives import volume


def test_fillet_rejoins_straight_extensions_and_allows_named_fillet_on_both_sides():
    disk = BRepPrimAPI_MakeCylinder(15., 4.).Shape()
    handle = BRepPrimAPI_MakeBox(gp_Pnt(-3., -12., 4.), 6., 24., 7.).Shape()
    base = fuse_boss(disk, handle).shape
    topology = static_topology(base)

    def foot_rims(shape):
        return tuple(e for e in edges_of(shape)
                     if (d := descriptor(e, "Edge"))[0] == 0 and d[3] == d[6] == 4.
                     and d[1] == d[4] and abs(d[1]) == 3.)

    def parameters(shape, edges, topology):
        return EdgeParameters(tuple(edge_reference(shape, e) for e in edges), size=2.,
                              references=tuple(capture(shape, e, "Edge", topology) for e in edges))

    ends = tuple(e for e in edges_of(base)
                 if (d := descriptor(e, "Edge"))[0] == 0 and d[3] == d[6] == 4.
                 and d[2] == d[5] and abs(d[2]) == 12.)
    assert len(ends) == 2
    long_refs = tuple(capture(base, e, "Edge", topology) for e in foot_rims(base))
    maker = BRepFilletAPI_MakeFillet(base)
    for edge in ends:
        maker.Add(2., edge)
    maker.Build()
    assert maker.IsDone()
    raw, = checked_solids(maker.Shape())
    raw_rims = foot_rims(raw)
    assert len(raw_rims) == 6

    trace = NamingTrace("foot-fillet", EvaluationResult(ResultStatus.READY, base, topology=topology))
    fixed = apply_edges(base, Operation.FILLET, parameters(base, ends, topology), topology=topology, trace=trace)
    assert BRepCheck_Analyzer(fixed, True).IsValid()
    assert volume(fixed) == pytest.approx(volume(raw))
    rims = foot_rims(fixed)
    assert len(rims) == 2
    assert {descriptor(e, "Edge")[2::3] for e in rims} == {(-14., 14.)}
    for ref in long_refs:
        assert any(resolve(fixed, ref, trace.topology).IsSame(e) for e in rims)
    result = apply_edges(fixed, Operation.FILLET, parameters(fixed, rims, trace.topology), topology=trace.topology)
    assert BRepCheck_Analyzer(result, True).IsValid()
    assert volume(result) > volume(fixed)  # Concave fillets add material.

    # A resolved name on one of the split pieces protects that entire side.
    fragment = raw_rims[0]
    named = replace(static_topology(raw), boundary_aliases=(("Edge", ("prior-fragment",), fragment),))
    retained, history = restore_straight_boundaries(base, maker, raw, topology=named)
    assert history is not None
    assert len(foot_rims(retained)) == 4
    ref = TopologyReference("Edge", ("prior-fragment",))
    final = next(e for e in foot_rims(retained) if descriptor(e, "Edge") == descriptor(fragment, "Edge"))
    assert resolve(raw, ref, named).IsSame(fragment)
    retained_trace = NamingTrace("cleanup", EvaluationResult(ResultStatus.READY, raw, topology=named))
    retained_trace.operation(history, (raw,), retained, preserve_boundaries=True)
    assert resolve(retained, ref, retained_trace.topology).IsSame(final)
