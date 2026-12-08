"""Language selection, catalog integrity and native bilingual startup."""
from dataclasses import replace
import json
from pathlib import Path
import re
import shutil
from string import Formatter
import subprocess
import sys

import pytest
from OCC.Core.BRepCheck import BRepCheck_Analyzer
from PySide6.QtWidgets import QApplication

from build.package_content import application_file_allowed
from cadastrophe.app import MainWindow
from cadastrophe.core.persistence import EXTENSION
from cadastrophe.core.preferences import Preferences, PreferenceStore
from cadastrophe.i18n import current_language, set_language, tr
from cadastrophe.sample_scene import demo_document
from cadastrophe.ui.preferences_dialog import PreferencesDialog


ROOT = Path(__file__).resolve().parents[1]


def test_i18n_catalog_preserves_numbered_placeholders_and_is_packaged():
    relative = "cadastrophe/translations/en.json"
    assert application_file_allowed(relative)
    catalog = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    formatter = Formatter()

    def fields(text):
        return sorted((field, spec, conversion or "") for _, field, spec, conversion in formatter.parse(text)
                      if field is not None)

    for source, translation in catalog.items():
        assert translation.strip(), source
        if re.search(r"(?<!\{)\{\d+(?:[}:!])", source):
            assert fields(source) == fields(translation), source


def test_i18n_language_applies_on_restart_without_changing_command_ids(tmp_path):
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "preferences.json"
    plugins = tmp_path / "plugins"
    for name in ("curves", "import_export", "measurements", "modeling", "primitives", "sketch"):
        shutil.copytree(ROOT / "plugins" / name, plugins / name, ignore=shutil.ignore_patterns("__pycache__"))
    store = PreferenceStore(path)
    first = MainWindow(plugin_directory=plugins, preferences_path=path)
    try:
        project = tmp_path / ("Pièce d’essai" + EXTENSION)
        document = demo_document("Pièce d’essai")
        first.documents.replace(first.viewport.document.id, document)
        document_id = document.id
        names = {obj.id: obj.name for obj in document.objects.values()}
        assert first.save_document(path=project)
        dialog = PreferencesDialog(first)
        assert dialog.windowTitle() == "Préférences"
        dialog.language.setCurrentIndex(dialog.language.findData("en"))
        assert dialog.draft().language == "en"
        assert first.command_registry.action("file.new").text() == "Nouveau"
        shortcuts = first.command_registry.default_shortcuts()
        first.apply_preferences(dialog.draft())
        assert first.command_registry.action("file.new").text() == "Nouveau"
    finally:
        first.close()
        first.deleteLater()
        app.processEvents()
    assert store.load()[0].language == "en"
    second = MainWindow(plugin_directory=plugins, preferences_path=path)
    try:
        assert current_language() == "en"
        assert second.command_registry.action("file.new").text() == "New"
        assert second.command_registry.action("edit.undo").text() == "Undo"
        assert second.command_registry.action("modeling.extrude").text() == "Extruded Boss"
        assert second.command_registry.action("view.standard.front").text() == "Front"
        assert second.command_registry.default_shortcuts() == shortcuts
        assert "modeling.extrude" in {command.id for command in second.command_registry.search("extruded boss")}
        assert "File" in [action.text() for action in second.menuBar().actions()]
        assert second.command_manager.tabText(0) == "Features"
        assert second.command_manager.tabText(1) == "Sketch"
        assert PreferencesDialog(second).windowTitle() == "Preferences"
        reopened = second.open_document(project)
        assert reopened is not None and reopened.id == document_id
        assert {obj.id: obj.name for obj in reopened.objects.values()} == names
        assert all(BRepCheck_Analyzer(obj.shape).IsValid()
                   for obj in reopened.objects.values() if obj.shape is not None)
        assert tr("Face") == "Face"
        assert tr("Style d’affichage : {0}", "Wireframe") == "Display style: Wireframe"
        assert tr("unregistered user text") == "unregistered user text"
    finally:
        second.close()
        second.deleteLater()
        app.processEvents()
        set_language("fr")


def test_i18n_preferences_reject_unsupported_language(tmp_path):
    store = PreferenceStore(tmp_path / "preferences.json")
    with pytest.raises(ValueError, match="Langue"):
        store.save(replace(Preferences(), language="de"), {})


def test_i18n_step_worker_uses_requested_language_from_another_directory(tmp_path):
    worker = tmp_path / "worker"
    shutil.copytree(ROOT / "plugins/import_export", worker, ignore=shutil.ignore_patterns("__pycache__"))
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"mode": "unexpected", "language": "en"}), encoding="utf-8")
    process = subprocess.run([sys.executable, str(worker / "worker.py"), str(ROOT), str(tmp_path)],
                             cwd=tmp_path, capture_output=True, timeout=20)
    assert process.returncode == 1
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result == {"error": "Unknown STEP operation."}
