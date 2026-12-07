"""Conservative cleanup of internal partitions between coplanar solid faces."""


def planar_partition_edges(shape):
    from OCC.Core.BRepAdaptor import BRepAdaptor_Surface
    from OCC.Core.GeomAbs import GeomAbs_Plane
    from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
    from OCC.Core.TopExp import topexp
    from OCC.Core.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape
    from OCC.Core.TopoDS import topods

    adjacency = TopTools_IndexedDataMapOfShapeListOfShape()
    topexp.MapShapesAndUniqueAncestors(shape, TopAbs_EDGE, TopAbs_FACE, adjacency)
    faces = TopTools_IndexedMapOfShape()
    topexp.MapShapes(shape, TopAbs_FACE, faces)
    planes = {}
    for index in range(1, faces.Size()+1):
        face = faces.FindKey(index)
        surface = BRepAdaptor_Surface(topods.Face(face))
        if surface.GetType() == GeomAbs_Plane:
            plane = surface.Plane()
            # A mirrored face can have an indirect parametrization. Its
            # geometric axis is then opposite to the oriented UV normal.
            frame = plane.Position()
            normal = frame.XDirection().Crossed(frame.YDirection())
            if face.Orientation() == TopAbs_REVERSED:
                normal.Reverse()
            planes[index] = (plane, normal)
    redundant, protected = [], []
    for index in range(1, adjacency.Size()+1):
        edge = adjacency.FindKey(index)
        neighbors = tuple(adjacency.FindFromIndex(index))
        pair = tuple(planes.get(faces.FindIndex(face)) for face in neighbors)
        if len(pair) == 2 and all(item is not None for item in pair):
            (plane_a, normal_a), (plane_b, normal_b) = pair
            if normal_a.IsEqual(normal_b, 1e-10) and plane_a.Distance(plane_b.Location()) <= 1e-9:
                redundant.append(edge)
                continue
        protected.append(edge)
    return tuple(redundant), tuple(protected)


def unify_planar_partitions(shape):
    """Unify only coplanar faces; do not merge contours, seams or curved faces."""
    from OCC.Core.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCC.Core.TopAbs import TopAbs_EDGE
    from OCC.Core.TopExp import topexp
    from OCC.Core.TopTools import TopTools_IndexedMapOfShape

    redundant, protected = planar_partition_edges(shape)
    if not redundant:
        return shape, None
    unifier = ShapeUpgrade_UnifySameDomain(shape, False, True, False)
    unifier.SetSafeInputMode(True)
    unifier.SetLinearTolerance(1e-9)
    unifier.SetAngularTolerance(1e-10)
    for edge in protected:
        unifier.KeepShape(edge)
    unifier.Build()
    result = unifier.Shape()
    if result.IsNull() or result.IsSame(shape):
        return shape, None
    history = unifier.History()
    if history is None:
        return shape, None
    edges = TopTools_IndexedMapOfShape()
    topexp.MapShapes(result, TopAbs_EDGE, edges)
    # Protected contours must still have exactly one exact descendant. No
    # geometry or proximity fallback if the native history is incomplete.
    used = set()
    for edge in protected:
        descendants = {i for part in (edge, *history.Modified(edge)) if (i := edges.FindIndex(part))}
        if len(descendants) != 1 or not used.isdisjoint(descendants):
            return shape, None
        used.update(descendants)
    return result, history


def certified_planar_cleanup(shape, preserved, *, solid_count, volume, expected=None, accuracy=None):
    """Keep the validated boolean when cleanup cannot certify its replacement."""
    from math import ulp
    from .native_naming import subshapes
    from .operation_effects import checked_solids

    try:
        candidate, history = unify_planar_partitions(shape)
        if (history is not None and candidate.ShapeType() == shape.ShapeType()
                and len(checked_solids(candidate)) == solid_count):
            if expected is None:
                expected = volume(shape)
            if accuracy is None:
                accuracy = max(expected*1e-8, 64*ulp(expected))
            if not abs(volume(candidate)-expected) <= accuracy:
                return shape, tuple(preserved), None
            descendants = tuple(child for face in preserved for child in (face, *history.Modified(face)))
            retained = tuple(face for face in subshapes(candidate, "Face")
                             if any(face.IsSame(child) for child in descendants))
            return candidate, retained, history
    except (RuntimeError, ValueError, TypeError, ArithmeticError):
        pass  # A partition is preferable to an uncertified result.
    return shape, tuple(preserved), None
