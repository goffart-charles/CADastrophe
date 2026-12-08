"""The optional second direction, shared by creation and feature editing."""
from cadastrophe.plugin_api import tr
from PySide6.QtWidgets import QCheckBox, QComboBox

from cadastrophe.plugin_api import LengthSpinBox


class OppositeDirectionFields:
    def __init__(self, form, units, changed, *, cut=False, condition=None, depth=None):
        self.enabled = QCheckBox(tr("Ajouter la direction opposée"))
        self.enabled.setObjectName("extrusionOppositeEnabled")
        self.enabled.setChecked(condition is not None)
        form.addRow(self.enabled)
        self.condition = None
        if cut:
            self.condition = QComboBox()
            self.condition.setObjectName("extrusionOppositeCondition")
            self.condition.addItem(tr("Borgne"), "blind")
            self.condition.addItem(tr("À travers tout"), "through_all")
            self.condition.setCurrentIndex(self.condition.findData(condition or "blind"))
            form.addRow(tr("Fin côté opposé"), self.condition)
        value = depth if depth is not None else 5.
        self.depth = LengthSpinBox(units, 0., max(1e6, value), value)
        self.depth.setObjectName("extrusionOppositeDepth")
        form.addRow(tr("Profondeur opposée"), self.depth)

        def refresh():
            enabled = self.enabled.isChecked()
            if self.condition is not None:
                form.setRowVisible(self.condition, enabled)
            show_depth = enabled and self.end_condition == "blind"
            self.depth.setEnabled(show_depth)
            form.setRowVisible(self.depth, show_depth)

        def toggle():
            refresh()
            changed()

        self.enabled.toggled.connect(toggle)
        if self.condition is not None:
            self.condition.currentIndexChanged.connect(toggle)
        self.depth.valueChanged.connect(changed)
        self.depth.lineEdit().textEdited.connect(changed)
        refresh()

    @property
    def end_condition(self):
        if not self.enabled.isChecked():
            return None
        return self.condition.currentData() if self.condition is not None else "blind"

    def read(self):
        condition = self.end_condition
        depth = None
        if condition == "blind":
            if not self.depth.hasAcceptableInput():
                raise ValueError(self.depth.equation_error or "Saisissez une profondeur opposée positive valide.")
            self.depth.interpretText()
            depth = self.depth.internal_value
        return dict(opposite_condition=condition, opposite_depth=depth)
