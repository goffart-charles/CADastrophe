"""X6 real native cuts and directional extent, independent of widgets."""
from math import pi

import pytest
from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCC.Core.BRep import BRep_Builder
from OCC.Core.BRepCheck import BRepCheck_Analyzer
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCC.Core.BRepTools import BRepTools_ShapeSet
from OCC.Core.TopAbs import TopAbs_SOLID
from OCC.Core.TopoDS import TopoDS_Shape, TopoDS_Compound
from OCC.Core.gp import gp_Ax2, gp_Dir, gp_Pln, gp_Pnt

from cadastrophe.core.cut import cut_solid, through_all_depth
from cadastrophe.core.extrusion import extrude_face
from cadastrophe.geometry import WorkPlane
from plugins.sketch.model import Circle, Vec2
from test_extrusion import FRAMES, profile


def block(height=20):
    return BRepPrimAPI_MakeBox(100., 60., float(height)).Shape()


def cylinder(depth, *, x=50, y=30, z=20, inward=True):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, z), gp_Dir(0, 0, -1 if inward else 1)), 10., depth).Shape()


@pytest.mark.parametrize("depth", [1e-4, 5., 20., 30.])
def test_pocket_and_through_hole_volume_native_validity_and_unchanged_sources(depth):
    base, tool = block(), cylinder(depth)
    before = [BRepTools_ShapeSet.WriteToString(shape, True) for shape in (base, tool)]
    result = cut_solid(base, tool)
    assert result.success, result.message
    removed = 100*pi*min(depth, 20)
    assert result.volume == pytest.approx(120000-removed)
    assert result.removed_volume == pytest.approx(removed, rel=1e-6)
    assert result.shape.ShapeType() == TopAbs_SOLID and BRepCheck_Analyzer(result.shape).IsValid()
    assert result.base_faces
    assert [BRepTools_ShapeSet.WriteToString(shape, True) for shape in (base, tool)] == before


@pytest.mark.parametrize("tool", [cylinder(5., x=300), cylinder(5., inward=False), cylinder(5., x=110)])
def test_disjoint_wrong_direction_and_tangency_have_no_removal(tool):
    result = cut_solid(block(), tool)
    assert not result.success and result.shape is None
    assert result.diagnostics[0].code == "no_removed_material"


@pytest.mark.parametrize("whole", [False, True])
def test_cut_cannot_split_or_delete_the_entire_body(whole):
    tool = (BRepPrimAPI_MakeBox(gp_Pnt(-10, -10, -10), 120., 80., 40.).Shape() if whole else
            BRepPrimAPI_MakeBox(gp_Pnt(45, -10, -10), 10., 80., 40.).Shape())
    result = cut_solid(block(), tool)
    assert not result.success and result.shape is None
    assert result.diagnostics[0].code == ("empty_result" if whole else "split_result")


@pytest.mark.parametrize("invalid", [None, object(), TopoDS_Shape()])
def test_invalid_shapes(invalid):
    assert not cut_solid(invalid, cylinder(5.)).success
    assert not cut_solid(block(), invalid).success


@pytest.mark.parametrize("tolerance", [0, -1, True, float("nan"), float("inf")])
def test_invalid_tolerance(tolerance):
    result = cut_solid(block(), cylinder(5.), tolerance=tolerance)
    assert not result.success and result.diagnostics[0].code == "invalid_tolerance"


@pytest.mark.parametrize("height", [20, 100, 10000])
@pytest.mark.parametrize("axis,origin,reverse", [((0, 0, -1), (50, 30, 0), True),
    ((0, 0, 1), (50, 30, -10), False), ((1, 0, 0), (0, 30, 0), False),
    ((0, 1, 0), (50, 0, 0), False), ((1, 1, 1), (0, 0, 0), False)])
def test_through_all_uses_direction_and_current_target_bounds(height, axis, origin, reverse):
    face = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(*origin), gp_Dir(*axis)), -1., 1., -1., 1.).Face()
    depth = through_all_depth(block(height), face, reversed=reverse)
    normal = gp_Dir(*axis).Coord()
    sign = -1 if reverse else 1
    far = max(sum((p[i]-origin[i])*normal[i]*sign for i in range(3))
              for p in ((x, y, z) for x in (0, 100) for y in (0, 60) for z in (0, height)))
    assert depth > far and depth < far+max(height, 100)*1e-4


def test_through_all_rejects_target_behind_start_plane():
    face = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(50, 30, 20), gp_Dir(0, 0, 1)), -1., 1., -1., 1.).Face()
    with pytest.raises(ValueError, match="inversez"):
        through_all_depth(block(), face)


def test_multi_region_tool_is_cut_as_one_feature():
    tool, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(tool)
    builder.Add(tool, cylinder(5., x=25))
    builder.Add(tool, cylinder(5., x=75))
    result = cut_solid(block(), tool)
    assert result.success, result.message
    assert result.volume == pytest.approx(120000-1000*pi)


def test_multi_region_tool_cannot_hide_a_stray_face():
    tool, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(tool)
    builder.Add(tool, cylinder(5.))
    face = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(50, 30, 20), gp_Dir(0, 0, 1)), -1., 1., -1., 1.).Face()
    builder.Add(tool, face)
    result = cut_solid(block(), tool)
    assert not result.success and result.diagnostics[0].code == "invalid_input"


def test_successive_cuts_remove_coplanar_partitions_and_keep_both_chamfer_edges():
    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut
    from cadastrophe.core.boss import fuse_boss
    from cadastrophe.core.feature_model import EdgeParameters, EvaluationResult, Operation, ResultStatus
    from cadastrophe.core.native_boolean import build_boolean
    from cadastrophe.core.native_naming import NamingTrace, capture, descriptor, resolve, static_topology, subshapes
    from cadastrophe.core.operation_effects import checked_solids
    from cadastrophe.core.planar_seams import planar_partition_edges
    from plugins.modeling.edge_geometry import apply_edges, edge_reference
    from test_primitives import volume

    def box(x, y, z, width, length, height):
        return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), width, length, height).Shape()

    base = fuse_boss(box(0, -15, 0, 30, 30, 5), box(8, -10, 5, 17, 20, 20)).shape
    raw = cleaned = base
    raw_topology = cleaned_topology = static_topology(base)
    for index, y in enumerate((-14, 0)):
        tool = box(5, y, 5, 15, 14, 14)

        def trace_for(previous, topology):
            trace = NamingTrace(f"cut{index}", EvaluationResult(ResultStatus.READY, previous, topology=topology))
            trace.known.append((tool, static_topology(tool, f"tool{index}")))
            return trace

        source = raw
        raw_trace = trace_for(source, raw_topology)
        builder = build_boolean(BRepAlgoAPI_Cut, source, tool)
        raw, = checked_solids(builder.Shape())
        raw_trace.operation(builder, (source, tool), raw)
        raw_topology = raw_trace.topology
        seams, contours = planar_partition_edges(raw)
        assert seams

        trace = trace_for(cleaned, cleaned_topology)
        cut = cut_solid(cleaned, tool, trace=trace)
        assert cut.success, cut.message
        cleaned, cleaned_topology = cut.shape, trace.topology
        assert cut.volume == pytest.approx(11300-1680*(index+1))
        assert volume(cleaned) == pytest.approx(volume(raw))
        assert BRepCheck_Analyzer(cleaned, True).IsValid()
        assert not planar_partition_edges(cleaned)[0]
        assert len(subshapes(cleaned, "Edge")) == len(contours)
        assert all(any(face.IsSame(f) for f in subshapes(cleaned, "Face")) for face in cut.base_faces)

    bounds = ((0, 20, -10, 19, 20, 0, 19), (0, 20, 0, 19, 20, 10, 19))
    refs, legacy = [], []
    for box_key in bounds:
        edge, = (e for e in subshapes(raw, "Edge") if descriptor(e, "Edge") == box_key)
        ref = capture(raw, edge, "Edge", raw_topology)
        assert sum(set(ref.labels) <= set(cleaned_topology.labels(e, "Edge"))
                   for e in subshapes(cleaned, "Edge")) > 1
        retained = resolve(cleaned, ref, cleaned_topology)
        assert descriptor(retained, "Edge") == box_key
        assert resolve(cleaned, capture(cleaned, retained, "Edge", cleaned_topology), cleaned_topology).IsSame(retained)
        refs.append(ref)
        legacy.append(edge_reference(raw, edge))
    params = EdgeParameters(edges=tuple(legacy), references=tuple(refs), size=1.)
    expected = apply_edges(raw, Operation.CHAMFER, params, topology=raw_topology)
    result = apply_edges(cleaned, Operation.CHAMFER, params, topology=cleaned_topology)
    assert BRepCheck_Analyzer(result, True).IsValid()
    assert volume(result) == pytest.approx(volume(expected))
    assert not planar_partition_edges(result)[0]


@pytest.mark.parametrize("cut_bottom", [5., 4.])
def test_cut_rejoins_only_an_intact_circular_boundary(cut_bottom):
    from dataclasses import replace
    from math import tau
    from OCC.Core.BRep import BRep_Tool
    from OCC.Core.BRepAdaptor import BRepAdaptor_Curve
    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCC.Core.GeomAbs import GeomAbs_Circle
    from OCC.Core.TopoDS import topods
    from cadastrophe.core.boss import fuse_boss
    from cadastrophe.core.circular_boundaries import restore_circular_boundaries
    from cadastrophe.core.feature_model import EvaluationResult, ResultStatus
    from cadastrophe.core.native_boolean import build_boolean
    from cadastrophe.core.native_naming import NamingTrace, capture, resolve, static_topology, subshapes
    from cadastrophe.core.operation_effects import checked_solids
    from cadastrophe.core.planar_seams import unify_planar_partitions
    from cadastrophe.core.topology_refs import TopologyReference
    from test_primitives import volume

    def rim(shape, z):
        result = []
        for item in subshapes(shape, "Edge"):
            edge = topods.Edge(item)
            curve = BRepAdaptor_Curve(edge)
            if curve.GetType() == GeomAbs_Circle:
                circle = curve.Circle()
                if circle.Radius() == pytest.approx(15.) and circle.Location().Z() == pytest.approx(z):
                    result.append((edge, curve.LastParameter() - curve.FirstParameter()))
        return result

    disk = BRepPrimAPI_MakeCylinder(15., 5.).Shape()
    boss = BRepPrimAPI_MakeBox(gp_Pnt(-4, -2, 5), 14., 4., 25.).Shape()
    base = fuse_boss(disk, boss).shape
    tool = BRepPrimAPI_MakeBox(gp_Pnt(3.5, -20, cut_bottom), 6.6, 20., 21.).Shape()
    builder = build_boolean(BRepAlgoAPI_Cut, base, tool)
    raw, = checked_solids(builder.Shape())
    raw_rim = rim(raw, 5.)
    assert len(raw_rim) > 1
    topology = static_topology(base)
    trace = NamingTrace("cut", EvaluationResult(ResultStatus.READY, base, topology=topology))
    lower_before, = rim(base, 0.)
    lower_ref = capture(base, lower_before[0], "Edge", topology)
    result = cut_solid(base, tool, trace=trace)
    assert result.success, result.message
    assert BRepCheck_Analyzer(result.shape, True).IsValid()
    assert volume(result.shape) == pytest.approx(volume(raw))
    lower, = rim(result.shape, 0.)
    assert BRep_Tool.IsClosed(lower[0]) and lower[1] == pytest.approx(tau)
    assert resolve(result.shape, lower_ref, trace.topology).IsSame(lower[0])
    top_rim = rim(result.shape, 5.)
    if cut_bottom == 5.:
        assert sum(span for _, span in raw_rim) == pytest.approx(tau)
        upper, = top_rim
        assert BRep_Tool.IsClosed(upper[0]) and upper[1] == pytest.approx(tau)
        upper_ref = capture(result.shape, upper[0], "Edge", trace.topology)
        assert upper_ref.labels and resolve(result.shape, upper_ref, trace.topology).IsSame(upper[0])

        planar, refinement = unify_planar_partitions(raw)
        fragment = rim(planar, 5.)[0][0]
        named = replace(static_topology(planar), boundary_aliases=(("Edge", ("prior-fragment",), fragment),))
        retained, history = restore_circular_boundaries(base, builder, planar, refinement=refinement, topology=named)
        assert history is None and retained.IsSame(planar)
        assert resolve(retained, TopologyReference("Edge", ("prior-fragment",)), named).IsSame(fragment)
    else:
        assert sum(span for _, span in raw_rim) < tau
        assert sorted(span for _, span in top_rim) == pytest.approx(sorted(span for _, span in raw_rim))


@pytest.mark.parametrize("frame", FRAMES)
def test_cut_through_all_on_arbitrary_oriented_and_translated_planes(frame):
    base = extrude_face(profile(frame), 20)
    top = WorkPlane("Face orientée", frame.origin+frame.normal*20, frame.u, frame.v)
    face = profile(top, curves=(Circle(Vec2(50, 30), 5),))
    extent = through_all_depth(base.shape, face, reversed=True)
    tool = extrude_face(face, extent, reversed=True)
    assert tool.success
    result = cut_solid(base.shape, tool.shape)
    assert result.success, result.message
    assert result.volume == pytest.approx(120000-500*pi)
