"""Native feature creation, independent extents and exact cap naming."""
from dataclasses import replace
from math import pi

import pytest
from OCC.Core.BRepCheck import BRepCheck_Analyzer
from OCC.Core.BRepClass3d import BRepClass3d_SolidClassifier
from OCC.Core.TopAbs import TopAbs_IN, TopAbs_OUT
from OCC.Core.gp import gp_Pnt

from cadastrophe.core.body_history import result_at
from cadastrophe.core.expressions import Expression
from cadastrophe.core.feature_model import BodyStateRef, ExtrusionParameters, Operation, ResultStatus
from cadastrophe.core.feature_objects import BodyObject
from cadastrophe.core.native_naming import capture, resolve, subshapes
from cadastrophe.core.operation_model import GeometryReference, ReplayParameters
from cadastrophe.core.persistence import load_document, save_document
from test_cut_tool import start_cut
from test_equations import variable
from test_equations_ui import enter
from test_extrusion_start_offset import z_bounds
from test_extrusion_tool import extrusion_system, rectangle, start
from test_feature_edit import edit
from test_parametric_operations import append, plane, profile, system
from test_primitives import volume


def test_add_opposite_direction_preserves_forward_cap_and_drives_only_opposite_cap(extrusion_system, tmp_path):
    window, _, _ = extrusion_system
    doc = window.viewport.document
    source = rectangle(extrusion_system, hole=True)
    doc.set_variables((variable("contre", "7"),))
    tool = start(window, source)
    tool.choose_region(next(outer.id for outer, holes in tool.regions if holes))
    tool.start_offset.setValue(3)
    assert not tool.opposite.enabled.isChecked() and not tool.opposite.depth.isEnabled()
    assert window.tool_sessions.commit(), window.tool_sessions.message
    body = next(obj for obj in doc.objects.values() if isinstance(obj, BodyObject))
    feature_id, = body.features
    ref = BodyStateRef(body.id, feature_id)
    initial = result_at(doc, ref)
    faces = subshapes(initial.shape, "Face")
    start_cap, = (face for face in faces if z_bounds(face) == pytest.approx((3, 3)))
    end_cap, = (face for face in faces if z_bounds(face) == pytest.approx((23, 23)))
    start_ref, end_ref = (capture(initial.shape, cap, "Face", initial.topology) for cap in (start_cap, end_cap))

    tool = edit(window, feature_id)
    tool.opposite.enabled.click()
    enter(tool.opposite.depth, "=contre")
    window.tool_sessions.update_preview()
    assert z_bounds(window.tool_sessions.preview_object.shape) == pytest.approx((-4, 23))
    assert result_at(doc, ref) is initial
    assert window.tool_sessions.commit(), window.tool_sessions.message

    def check(back):
        state = result_at(doc, ref)
        assert state.status is ResultStatus.READY and BRepCheck_Analyzer(state.shape).IsValid()
        assert z_bounds(state.shape) == pytest.approx((3-back, 23))
        assert volume(state.shape) == pytest.approx((6000-100*pi)*(20+back))
        assert z_bounds(resolve(state.shape, end_ref, state.topology)) == pytest.approx((23, 23))
        with pytest.raises(ValueError, match="perdue"):
            resolve(state.shape, start_ref, state.topology)

    check(7)
    assert doc.objects[source.id].sketch == source.sketch
    assert doc.objects[feature_id].expressions[0].target == "opposite_depth"
    doc.set_variables((replace(doc.variables[0], expression=Expression("value", "=9")),))
    check(9)
    doc.history.undo()
    check(7)
    doc.history.redo()
    check(9)
    path = tmp_path / "extrusion-bidirectionnelle.cada"
    save_document(doc, path, registry=window.object_types)
    loaded = load_document(path, registry=window.object_types)
    assert loaded.objects[feature_id].parameters == doc.objects[feature_id].parameters
    assert z_bounds(loaded.objects[body.id].shape) == pytest.approx((-6, 23))
    tool = edit(window, feature_id)
    assert tool.opposite.enabled.isChecked() and tool.opposite.depth.internal_value == pytest.approx(9)
    tool.opposite.enabled.click()
    window.tool_sessions.update_preview()
    assert window.tool_sessions.commit(), window.tool_sessions.message
    assert doc.objects[feature_id].parameters.opposite_condition is None and not doc.objects[feature_id].expressions
    assert z_bounds(doc.objects[body.id].shape) == pytest.approx((3, 23))


def test_cut_opposite_through_all_recalculates_on_target_change_and_can_swap_sides(extrusion_system, tmp_path):
    window, commands, model = extrusion_system
    doc = window.viewport.document
    base_profile = rectangle(extrusion_system)
    tool = start(window, base_profile)
    tool.opposite.enabled.click()
    tool.opposite.depth.setValue(12)
    assert window.tool_sessions.commit()
    body = next(obj for obj in doc.objects.values() if isinstance(obj, BodyObject))
    base_id, = body.features
    sketch = commands.create_sketch(doc, base_profile.sketch.support.plane_id)
    commands.add_entity(doc, sketch.id, model.Circle(model.Vec2(50, 30), 5))
    tool = start_cut(window, doc.objects[sketch.id])
    tool.reverse.setChecked(False)
    tool.depth.setValue(4)
    tool.opposite.enabled.click()
    tool.opposite.depth.setValue(7)
    window.tool_sessions.update_preview()
    assert volume(window.tool_sessions.preview_object.shape) == pytest.approx(32*6000-11*25*pi)
    tool.opposite.condition.setCurrentIndex(tool.opposite.condition.findData("through_all"))
    assert not tool.opposite.depth.isEnabled() and tool.depth.isEnabled()
    window.tool_sessions.update_preview()
    assert volume(window.tool_sessions.preview_object.shape) == pytest.approx(32*6000-16*25*pi)
    assert window.tool_sessions.commit(), window.tool_sessions.message
    _, cut_id = doc.objects[body.id].features
    cut = doc.objects[cut_id]
    assert cut.target_dependent_effect
    assert cut.parameters.depth == 4 and cut.parameters.opposite_depth is None
    assert cut.parameters.end_condition == "blind" and cut.parameters.opposite_condition == "through_all"

    def check(removed, solid_at, empty_at, thickness=38):
        shape = doc.objects[body.id].shape
        assert BRepCheck_Analyzer(shape).IsValid()
        assert volume(shape) == pytest.approx(thickness*6000-removed*25*pi)
        assert BRepClass3d_SolidClassifier(shape, gp_Pnt(50, 30, solid_at), 1e-7).State() == TopAbs_IN
        assert BRepClass3d_SolidClassifier(shape, gp_Pnt(50, 30, empty_at), 1e-7).State() == TopAbs_OUT

    tool = edit(window, base_id)
    tool.opposite.depth.setValue(18)
    window.tool_sessions.update_preview()
    assert window.tool_sessions.commit(), window.tool_sessions.message
    check(22, 8, -15)
    tool = edit(window, cut_id)
    assert tool.opposite.condition.currentData() == "through_all"
    tool.reverse.setChecked(True)
    window.tool_sessions.update_preview()
    assert window.tool_sessions.commit(), window.tool_sessions.message
    check(24, -8, 15)
    doc.history.undo()
    check(22, 8, -15)
    doc.history.redo()
    check(24, -8, 15)
    path = tmp_path / "enlevement-bidirectionnel.cada"
    save_document(doc, path, registry=window.object_types)
    loaded = load_document(path, registry=window.object_types)
    assert loaded.objects[cut_id].parameters == doc.objects[cut_id].parameters
    assert volume(loaded.objects[body.id].shape) == pytest.approx(38*6000-24*25*pi)


@pytest.mark.parametrize("options", [
    {"opposite_depth": 5},
    {"opposite_condition": "blind"},
    {"opposite_condition": "blind", "opposite_depth": 0},
    {"opposite_condition": "through_all", "opposite_depth": 5},
])
def test_inconsistent_opposite_recipes_are_refused(options):
    with pytest.raises(ValueError):
        ExtrusionParameters(**options)


def test_opposite_through_all_is_resolved_again_for_mirrored_cut():
    doc, service = system()
    blank = profile(doc)
    body, _, result = append(doc, service, blank, parameters=ExtrusionParameters(
        depth=20, opposite_condition="blind", opposite_depth=18))
    assert result.status is ResultStatus.READY, result.message
    hole = profile(doc, circle=(50, 50, 5))
    body, cut, result = append(doc, service, hole, body=body, operation=Operation.CUT,
        parameters=ExtrusionParameters(depth=4, opposite_condition="through_all"))
    assert result.status is ResultStatus.READY, result.message
    assert volume(result.shape) == pytest.approx(38*10000-22*25*pi)
    _, _, result = append(doc, service, body=body, operation=Operation.MIRROR,
        replay=ReplayParameters((cut.id,), GeometryReference("plane", plane(doc).id)))
    assert result.status is ResultStatus.READY, result.message
    assert volume(result.shape) == pytest.approx(38*(10000-25*pi))
