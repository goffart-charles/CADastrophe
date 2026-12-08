"""Rejoin a complete circular boundary split by a boolean, using native history."""
from math import tau

from OCC.Core.BRep import BRep_Tool
from OCC.Core.BRepAdaptor import BRepAdaptor_Curve
from OCC.Core.GeomAbs import GeomAbs_Circle
from OCC.Core.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
from OCC.Core.TopExp import topexp
from OCC.Core.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape
from OCC.Core.TopoDS import topods


LINEAR = 1e-9
ANGULAR = 1e-10


def _map(shape, kind):
    result = TopTools_IndexedMapOfShape()
    topexp.MapShapes(shape, kind, result)
    return result


def _adjacency(shape, child, parent):
    result = TopTools_IndexedDataMapOfShapeListOfShape()
    topexp.MapShapesAndUniqueAncestors(shape, child, parent, result)
    return result


def _circle(edge):
    if BRep_Tool.Degenerated(topods.Edge(edge)):
        return None, 0.
    curve = BRepAdaptor_Curve(topods.Edge(edge))
    if curve.GetType() != GeomAbs_Circle:
        return None, 0.
    return curve.Circle(), curve.LastParameter() - curve.FirstParameter()


def _same_circle(first, second):
    return (second is not None and abs(first.Radius() - second.Radius()) <= LINEAR
            and first.Location().Distance(second.Location()) <= LINEAR
            and first.Axis().Direction().IsParallel(second.Axis().Direction(), ANGULAR))


def _descendants(history, part, index):
    return {i for shape in (part, *history.Modified(part)) if (i := index.FindIndex(shape))}


def restore_circular_boundaries(source, builder, shape, *, refinement=None, topology=None):
    """Only restore full circles split by this operation, never join drawn arcs."""
    edges = _map(shape, TopAbs_EDGE)
    originals = _map(source, TopAbs_EDGE)
    groups, claimed = [], set()
    for i in range(1, originals.Size() + 1):
        edge = originals.FindKey(i)
        changed = tuple(builder.Modified(edge))
        if len(changed) < 2:
            continue
        if refinement is None:
            parts = {j for child in changed if (j := edges.FindIndex(child))}
        else:
            parts = set().union(*(_descendants(refinement, child, edges) for child in changed))
        if len(parts) < 2:
            continue
        circle, span = _circle(edge)
        if circle is None or abs(span - tau) > ANGULAR or not BRep_Tool.IsClosed(edge):
            continue
        arcs = [_circle(edges.FindKey(part)) for part in parts]
        if (all(_same_circle(circle, arc) and ANGULAR < angle < tau for arc, angle in arcs)
                and abs(sum(angle for _, angle in arcs) - tau) <= ANGULAR):
            if claimed & parts:
                return shape, None
            groups.append((parts, circle))
            claimed.update(parts)
    if not groups:
        return shape, None

    faces = _map(shape, TopAbs_FACE)
    neighbors = _adjacency(shape, TopAbs_EDGE, TopAbs_FACE)

    def adjacent_ids(edge, adjacency, face_map):
        return {face_map.FindIndex(face) for face in adjacency.FindFromKey(edge)}

    def has_persistent_name(part, kind):
        if topology is None:
            return False
        from .native_naming import capture, resolve
        from .topology_refs import TopologyReference
        if topology.labels(part, kind):
            try:
                if capture(shape, part, kind, topology).labels:
                    return True
            except ValueError:
                pass
        for labels in {topology.labels(part, kind, legacy=True), *topology.alternate_boundaries(part, kind)}:
            if labels:
                try:
                    if resolve(shape, TopologyReference(kind, labels), topology).IsSame(part):
                        return True
                except ValueError:
                    pass
        return False

    eligible = []
    for parts, circle in groups:
        pairs = [adjacent_ids(edges.FindKey(i), neighbors, faces) for i in parts]
        if (len(pairs[0]) == 2 and all(pair == pairs[0] for pair in pairs)
                and not any(has_persistent_name(edges.FindKey(i), "Edge") for i in parts)):
            eligible.append((parts, circle, pairs[0]))
    if not eligible:
        return shape, None

    # Do not let the general unifier erase any other vertex or a junction
    # with a third edge (including the seam of a cylindrical face).
    vertices = _adjacency(shape, TopAbs_VERTEX, TopAbs_EDGE)
    unifier = ShapeUpgrade_UnifySameDomain(shape, True, False, False)
    unifier.SetSafeInputMode(True)
    unifier.SetLinearTolerance(LINEAR)
    unifier.SetAngularTolerance(ANGULAR)
    protected_vertices = []
    for i in range(1, vertices.Size() + 1):
        vertex = vertices.FindKey(i)
        incident = {edges.FindIndex(edge) for edge in vertices.FindFromIndex(i)}
        if (len(incident) != 2 or not any(incident <= parts for parts, _, _ in eligible)
                or has_persistent_name(vertex, "Vertex")):
            unifier.KeepShape(vertex)
            protected_vertices.append(vertex)
    unifier.Build()
    result, history = unifier.Shape(), unifier.History()
    if history is None or result.IsNull() or result.IsSame(shape) or result.ShapeType() != shape.ShapeType():
        return shape, None

    # Require exact native history, and a one-to-one mapping for all other
    # edges and faces. A rejoined edge must link the same two faces.
    new_faces = _map(result, TopAbs_FACE)
    new_edges = _map(result, TopAbs_EDGE)
    new_neighbors = _adjacency(result, TopAbs_EDGE, TopAbs_FACE)
    face_ids = {}
    for i in range(1, faces.Size() + 1):
        descendants = _descendants(history, faces.FindKey(i), new_faces)
        if len(descendants) != 1:
            return shape, None
        face_ids[i] = next(iter(descendants))
    if len(set(face_ids.values())) != faces.Size() or new_faces.Size() != faces.Size():
        return shape, None
    new_vertices = _map(result, TopAbs_VERTEX)
    protected_ids = [_descendants(history, vertex, new_vertices) for vertex in protected_vertices]
    if any(len(ids) != 1 for ids in protected_ids) or len({i for ids in protected_ids for i in ids}) != len(protected_ids):
        return shape, None

    merged, used = set(), set()
    for parts, circle, pair in eligible:
        descendants = [_descendants(history, edges.FindKey(i), new_edges) for i in parts]
        # A group the kernel could not close can stay split, but not partly merged.
        if all(len(ids) == 1 for ids in descendants) and len(set.union(*descendants)) == len(parts):
            continue
        ids = descendants[0]
        if len(ids) != 1 or ids & used or any(child != ids for child in descendants):
            return shape, None
        edge = new_edges.FindKey(next(iter(ids)))
        support, span = _circle(edge)
        if (not _same_circle(circle, support) or abs(span - tau) > ANGULAR or not BRep_Tool.IsClosed(edge)
                or adjacent_ids(edge, new_neighbors, new_faces) != {face_ids[i] for i in pair}):
            return shape, None
        used.update(ids)
        merged.update(parts)
    if not merged:
        return shape, None
    for i in range(1, edges.Size() + 1):
        if i not in merged:
            ids = _descendants(history, edges.FindKey(i), new_edges)
            if len(ids) != 1 or ids & used:
                return shape, None
            used.update(ids)
    return (result, history) if len(used) == new_edges.Size() else (shape, None)


def certified_circular_cleanup(source, builder, shape, preserved, *, solid_count, volume, expected, accuracy,
                               refinement=None, topology=None):
    from .operation_effects import checked_solids

    try:
        candidate, history = restore_circular_boundaries(
            source, builder, shape, refinement=refinement, topology=topology)
        if (history is not None and len(checked_solids(candidate)) == solid_count
                and abs(volume(candidate) - expected) <= accuracy):
            faces = _map(candidate, TopAbs_FACE)
            retained = set().union(*(_descendants(history, face, faces) for face in preserved))
            return candidate, tuple(faces.FindKey(i) for i in sorted(retained)), history
    except (RuntimeError, ValueError, TypeError, ArithmeticError):
        pass  # The validated boolean remains authoritative.
    return shape, tuple(preserved), None
