# SPDX-License: LGPL-2.1-or-later
# (c) 2025 Frank David Martínez Muñoz. <mnesarco at gmail.com>

from __future__ import annotations

import re
from contextlib import contextmanager
from enum import Enum

import FreeCAD as App

from ..config import resources
from ..svg.database import SvgDatabase, SvgEntity
from ..vendor.fcapi import fpo
from ..vendor.fcapi.lang import translate
from ..vendor.fcapi.utils import run_later
from . import transformations as trsf
from .svg_object import (
    FeatureBuilder,
    SvgPartFeature,
    SvgPlaneFeature,
    SvgSketchFeature,
    SvgSketchFastFeature,
)
from typing import TYPE_CHECKING, ClassVar

if TYPE_CHECKING:
    from ..vendor.fcapi.fpo import events
    from Part import Shape  # type: ignore
    from FreeCAD import Document, DocumentObject  # type: ignore
    from collections.abc import Generator


class QueryType(Enum):
    """Query criteria."""

    ById = "Id"
    ByLabel = "Label"
    ByTag = "Tag"
    ByPath = "Path"
    ByGroup = "Group"
    All = "All"


class ShapeOutput(Enum):
    """Shape output type."""

    Shape = "Shape"
    Vertices = "Vertices"
    Edges = "Edges"
    Wires = "Wires"
    Faces = "Faces"
    CenterOfGravity = "Center of mass"
    CenterOfBoundingBox = "Center of bounding box"
    BoundingBox = "Bounding box"
    Sketch = "Sketch"
    SketchFast = "Fast Sketch"
    PlanesGeom = "Planes as geometry"
    PlanesDatum = "Planes as datum"


@fpo.view_proxy(icon=resources.icon("svg-query.svg"))
class SvgActionViewProvider(fpo.ViewProxy):
    """View provider for Svg actions."""

    Default = fpo.DisplayMode(is_default=True)

    def on_edit_start(self, event: events.EditStartEvent) -> bool:
        if event.mode == fpo.EditMode.Default:
            from .svg_action_task import ActionTaskPanel

            self.task_panel = ActionTaskPanel(event.source.Proxy)
            self.task_panel.show()
            return True
        return False

    def on_edit_end(self, event: events.EditEndEvent) -> bool:
        return event.mode == fpo.EditMode.Default

    def on_dbl_click(self, event: events.DoubleClickEvent) -> bool:
        event.view_provider.Document.setEdit(self.Object, fpo.EditMode.Default)
        return True


@fpo.proxy(view_proxy=SvgActionViewProvider, subtype="Svg::Action")
class SvgActionFeature(fpo.DataProxy):
    """Action DocumentObject Proxy."""

    source = fpo.PropertyLinkHidden(mode=fpo.PropertyMode.Hidden)

    query_type = fpo.PropertyEnumeration(
        enum=QueryType,
        section="Query",
        default=QueryType.ById,
        description=("Search type"),
    )

    query = fpo.PropertyString(
        section="Query",
        description=(
            "Search criteria, accepts '*' as wildcard and comma separated discrete values"
        ),
    )

    output_type = fpo.PropertyEnumeration(
        enum=ShapeOutput,
        section="Output",
        default=ShapeOutput.Shape,
        description=("How to interpret/transform the imported svg objects."),
    )

    compound = fpo.PropertyBool(
        default=True,
        section="Output",
        description="If True, the result of the query will be added to a compound.",
    )

    file_hash = fpo.PropertyString(
        mode=fpo.PropertyMode.Hidden | fpo.PropertyMode.NoRecompute | fpo.PropertyMode.Output,
    )

    _dirty: bool = False

    _must_recompute: ClassVar[set[str]] = {
        "QueryType",
        "OutputType",
        "Compound",
        "Query",
        "Source",
    }

    _immediate_recompute: ClassVar[set[str]] = {
        "QueryType",
        "OutputType",
        "Compound",
    }

    def _hash_changed(self) -> bool:
        return self.source and self.file_hash != self.source.FileHash

    def on_change(self, event: events.PropertyChangedEvent) -> None:
        # Undo and redo restore the results too, an update in the middle would change them again
        if event.source.Document.Transacting:
            return
        property_name = event.property_name
        if property_name in self._must_recompute:
            self._dirty = True
            # Saved with the document, so a pending update is not lost on reopen
            self.file_hash = ""
        if property_name in self._immediate_recompute:
            event.source.recompute()

    def execute_query(self) -> list[SvgEntity]:
        query = self.query
        db = SvgDatabase(self.source.SqlFile)
        match self.query_type:
            case QueryType.ById:
                return db.find_by_id(query)
            case QueryType.ByPath:
                return db.find_by_path(query)
            case QueryType.ByTag:
                return db.find_by_tag(query)
            case QueryType.ByLabel:
                return db.find_by_label(query)
            case QueryType.ByGroup:
                return db.find_by_group(query)
            case _:
                return db.find_all()

    def select_behavior(self) -> FeatureBuilder:  # noqa: C901, PLR0911
        match self.output_type:
            case ShapeOutput.Sketch:
                return FeatureBuilder(SvgSketchFeature, trsf.passthrough)
            case ShapeOutput.SketchFast:
                return FeatureBuilder(SvgSketchFastFeature, trsf.passthrough)
            case ShapeOutput.Vertices:
                return FeatureBuilder(SvgPartFeature, trsf.shape_to_vertices)
            case ShapeOutput.Edges:
                return FeatureBuilder(SvgPartFeature, trsf.shape_to_edges)
            case ShapeOutput.Wires:
                return FeatureBuilder(SvgPartFeature, trsf.shape_to_wires)
            case ShapeOutput.Faces:
                return FeatureBuilder(SvgPartFeature, trsf.shape_to_faces)
            case ShapeOutput.CenterOfGravity:
                return FeatureBuilder(SvgPartFeature, trsf.shape_to_center_of_gravity)
            case ShapeOutput.BoundingBox:
                return FeatureBuilder(SvgPartFeature, trsf.shape_to_boundbox)
            case ShapeOutput.CenterOfBoundingBox:
                return FeatureBuilder(SvgPartFeature, trsf.shape_to_boundbox_center)
            case ShapeOutput.PlanesGeom:
                return FeatureBuilder(
                    SvgPlaneFeature,
                    trsf.shape_to_planes,
                    {"PlaneMode": "Geometry"},
                )
            case ShapeOutput.PlanesDatum:
                return FeatureBuilder(
                    SvgPlaneFeature,
                    trsf.shape_to_edge,
                    {"PlaneMode": "Datum"},
                )
            case _:
                return FeatureBuilder(SvgPartFeature, trsf.passthrough)

    def _is_untracked_result(self, obj: DocumentObject) -> bool:
        """Detect results saved without SvgAction/SvgPath by versions with that bug."""
        return (
            "SvgAction" in obj.PropertiesList
            and obj.SvgAction is None
            and not obj.SvgPath
            # Older than the action: result of a deleted action that had the same name
            and obj.ID > self.Object.ID
        )

    def _compound_name(self) -> str:
        action = self.Object
        name = f"{action.Name}Comp"
        # Older than the action: compound of a deleted action that had the same name
        while (obj := action.Document.getObject(name)) and obj.ID < action.ID:
            name += "_"
        return name

    @contextmanager
    def clean_objects(self) -> Generator[dict[str, str], None, None]:
        parent = self.Object
        # Cleared first: a failed update must not feed a cleanup already queued by a previous one
        self._pending_remove = None
        pending = {}
        for obj in parent.Document.Objects:
            # Not hasattr: an App::Link also answers with the properties of its target
            if "SvgAction" not in obj.PropertiesList or obj.SvgAction is not parent:
                continue
            if pending.setdefault(obj.SvgPath, obj.Name) != obj.Name:
                # Copy made by the user: the oldest object is the result, the copy is released
                obj.setPropertyStatus("SvgAction", "-ReadOnly")
                obj.SvgAction = None
                obj.setPropertyStatus("SvgAction", "ReadOnly")
        # No try/finally: a failed update must not remove the previous results
        yield pending
        self._pending_remove = pending
        if pending:
            run_later(lambda: self.remove_orphans(self.Object.Document))

    def validate(self) -> bool:
        query = self.query
        return not (self.query_type != QueryType.All and (query is None or query.strip() == ""))

    def on_execute(self, event: fpo.events.ExecuteEvent) -> None:
        # Without a source there is nothing to update from: the results are kept
        if not self.source or not (self._hash_changed() or self._dirty):
            return

        with self.clean_objects() as existing_names:
            # An empty result must still reach update_compound to drop the old compound
            objects = self.execute_query() if self.validate() else []
            action = event.source
            builder = self.select_behavior()
            base_name = action.Name
            comp_name = self._compound_name()
            comp_label = f"{action.Label}.Comp"
            compound = []
            used = set()
            create_compound = all((
                self.compound,
                self.output_type != ShapeOutput.Sketch,
                self.output_type != ShapeOutput.PlanesDatum,
                self.output_type != ShapeOutput.PlanesGeom,
            ))

            # Results not matched by path, can be reused by name
            free = set(existing_names.values()) - {existing_names.get(o.path) for o in objects}

            for item in objects:
                # FreeCAD replaces these characters in object names, getObject needs the final name
                # shortcut: non-ASCII ids are not matched on FreeCAD 1.0, remove when 1.0 is dropped
                default_name = re.sub(r"\W", "_", f"{base_name}_{item.id}")
                name = existing_names.pop(item.path, None)
                if name is None:
                    name = default_name
                    # Any other object with that name is not ours to overwrite
                    while (
                        name not in free
                        and (other := action.Document.getObject(name))
                        and not self._is_untracked_result(other)
                    ):
                        name += "_"
                    free.discard(name)
                if obj := builder(item, name, action):
                    used.add(obj.Name)
                    if create_compound:
                        compound.append(obj)
                else:
                    existing_names[item.path] = name

            # Objects reused by name (untracked, or moved to another svg path) are not orphans
            for key in [k for k, name in existing_names.items() if name in used]:
                del existing_names[key]

            self.update_compound(
                comp_name,
                comp_label,
                compound,
                existing_names,
            )

            self.file_hash = self.source.FileHash
            self._dirty = False

    def update_compound(
        self,
        comp_name: str,
        comp_label: str,
        compound: list[Shape],
        existing_names: dict[str, str],
    ) -> None:
        doc = self.Object.Document
        if compound:
            obj = doc.getObject(comp_name)
            if not obj:
                obj = doc.addObject("Part::Compound", comp_name)
                obj.addExtension("Part::AttachExtensionPython")
                obj.changeAttacherType("Attacher::AttachEnginePlane")
            obj.Links = compound
            obj.Label = comp_label
            obj.recompute()
        else:
            existing_names["__compound__"] = comp_name
            if obj := doc.getObject(comp_name):
                for child in obj.Links:
                    if vo := getattr(child, "ViewObject", None):
                        vo.Visibility = True

    def remove_orphans(self, doc: Document) -> None:
        # Reversed: the compound goes first, so it does not count as a user of its links
        names = list(reversed((self._pending_remove or {}).values()))
        self._pending_remove = None
        comp_name = self._compound_name()
        # Undo crashes if removed objects are not recorded. An open step is reused, not closed.
        # App level calls: in FreeCAD 1.0, doc.commitTransaction leaves an empty step open
        own_step = not App.getActiveTransaction()
        if own_step:
            App.setActiveTransaction(translate("SvgWB", "Update {}").format(self.Object.Name))
        try:
            for name in names:
                obj = doc.getObject(name)
                if not obj:
                    continue
                # Objects used by others are kept. Our compound, groups and other containers
                # do not count as users
                in_use = any(
                    o.Name != comp_name and not o.hasExtension("App::GroupExtension")
                    for o in obj.InList
                )
                if not in_use:
                    doc.removeObject(name)
        finally:
            if own_step:
                App.closeActiveTransaction()
