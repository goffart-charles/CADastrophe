"""Every shipped project must open with the current strict native readers."""
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from PySide6.QtWidgets import QApplication
from OCC.Core.BRepCheck import BRepCheck_Analyzer

from cadastrophe.core.body_history import body_result
from cadastrophe.core.feature_model import ResultStatus
from cadastrophe.core.feature_objects import BodyObject
from cadastrophe.core.persistence import SCHEMA_VERSION, load_document
from cadastrophe.core.planar_seams import planar_partition_edges
from examples.parametric_example import mass, registry
from plugins.modeling.extrusion_service import Extrusions
from plugins.sketch.profile_service import SketchProfiles

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = sorted({*ROOT.joinpath("examples").rglob("*.cada"), *ROOT.joinpath("tests").rglob("*.cada"), *ROOT.glob("*.cada")})
EXAMPLE_PARTS = sorted({*ROOT.joinpath("examples").rglob("*.cada"),
                        *ROOT.joinpath("tests/pieces").rglob("*.cada")})


@pytest.mark.parametrize("path", PROJECTS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_shipped_project_uses_supported_codecs_and_rebuilds(path):
    app = QApplication.instance() or QApplication([])
    types = registry(Extrusions(SketchProfiles()))
    from plugins.curves.codec import CODEC
    types.register('cadastrophe.curves', CODEC)
    with ZipFile(path) as archive:
        data = json.loads(archive.read("manifest.json"))
    assert data["format"] == "cadastrophe.document" and data["schema_version"] in (8, SCHEMA_VERSION)
    for record in data["objects"]:
        if "extension" in record:
            extension = record["extension"]
            codec = types.binding(extension["type_id"]).codec
            if extension["version"] != codec.version:
                assert callable(codec.migrate), "Un ancien projet exige une migration explicite."
    document = load_document(path, registry=types)
    try:
        assert document.id == data["document"]["id"]
        if data["schema_version"] == 8:
            assert len(document.configurations) == 1 and not document.active_configuration.overrides
        assert tuple(document.objects) == tuple(record["id"] for record in data["objects"])
        for obj in document.objects.values():
            if obj.shape is not None:
                assert BRepCheck_Analyzer(obj.shape, True).IsValid(), obj.name
    finally:
        document.deleteLater()
    assert app is not None


@pytest.mark.parametrize("path", EXAMPLE_PARTS, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_example_part_has_no_coplanar_partitions_after_rebuild(path):
    app = QApplication.instance() or QApplication([])
    document = load_document(path, registry=registry(Extrusions(SketchProfiles())))
    try:
        bodies = [obj for obj in document.objects.values() if isinstance(obj, BodyObject)]
        assert bodies
        for body in bodies:
            result = body_result(document, body.id)
            assert result.status is ResultStatus.READY, (body.name, result.message)
            assert not planar_partition_edges(result.shape)[0], body.name
        # These configurations chamfer a hole made *after* the coplanar
        # cleanup: its old, narrower boundary name must still resolve.
        if path.name == "03-configurations.cada":
            expected_volume = {"bride-atlas": 134720.1794826406, "equerre-fixation": 47288.52906891552}
            if path.parent.name in expected_volume:
                assert max(mass(obj.shape) for obj in bodies) == pytest.approx(expected_volume[path.parent.name], abs=1e-4)
    finally:
        document.deleteLater()
    assert app is not None
