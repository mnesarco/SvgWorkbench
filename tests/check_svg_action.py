# SPDX-License: LGPL-2.1-or-later
# (c) 2025 Frank David Martínez Muñoz. <mnesarco at gmail.com>

# ruff: noqa: S101, T201, INP001

"""
Checks updates of an Svg Action: results are kept, undone, reopened, and found by the search.

Run from the root of the repo: FreeCADCmd tests/check_svg_action.py
"""

import builtins
import os
import sys
import traceback
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType

import FreeCAD as App
import freecad

freecad.__path__.insert(0, str(Path(__file__).resolve().parent.parent / "freecad"))

# Stand-ins for the GUI only parts of fcapi
builtins.ViewProviderDocumentObject = type("ViewProviderDocumentObject", (), {})
fcui = ModuleType("fcui")
fcui.progress_indicator = lambda *_: nullcontext()
sys.modules["freecad.svgwb.vendor.fcapi.fcui"] = fcui

from freecad.svgwb.commands.sync_all import SyncAllSvgFileObject  # noqa: E402
from freecad.svgwb.features import svg_action  # noqa: E402
from freecad.svgwb.features.svg_file import SvgFileFeature  # noqa: E402
from freecad.svgwb.vendor import fcapi  # noqa: E402

fcapi.fcui = fcui

# There is no event loop, so the cleanup is run by hand
pending = []
svg_action.run_later = pending.append


def cleanup() -> None:
    while pending:
        pending.pop(0)()


def write_svg(path: Path, **layers: list[str]) -> None:
    groups = "".join(
        f'<g id="{layer}">'
        + "".join(f'<rect id="{i}" x="1" y="1" width="5" height="5"/>' for i in ids)
        + "</g>"
        for layer, ids in layers.items()
    )
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm"'
        f' viewBox="0 0 100 100">{groups}</svg>',
        encoding="utf-8",
    )


def update(action: object, query_type: str, query: str) -> None:
    action.QueryType = query_type
    action.Query = query
    action.recompute()


def import_svg(doc: App.Document, svg: Path) -> tuple[object, object]:
    source = SvgFileFeature.create(name="File", label="File")
    source.ExternalFile = str(svg)
    action = next(o for o in doc.Objects if getattr(o, "Source", None) is source)
    update(action, "All", "")
    cleanup()
    return source, action


def results_of(doc: App.Document) -> dict[str, str]:
    return {o.SvgPath: o.Name for o in doc.Objects if hasattr(o, "SvgPath")}


def untrack(obj: object) -> None:
    """Leave the object as saved by the versions that did not set these properties."""
    for name, value in (("SvgPath", ""), ("SvgAction", None)):
        obj.setPropertyStatus(name, "-ReadOnly")
        setattr(obj, name, value)


def check(svg: Path) -> None:
    doc = App.newDocument("Check")
    write_svg(svg, l1=["r1", "p1-2"], l2=["r3"])
    source, action = import_svg(doc, svg)

    def results() -> dict[str, str]:
        return results_of(doc)

    before = results()
    assert set(before) == {"/l1/r1", "/l1/p1-2", "/l2/r3"}, before

    # Shapes moved to another layer keep their object, also with a dash in the id
    write_svg(svg, l1=[], l2=["r3", "r1", "p1-2"])
    source.Proxy.sync_file()
    cleanup()
    moved = results()
    assert moved == {
        "/l2/r3": before["/l2/r3"],
        "/l2/r1": before["/l1/r1"],
        "/l2/p1-2": before["/l1/p1-2"],
    }, moved

    # A failed update keeps the results, even with a previous cleanup still queued
    update(action, "Id", "r1")
    assert pending
    query = svg_action.SvgActionFeature.execute_query
    svg_action.SvgActionFeature.execute_query = lambda _: 1 / 0
    update(action, "Id", "r1,r3")
    svg_action.SvgActionFeature.execute_query = query
    cleanup()
    assert "/l2/r1" in results(), results()

    # A compound in use survives an empty query, and is filled again
    update(action, "Tag", "rect")
    cleanup()
    compound = doc.getObject(f"{action.Name}Comp")
    extrusion = doc.addObject("Part::Extrusion", "Extrusion")
    extrusion.Base = compound
    update(action, "Tag", "nothing")
    cleanup()
    assert not results(), results()
    assert extrusion.Base is compound
    update(action, "Tag", "rect")
    cleanup()
    assert len(compound.Links) == len(moved), compound.Links

    # Not in use: removed
    doc.removeObject(extrusion.Name)
    name = compound.Name
    update(action, "Tag", "nothing")
    cleanup()
    assert doc.getObject(name) is None


def check_names(svg: Path) -> None:
    """Shapes with the same object name keep their own object."""
    doc = App.newDocument("Names")
    write_svg(svg, l1=["a-b", "a_b"])
    source, _ = import_svg(doc, svg)
    before = results_of(doc)
    assert set(before) == {"/l1/a-b", "/l1/a_b"}, before

    # The new shape comes first, and must not take the object of the old one
    write_svg(svg, l0=["a_b"], l1=["a-b", "a_b"])
    source.Proxy.sync_file()
    cleanup()
    after = results_of(doc)
    assert set(after) == {"/l0/a_b", *before}, after
    assert before.items() <= after.items(), after


def check_grouped_compound(svg: Path) -> None:
    """A group is not a user of the compound."""
    doc = App.newDocument("Grouped")
    write_svg(svg, l1=["r1"])
    _, action = import_svg(doc, svg)
    name = f"{action.Name}Comp"
    doc.addObject("App::DocumentObjectGroup", "Group").addObject(doc.getObject(name))
    action.Compound = False
    action.recompute()
    cleanup()
    assert doc.getObject(name) is None
    assert set(results_of(doc)) == {"/l1/r1"}


def check_untracked(svg: Path) -> None:
    """Results saved by old versions are found by name. The others can be user copies: kept."""
    write_svg(svg, l1=["r1", "r2"])
    doc = App.newDocument("Untracked")
    _, action = import_svg(doc, svg)
    action_name = action.Name
    doc.removeObject(f"{action_name}Comp")
    for name in results_of(doc).values():
        doc.removeObject(name)
    doc.removeObject(action_name)

    older = doc.addObject("Part::Feature", f"{action_name}_older")
    older.addProperty("App::PropertyString", "SvgPath", "Svg", "")
    older.addProperty("App::PropertyLinkHidden", "SvgAction", "Svg", "")

    _, action = import_svg(doc, svg)
    assert action.Name == action_name, action.Name
    names = {p: n for p, n in results_of(doc).items() if p}
    for name in names.values():
        untrack(doc.getObject(name))

    update(action, "Id", "r1")
    cleanup()
    assert results_of(doc)["/l1/r1"] == names["/l1/r1"], results_of(doc)
    assert doc.getObject(older.Name)
    assert doc.getObject(names["/l1/r2"])


def check_undo(svg: Path) -> None:
    """Undo after a cleanup restores the results. If they are not recorded, FreeCAD crashes."""
    write_svg(svg, l1=["r1", "r2"])
    doc = App.newDocument("Undo")
    doc.UndoMode = 1
    _, action = import_svg(doc, svg)
    before = results_of(doc)
    doc.clearUndos()

    doc.openTransaction("Update")
    update(action, "Id", "r1")
    doc.commitTransaction()
    cleanup()
    assert set(results_of(doc)) == {"/l1/r1"}, results_of(doc)
    assert doc.UndoCount == 2, doc.UndoNames  # noqa: PLR2004
    assert not App.getActiveTransaction()
    doc.undo()
    doc.undo()
    assert results_of(doc) == before, results_of(doc)
    assert action.QueryType == "All", action.QueryType

    # A step opened by someone else is reused, not closed
    doc.clearUndos()
    update(action, "Id", "r2")
    doc.openTransaction("Other")
    cleanup()
    assert App.getActiveTransaction()
    doc.commitTransaction()
    assert doc.UndoNames == ["Other"], doc.UndoNames


def check_reopen(svg: Path) -> None:
    """A query changed but not recomputed is applied after save and reopen."""
    write_svg(svg, l1=["r1", "r2"])
    doc = App.newDocument("Reopen")
    source, action = import_svg(doc, svg)
    assert action.FileHash == source.FileHash
    update(action, "Id", "r1,r2")
    cleanup()

    action.Query = "r2"
    # Other changes do not discard the pending update
    action.Label = "Renamed"
    name = action.Name
    path = str(svg.with_name("reopen.FCStd"))
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    doc.getObject(name).recompute()
    cleanup()
    assert set(results_of(doc)) == {"/l1/r2"}, results_of(doc)


def check_copy(svg: Path) -> None:
    """A copy made by the user does not replace the original, and is never removed."""
    write_svg(svg, l1=["r1"])
    doc = App.newDocument("Copy")
    source, action = import_svg(doc, svg)
    original = doc.getObject(results_of(doc)["/l1/r1"])
    copy = doc.copyObject(original)
    source.Proxy.sync_file()
    cleanup()
    assert doc.getObject(f"{action.Name}Comp").Links == [original]
    # The second update has no original to win over the copy
    for query in ("nothing", "nothing else"):
        update(action, "Id", query)
        cleanup()
        assert list(results_of(doc).values()) == [copy.Name], results_of(doc)
    update(action, "Id", "r1")
    cleanup()
    assert doc.getObject(f"{action.Name}Comp").Links != [copy]


def check_result_in_use(svg: Path) -> None:
    """A result used by another object is kept until it is free."""
    write_svg(svg, l1=["r1", "r2"])
    doc = App.newDocument("InUse")
    _, action = import_svg(doc, svg)
    before = results_of(doc)
    extrusion = doc.addObject("Part::Extrusion", "Extrusion")
    extrusion.Base = doc.getObject(before["/l1/r1"])
    update(action, "Id", "r2")
    cleanup()
    assert results_of(doc) == before, results_of(doc)
    assert extrusion.Base.Name == before["/l1/r1"]

    doc.removeObject(extrusion.Name)
    update(action, "Id", "r2,nothing")
    cleanup()
    assert set(results_of(doc)) == {"/l1/r2"}, results_of(doc)


def check_search(svg: Path) -> None:
    """Special characters are literal, patterns are joined, and empty ones find nothing."""
    write_svg(svg, l1=["a__b", "a_b", "a_xb", "axb", "r1", "Ángulo", "c\\d"])
    doc = App.newDocument("Search")
    source, _ = import_svg(doc, svg)
    db = svg_action.SvgDatabase(source.SqlFile)

    def ids(query: str) -> list[str]:
        return [e.id for e in db.find_by_id(query)]

    assert ids("a__b") == ["a__b"], ids("a__b")
    assert ids("a_b") == ["a_b"], ids("a_b")
    assert ids("a_b,r1,r*") == ["a_b", "r1"], ids("a_b,r1,r*")
    assert ids("Ángulo,R1") == ["r1", "Ángulo"], ids("Ángulo,R1")
    assert ids("c\\d") == ["c\\d"], ids("c\\d")
    assert ids(" , ") == [], ids(" , ")
    assert len(db.find_by_path("/l1/r1,/l1/axb")) == 2  # noqa: PLR2004


def check_output_and_sync(svg: Path) -> None:
    """Planes can be changed back to shapes, and a sync of the same file runs again."""
    write_svg(svg, l1=["r1"])
    doc = App.newDocument("Output")
    source, action = import_svg(doc, svg)
    for output, type_id in (("Planes as datum", "App::Plane"), ("Shape", "Part::FeatureExt")):
        action.OutputType = output
        action.recompute()
        cleanup()
        obj = doc.getObject(results_of(doc)["/l1/r1"])
        assert obj.TypeId == type_id, (output, obj.TypeId)

    doc.removeObject(obj.Name)
    source.Proxy.sync_file()
    cleanup()
    assert set(results_of(doc)) == {"/l1/r1"}, results_of(doc)


def check_plane_style(svg: Path) -> None:
    """Planes changed to shapes get a new object, a reused one keeps the style of the plane."""
    write_svg(svg, l1=["r1"])
    doc = App.newDocument("Style")
    _, action = import_svg(doc, svg)
    action.OutputType = "Planes as geometry"
    action.recompute()
    cleanup()
    plane_id = doc.getObject(results_of(doc)["/l1/r1"]).ID
    action.OutputType = "Shape"
    action.recompute()
    cleanup()
    shape = doc.getObject(results_of(doc)["/l1/r1"])
    assert shape.ID != plane_id
    assert not shape.SvgIsPlane


def check_sketch_document(svg: Path) -> None:
    """Sketches are created in the document of the action, not in the active one."""
    write_svg(svg, l1=["r1"])
    doc = App.newDocument("Sketch")
    _, action = import_svg(doc, svg)
    other = App.newDocument("Other")
    action.OutputType = "Sketch"
    action.recompute()
    cleanup()
    assert not other.Objects, other.Objects
    sketch = doc.getObject(results_of(doc)["/l1/r1"])
    assert sketch.TypeId == "Sketcher::SketchObject", sketch.TypeId
    assert sketch.GeometryCount == 4, sketch.GeometryCount  # noqa: PLR2004


def check_sync_all(svg: Path) -> None:
    """A file changed while the document was closed is synced, one without changes is not."""
    write_svg(svg, l1=["r1"])
    doc = App.newDocument("SyncAll")
    import_svg(doc, svg)
    path = str(svg.with_name("sync_all.FCStd"))
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    write_svg(svg, l1=["r1", "r2"])
    # Reopening gives the internal file a newer date than the change
    os.utime(svg, (0, 0))
    doc = App.openDocument(path)
    App.setActiveDocument(doc.Name)

    sync_file = SvgFileFeature.sync_file
    runs = []
    SvgFileFeature.sync_file = lambda self: (runs.append(1), sync_file(self))
    try:
        for _ in range(2):
            SyncAllSvgFileObject._impl.Activated()  # noqa: SLF001
            cleanup()
    finally:
        SvgFileFeature.sync_file = sync_file
    assert len(runs) == 1, runs
    assert set(results_of(doc)) == {"/l1/r1", "/l1/r2"}, results_of(doc)


def check_foreign_names(svg: Path) -> None:
    """Objects that are not results of the action are not overwritten, nor removed."""
    write_svg(svg, l1=["r1", "r2"])
    doc = App.newDocument("Foreign")
    _, action = import_svg(doc, svg)
    action_name = action.Name
    kept = [doc.getObject(n) for n in (*results_of(doc).values(), f"{action_name}Comp")]
    links = kept[-1].Links
    doc.removeObject(action_name)

    _, action = import_svg(doc, svg)
    assert action.Name == action_name, action.Name
    assert all(o.SvgAction is None for o in kept[:-1])
    assert kept[-1].Links == links
    action.OutputType = "Sketch"
    action.recompute()
    cleanup()
    assert all(doc.getObject(o.Name) for o in kept)

    # FreeCAD names the copy of r1234 as r1235, the name of the next shape
    write_svg(svg, l1=["r1234", "r1235"])
    doc = App.newDocument("CopyName")
    _, action = import_svg(doc, svg)
    update(action, "Id", "r1234")
    cleanup()
    copy = doc.copyObject(doc.getObject(results_of(doc)["/l1/r1234"]))
    update(action, "All", "")
    cleanup()
    assert copy.SvgAction is None
    assert len(doc.getObject(f"{action.Name}Comp").Links) == 2  # noqa: PLR2004


def check_link(svg: Path) -> None:
    """An App::Link answers with the properties of the result, but it is not a result."""
    write_svg(svg, l1=["r1", "r2"])
    doc = App.newDocument("Link")
    _, action = import_svg(doc, svg)
    result = doc.getObject(results_of(doc)["/l1/r1"])
    link = doc.addObject("App::Link", "Link")
    link.LinkedObject = result
    update(action, "Id", "r2")
    cleanup()
    assert result.SvgAction is action


def check_deleted_source(svg: Path) -> None:
    """The results are kept if the source is deleted."""
    write_svg(svg, l1=["r1"])
    doc = App.newDocument("Source")
    source, _ = import_svg(doc, svg)
    doc.removeObject(source.Name)
    doc.recompute()
    cleanup()
    assert set(results_of(doc)) == {"/l1/r1"}


def check_undo_does_not_update(svg: Path) -> None:
    """Undo restores the results by itself, the action must not run in the middle."""
    write_svg(svg, l1=["r1", "r2"])
    doc = App.newDocument("UndoRuns")
    doc.UndoMode = 1
    _, action = import_svg(doc, svg)
    before = results_of(doc)
    doc.openTransaction("Update")
    update(action, "Id", "r1")
    doc.commitTransaction()
    cleanup()
    query = svg_action.SvgActionFeature.execute_query
    runs = []
    svg_action.SvgActionFeature.execute_query = lambda _: runs.append(1) or []
    doc.undo()
    doc.undo()
    svg_action.SvgActionFeature.execute_query = query
    assert not runs
    assert results_of(doc) == before


def check_repeated_ids(svg: Path) -> None:
    """A repeated id does not stop the import."""
    write_svg(svg, l1=["r1", "r1", "r2"])
    doc = App.newDocument("Repeated")
    import_svg(doc, svg)
    assert len(results_of(doc)) == 3, results_of(doc)  # noqa: PLR2004


CASES = (
    check,
    check_names,
    check_grouped_compound,
    check_untracked,
    check_undo,
    check_reopen,
    check_copy,
    check_result_in_use,
    check_search,
    check_output_and_sync,
    check_plane_style,
    check_sketch_document,
    check_sync_all,
    check_foreign_names,
    check_link,
    check_deleted_source,
    check_undo_does_not_update,
    check_repeated_ids,
)

status = 1
try:
    with TemporaryDirectory() as tmp:
        for case in CASES:
            case(Path(tmp) / "check.svg")
    print("OK")
    status = 0
except Exception:  # noqa: BLE001
    traceback.print_exc()
sys.stdout.flush()
sys.stderr.flush()
# FreeCADCmd would open its console and ignore the status
os._exit(status)
