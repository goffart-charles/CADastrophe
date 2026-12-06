"""Native start offsets preserve the profile and downstream cap references."""
from dataclasses import replace

import pytest
from OCC.Core.Bnd import Bnd_Box
from OCC.Core.BRepBndLib import brepbndlib
from OCC.Core.BRepCheck import BRepCheck_Analyzer

from cadastrophe.core.feature_objects import BodyObject
from cadastrophe.core.expressions import Expression
from cadastrophe.core.persistence import load_document, save_document
from test_boss_tool import face_sketch
from test_extrusion_tool import extrusion_system, rectangle, start
from test_feature_edit import edit
from test_equations import variable
from test_equations_ui import enter


def z_bounds(shape):
    box = Bnd_Box()
    brepbndlib.AddOptimal(shape, box, False, False)
    return box.Get()[2::3]


def test_start_offset_rebuilds_downstream_face_and_roundtrips(extrusion_system, tmp_path):
    window, _, _ = extrusion_system
    profile = rectangle(extrusion_system)
    doc = window.viewport.document
    tool = start(window, profile)
    tool.start_offset.setValue(5)
    window.tool_sessions.update_preview()
    assert z_bounds(window.tool_sessions.preview_object.shape) == pytest.approx((5, 25))
    assert doc.objects[profile.id].sketch == profile.sketch
    assert window.tool_sessions.commit()
    owner = next(obj for obj in doc.objects.values() if isinstance(obj, BodyObject))
    base = owner.features[0]
    consumer = face_sketch(extrusion_system, owner, height=25)
    boss = start(window, consumer)
    boss.depth.setValue(3)
    assert window.tool_sessions.commit()
    downstream = doc.objects[owner.id].features[-1]
    assert z_bounds(doc.objects[owner.id].shape) == pytest.approx((5, 28))

    tool = edit(window, base)
    assert tool.start_offset.internal_value == pytest.approx(5)
    tool.start_offset.setValue(9)
    window.tool_sessions.update_preview()
    assert window.tool_sessions.commit()
    assert doc.objects[owner.id].features == (base, downstream)
    assert doc.objects[consumer.id].sketch.support.reference == consumer.sketch.support.reference
    assert doc.objects[profile.id].sketch == profile.sketch
    assert BRepCheck_Analyzer(doc.objects[owner.id].shape, True).IsValid()
    assert z_bounds(doc.objects[owner.id].shape) == pytest.approx((9, 32))
    doc.history.undo()
    assert z_bounds(doc.objects[owner.id].shape) == pytest.approx((5, 28))
    doc.history.redo()
    path = tmp_path / "offset.cada"
    save_document(doc, path, registry=window.object_types)
    reopened = load_document(path, registry=window.object_types)
    assert reopened.objects[base].parameters.start_offset == 9
    assert z_bounds(reopened.objects[owner.id].shape) == pytest.approx((9, 32))


@pytest.mark.parametrize("reversed,offset,expected", [(True, 5, (-25, -5)), (False, -5, (-5, 15))])
def test_start_offset_uses_signed_distance_along_direction(extrusion_system, reversed, offset, expected):
    window, _, _ = extrusion_system
    profile = rectangle(extrusion_system)
    service = window.services.service("cadastrophe.modeling.extrusions")
    result = service.build(window.viewport.document, profile.id, 20, reversed=reversed, start_offset=offset)
    assert result.success, result.message
    assert z_bounds(result.shape) == pytest.approx(expected)


def test_start_offset_equation_moves_only_the_prism(extrusion_system):
    window, _, _ = extrusion_system
    profile = rectangle(extrusion_system)
    doc = window.viewport.document
    doc.set_variables((variable("deport", "5"),))
    tool = start(window, profile)
    enter(tool.start_offset, "=deport")
    window.tool_sessions.update_preview()
    assert window.tool_sessions.commit(), window.tool_sessions.message
    owner = next(obj for obj in doc.objects.values() if isinstance(obj, BodyObject))
    assert doc.objects[owner.features[0]].expressions[0].target == "start_offset"
    assert z_bounds(doc.objects[owner.id].shape) == pytest.approx((5, 25))
    doc.set_variables((replace(doc.variables[0], expression=Expression("value", "=10")),))
    assert z_bounds(doc.objects[owner.id].shape) == pytest.approx((10, 30))
    assert doc.objects[profile.id].sketch == profile.sketch
