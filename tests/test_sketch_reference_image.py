"""Tracing images are editable in the native sketch view and travel with the project."""
from math import pi

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from cadastrophe.core.persistence import load_document, save_document
from test_sketch_drawing_ui import begin, choose, click, entities
from test_sketch_mode import system


def drag(viewport, start, end):
    button = Qt.MouseButton.LeftButton
    QTest.mousePress(viewport, button, pos=start.toPoint())
    QApplication.sendEvent(viewport, QMouseEvent(QEvent.Type.MouseMove, end,
        QPointF(viewport.mapToGlobal(end.toPoint())), Qt.MouseButton.NoButton,
        button, Qt.KeyboardModifier.NoModifier))
    QTest.mouseRelease(viewport, button, pos=end.toPoint())
    QApplication.processEvents()


def test_reference_image_import_resize_rotate_draw_and_reopen(system, tmp_path, monkeypatch):
    window = system[0]
    session = begin(system)
    viewport = window.viewport
    document = viewport.document
    source = tmp_path / "tracing.png"
    image = QImage(80, 40, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    assert image.save(str(source))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), "PNG"))

    tool = session.reference_image
    tool.open.click()
    QApplication.processEvents()
    original = tool.image
    assert original.pixel_size == (80, 40)
    assert tool.editing and tool.overlay.isVisible() and not entities(system)
    grab = tool.overlay.grab().toImage()
    pixel = grab.pixelColor(grab.rect().center())
    assert pixel.red() > pixel.green() + 30

    count = document.history.count
    corner, _, opposite, _ = tool.overlay.corners
    drag(viewport, corner, corner + (corner-opposite)*.2)
    resized = tool.image
    assert resized.width == pytest.approx(original.width*1.2, rel=.03)
    assert (resized.corners()[2].u, resized.corners()[2].v) == pytest.approx(
        (original.corners()[2].u, original.corners()[2].v))
    assert document.history.count == count+1

    rotation = tool.overlay.rotation
    center = sum(tool.overlay.corners, QPointF())/4
    delta = rotation-center
    drag(viewport, rotation, center+QPointF(-delta.y(), delta.x()))
    rotated = tool.image
    assert abs(rotated.angle) == pytest.approx(pi/2, abs=.06)
    document.history.undo()
    assert tool.image == resized
    document.history.redo()
    assert tool.image == rotated
    center = sum(tool.overlay.corners, QPointF())/4
    drag(viewport, center, center+QPointF(20, 10))
    placed = tool.image
    assert placed.center != rotated.center and placed.angle == rotated.angle

    choose(system, "rectangle")
    assert not tool.editing and tool.overlay.isVisible()
    click(system, (-20, -15))
    click(system, (20, 15))
    assert len(entities(system)) == 4
    window.tool_sessions.end_edit()
    source.unlink()
    path = tmp_path / "tracing.cada"
    save_document(document, path, registry=window.object_types)
    loaded = load_document(path, registry=window.object_types)
    sketch = loaded.objects[session.object_id].sketch
    assert sketch.reference_image == placed
    assert len(sketch.profile_entities) == 4


def test_image_only_sketch_is_kept_and_removal_is_undoable(system, tmp_path, monkeypatch):
    window = system[0]
    session = begin(system)
    document = window.viewport.document
    key = session.object_id
    source = tmp_path / "image.png"
    image = QImage(20, 20, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))
    assert image.save(str(source))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), "PNG"))
    session.reference_image.open.click()
    reference = session.reference_image.image
    assert window.tool_sessions.end_edit()
    assert document.objects[key].sketch.reference_image == reference
    window.tree_selection_changed([key])
    assert window.command_registry.execute("cadastrophe.sketch.edit")
    tool = window.tool_sessions.editor.reference_image
    assert tool.overlay.isVisible() and not tool.editing
    tool.remove.click()
    assert tool.image is None and not tool.overlay.isVisible()
    document.history.undo()
    assert tool.image == reference and tool.overlay.isVisible()
