"""Mouse-transparent tracing aid and an explicit image placement mode."""
from cadastrophe.plugin_api import tr
from dataclasses import replace
from math import atan2, hypot, isfinite, remainder, tau

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QToolButton, QWidget

from .model import MAX_REFERENCE_IMAGE_BYTES, MAX_REFERENCE_IMAGE_SIDE, ReferenceImage, Vec2


def load_image(path, center, width):
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if not size.isValid() or size.width()*size.height() > 64_000_000:
        raise ValueError(tr("Image illisible ou trop grande."))
    if max(size.width(), size.height()) > MAX_REFERENCE_IMAGE_SIDE:
        reader.setScaledSize(size.scaled(MAX_REFERENCE_IMAGE_SIDE, MAX_REFERENCE_IMAGE_SIDE,
                                         Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError(tr("Impossible de lire cette image."))
    while True:
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):
            raise ValueError(tr("Impossible d’incorporer cette image."))
        if len(data) <= MAX_REFERENCE_IMAGE_BYTES:
            return ReferenceImage(bytes(data), center, width)
        image = image.scaled(max(1, image.width()*3//4), max(1, image.height()*3//4),
                             Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if image.isNull():
            raise ValueError(tr("Impossible de réduire cette image."))


class ImageOverlay(QWidget):
    def __init__(self, surface):
        super().__init__(surface.widget)
        self.setObjectName("sketchReferenceImageOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.payload = None
        self.image = QImage()
        self.corners = ()
        self.rotation = None
        self.editing = False
        self.hide()

    def display(self, recipe, corners, editing):
        self.setGeometry(self.parentWidget().rect())
        self.editing, self.corners = editing, corners
        self.rotation = None
        self.setVisible(recipe is not None and bool(corners))
        if recipe is None:
            self.image, self.payload = QImage(), None
            return
        if recipe.png is not self.payload:
            self.payload = recipe.png
            self.image = QImage.fromData(recipe.png, "PNG")
        if editing and corners:
            top, bottom = (corners[0]+corners[1])/2, (corners[2]+corners[3])/2
            vector = top-bottom
            length = hypot(vector.x(), vector.y())
            if length > 2.:
                self.rotation = top + vector*(24./length)
        self.update()

    def paintEvent(self, event):
        if self.image.isNull() or not self.corners:
            return
        width, height = self.image.width(), self.image.height()
        source = QPolygonF([QPointF(0, 0), QPointF(width, 0), QPointF(width, height), QPointF(0, height)])
        target = QPolygonF(self.corners)
        transform = QTransform()
        if not QTransform.quadToQuad(source, target, transform):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.save()
        painter.setOpacity(.45)
        painter.setTransform(transform)
        painter.drawImage(QPointF(), self.image)
        painter.restore()
        if self.editing:
            painter.setPen(QPen(QColor("#1685bb"), 2))
            painter.drawPolygon(target)
            painter.setBrush(QColor("#f5faff"))
            for point in self.corners:
                painter.drawRect(QRectF(point.x()-4., point.y()-4., 8., 8.))
            if self.rotation is not None:
                painter.drawLine((self.corners[0]+self.corners[1])/2, self.rotation)
                painter.drawEllipse(self.rotation, 5., 5.)
        painter.end()


class ReferenceImageTool:
    def __init__(self, editor):
        self.editor = editor
        self.overlay = None
        self.drag = self.candidate = None
        self.editing = False
        self.group = None

    def create_panel(self, parent):
        self.group = QWidget(parent)
        row = QHBoxLayout(self.group)
        row.setContentsMargins(0, 0, 0, 0)
        self.open = QToolButton(self.group)
        self.open.setObjectName("sketchImportReferenceImage")
        self.open.setText(tr("Importer une image…"))
        self.open.clicked.connect(self.import_file)
        row.addWidget(self.open)
        self.edit = QToolButton(self.group)
        self.edit.setObjectName("sketchEditReferenceImage")
        self.edit.setText(tr("Placer"))
        self.edit.setCheckable(True)
        self.edit.toggled.connect(self.set_editing)
        row.addWidget(self.edit)
        self.remove = QToolButton(self.group)
        self.remove.setObjectName("sketchRemoveReferenceImage")
        self.remove.setText(tr("Retirer"))
        self.remove.clicked.connect(self.remove_image)
        row.addWidget(self.remove)
        self.edit.hide()
        self.remove.hide()
        return self.group

    @property
    def image(self):
        document = self.editor.document
        obj = document.objects.get(self.editor.object_id) if document is not None else None
        return obj.sketch.reference_image if obj is not None else None

    def attach(self, surface):
        self.overlay = ImageOverlay(surface)
        self.refresh()

    def detach(self):
        self.editing = False
        self.drag = self.candidate = None
        if self.overlay is not None:
            self.overlay.hide()
            self.overlay.deleteLater()
            self.overlay = None

    def set_editing(self, enabled):
        if enabled and not self.editing and self.image is not None:
            self.editor.select_tool(None)
            self.editing = True
        elif not enabled:
            self.editing = False
            self.drag = self.candidate = None
        self.refresh()
        if self.editor.surface is not None:
            self.editor.surface.focus()
        self.editor._feedback()

    def stop(self):
        self.editing = False
        self.drag = self.candidate = None
        self.refresh()

    def cancel_drag(self):
        self.drag = self.candidate = None
        self.draw()

    def refresh(self):
        if self.drag is not None and self.drag[1] is not self.image:
            self.drag = self.candidate = None
        if self.group is not None:
            present = self.image is not None
            self.open.setText(tr("Remplacer l’image…") if present else tr("Importer une image…"))
            self.edit.setVisible(present)
            self.remove.setVisible(present)
            self.edit.blockSignals(True)
            self.edit.setChecked(present and self.editing)
            self.edit.blockSignals(False)
        if self.image is None:
            self.editing = False
            self.drag = self.candidate = None
        self.draw()

    def draw(self):
        if self.overlay is None:
            return
        image = self.candidate or self.image
        corners = () if image is None else tuple(QPointF(*self.editor.surface.project(
            self.editor.workplane.to_world(p.u, p.v))) for p in image.corners())
        if not all(isfinite(p.x()) and isfinite(p.y()) for p in corners):
            corners = ()
        self.overlay.display(image, corners, self.editing)

    def import_file(self):
        surface = self.editor.surface
        if surface is None:
            return
        path, _ = QFileDialog.getOpenFileName(surface.widget, tr("Importer une image de référence"), "",
                                             "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
        if not path:
            return
        try:
            w, h = surface.size
            previous = self.image
            center = self.editor._project(w/2, h/2) or Vec2(0., 0.)
            left = self.editor._project(.25*w, h/2)
            right = self.editor._project(.75*w, h/2)
            width = hypot(right.u-left.u, right.v-left.v) if left is not None and right is not None else 50.
            image = load_image(path, previous.center if previous else center,
                               previous.width if previous else max(.001, min(width, 1e6)))
            if previous is not None:
                image = replace(image, angle=previous.angle)
            self.commit(image, "Importer une image de référence")
            self.set_editing(True)
            self.editor.report_error("")
        except (ValueError, RuntimeError) as exc:
            self.editor.report_error(str(exc))

    def remove_image(self):
        self.stop()
        try:
            self.commit(None, "Retirer l’image de référence")
        except (ValueError, RuntimeError):
            pass  # The panel already reports the transaction error.

    def commit(self, image, title):
        document = self.editor.document
        if document is None:
            return
        obj = document.objects[self.editor.object_id]
        if obj.sketch.reference_image == image:
            return
        try:
            document.replace_feature(replace(obj, sketch=replace(obj.sketch, reference_image=image)), title=title)
            self.refresh()
        except (ValueError, RuntimeError) as exc:
            self.editor.report_error(str(exc))
            self.refresh()
            raise

    def press(self, x, y):
        if not self.editing:
            return False
        self.cancel_drag()
        image = self.image
        mouse = self.editor._project(x, y)
        if image is None or mouse is None or self.overlay is None:
            return True
        rotation = self.overlay.rotation
        if rotation is not None and hypot(rotation.x()-x, rotation.y()-y) <= 10.:
            self.drag = ("rotate", image, mouse, None)
            return True
        for index, point in enumerate(self.overlay.corners):
            if hypot(point.x()-x, point.y()-y) <= 10.:
                self.drag = ("resize", image, mouse, index)
                return True
        if QPolygonF(self.overlay.corners).containsPoint(QPointF(x, y), Qt.FillRule.OddEvenFill):
            self.drag = ("move", image, mouse, None)
        return True

    def move(self, x, y):
        if not self.editing:
            return False
        if self.drag is None:
            return True
        point = self.editor._project(x, y)
        if point is None:
            return True
        mode, image, start, index = self.drag
        if mode == "move":
            center = Vec2(image.center.u + point.u-start.u, image.center.v + point.v-start.v)
            self.candidate = replace(image, center=center)
        elif mode == "rotate":
            a = atan2(start.v-image.center.v, start.u-image.center.u)
            b = atan2(point.v-image.center.v, point.u-image.center.u)
            self.candidate = replace(image, angle=remainder(image.angle+b-a, tau))
        else:
            corners = image.corners()
            corner, anchor = corners[index], corners[(index+2)%4]
            du, dv = corner.u-anchor.u, corner.v-anchor.v
            scale = 1.+((point.u-start.u)*du+(point.v-start.v)*dv)/(du*du+dv*dv)
            width = min(1e6, max(1e-6, image.width*scale))
            scale = width/image.width
            center = Vec2(anchor.u + du*scale/2, anchor.v + dv*scale/2)
            self.candidate = replace(image, width=width, center=center)
        self.draw()
        return True

    def release(self, x, y, dragged):
        if not self.editing:
            return False
        if dragged:
            self.move(x, y)
        candidate = self.candidate if dragged else None
        original = self.drag[1] if self.drag is not None else None
        self.cancel_drag()
        if candidate is not None and self.image is original:
            try:
                self.commit(candidate, "Placer l’image de référence")
            except (ValueError, RuntimeError):
                pass  # The panel already reports the transaction error.
        return True
