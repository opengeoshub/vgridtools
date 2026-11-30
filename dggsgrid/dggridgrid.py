# -*- coding: utf-8 -*-
"""Canvas overlay grids for DGGRID types (same pattern as DGGAL Viz)."""

from math import floor, log2

from qgis.core import (
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
    QgsWkbTypes,
)
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSlot

from vgrid.utils.constants import DGGRID_TYPES
from vgrid.utils.io import is_full_world_bbox, validate_coordinate

from ..settings import settings
from ..utils.dggrid_instance import (
    DGGRID_TYPES_NO_ANTIMERIDIAN,
    build_dggrid_options,
    cached_latlon2dggrid,
    generate_grid_qgis,
    get_plugin_dggrid_instance,
    normalize_dggrid_cell_id,
)
from ..utils.latlon import epsg4326

# Map canvas zoom → DGGRID resolution: res = floor(zoom * k), per type (see webdggrid / MapLibre viz).
_DGGRID_RESOLUTION_SCALE_K = {
    "ISEA4T": 0.95,
    "FULLER4T": 0.95,
    "ISEA4D": 0.95,
    "FULLER4D": 0.95,
    "ISEA3H": 1.15,
    "FULLER3H": 1.15,
    "ISEA4H": 0.95,
    "FULLER4H": 0.95,
    "IGEO7": 0.65,
    "ISEA7H": 0.65,
    "FULLER7H": 0.65,
}


from .cell_label import CellIdVizMixin, should_show_cell_ids

class DGGRIDGrid(CellIdVizMixin, QObject):
    _cell_id_enabled_attr = "dggrid_enabled"
    _cell_id_menu_name = "Copy DGGRID ID"

    def __init__(self, vgridtools, canvas, iface, dggs_type: str):
        super().__init__()
        self.vgridtools = vgridtools
        self.canvas = canvas
        self.iface = iface
        self.dggs_type = dggs_type
        self._cell_id_menu_name = f"Copy DGGRID {dggs_type} ID"

        self.dggrid_marker = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.PolygonGeometry)
        self.dggrid_marker.setStrokeColor(self._grid_color())
        self.dggrid_marker.setWidth(settings.gridWidth)

        self.dggrid_enabled = False
        self._extentTimer = QTimer(self)
        self._extentTimer.setSingleShot(True)
        self._extentTimer.setInterval(150)
        self.canvas.extentsChanged.connect(self._onExtentsChanged)
        self._extentTimer.timeout.connect(self._refreshDGGRIDGridOnExtent)
        self._setup_cell_id_viz()
        self.removeMarker()

    def _grid_color(self):
        return getattr(
            settings, f"dggrid_{self.dggs_type.lower()}Color", settings.isea3hColor
        )

    def _onExtentsChanged(self):
        self._extentTimer.start()

    def _resolution_from_scale(self, scale: float) -> int:
        cfg = DGGRID_TYPES[self.dggs_type]
        zoom = 29.1402 - log2(scale)
        k = _DGGRID_RESOLUTION_SCALE_K.get(self.dggs_type, 1.0)
        res = int(floor(zoom * k))
        return min(cfg["max_res"], max(cfg["min_res"], res))

    def dggrid_grid(self):
        try:
            self.removeMarker()
            self.dggrid_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.dggrid_marker.setStrokeColor(self._grid_color())
            self.dggrid_marker.setWidth(settings.gridWidth)

            canvas_extent = self.canvas.extent()
            canvas_crs = QgsProject.instance().crs()
            scale = self.canvas.scale()
            show_labels = should_show_cell_ids(scale)
            resolution = self._resolution_from_scale(scale)

            if settings.zoomLevel:
                zoom = 29.1402 - log2(scale)
                self.iface.mainWindow().statusBar().showMessage(
                    f"Zoom: {zoom:.2f} | DGGRID {self.dggs_type} res: {resolution}"
                )

            if resolution <= 3:
                min_lon, min_lat, max_lon, max_lat = -180, -90, 180, 90
                bbox = [min_lon, min_lat, max_lon, max_lat]
            else:
                min_lon, min_lat, max_lon, max_lat = (
                    canvas_extent.xMinimum(),
                    canvas_extent.yMinimum(),
                    canvas_extent.xMaximum(),
                    canvas_extent.yMaximum(),
                )
                if epsg4326 != canvas_crs:
                    trans_to_4326 = QgsCoordinateTransform(
                        canvas_crs, epsg4326, QgsProject.instance()
                    )
                    transformed_extent = trans_to_4326.transform(canvas_extent)
                    min_lon, min_lat, max_lon, max_lat = (
                        transformed_extent.xMinimum(),
                        transformed_extent.yMinimum(),
                        transformed_extent.xMaximum(),
                        transformed_extent.yMaximum(),
                    )
                min_lon, min_lat, max_lon, max_lat = validate_coordinate(
                    min_lon, min_lat, max_lon, max_lat
                )
                if is_full_world_bbox([min_lon, min_lat, max_lon, max_lat]) or (
                    max_lon - min_lon
                ) >= 350:
                    bbox = None
                else:
                    bbox = [min_lon, min_lat, max_lon, max_lat]

            split_antimeridian = (
                settings.splitAntimeridian
                and self.dggs_type not in DGGRID_TYPES_NO_ANTIMERIDIAN
            )
            densification = settings.dggridDensificationSpinBox
            options = build_dggrid_options(densification)
            gdf = generate_grid_qgis(
                get_plugin_dggrid_instance(),
                self.dggs_type,
                resolution,
                bbox,
                output_address_type="SEQNUM",
                split_antimeridian=split_antimeridian,
                aggregate=False,
                options=options,
            )
            if gdf is None or gdf.empty:
                return

            trans_to_canvas = None
            if epsg4326 != canvas_crs:
                trans_to_canvas = QgsCoordinateTransform(
                    epsg4326, canvas_crs, QgsProject.instance()
                )

            id_candidates = [
                f"dggrid_{self.dggs_type.lower()}",
                "name",
                "seqnum",
                "global_id",
            ]
            for _, row in gdf.iterrows():
                geom = row.geometry
                if geom is None or geom.is_empty:
                    continue
                try:
                    cell_geom = QgsGeometry.fromWkt(geom.wkt)
                    if trans_to_canvas is not None:
                        cell_geom.transform(trans_to_canvas)
                    self.dggrid_marker.addGeometry(cell_geom, None)
                    if show_labels:
                        cell_id = None
                        for col in id_candidates:
                            if col in row.index and row[col] is not None:
                                cell_id = normalize_dggrid_cell_id(row[col])
                                break
                        if cell_id is not None:
                            self._add_cell_id_annotation(cell_id, geom, canvas_crs)
                except Exception:  # nosec B112
                    continue

            self.canvas.refresh()
        except Exception:
            return


    def _cell_id_at_lonlat(self, lon, lat):
        scale = self.canvas.scale()
        resolution = self._resolution_from_scale(scale)
        cell_id = cached_latlon2dggrid(
            get_plugin_dggrid_instance(),
            self.dggs_type,
            lat,
            lon,
            resolution,
            output_address_type="SEQNUM",
        )
        return normalize_dggrid_cell_id(cell_id) if cell_id is not None else None

    def enable_dggrid(self, enabled: bool):
        self.dggrid_enabled = bool(enabled)
        if not self.dggrid_enabled:
            self.removeMarker()

    def _refreshDGGRIDGridOnExtent(self):
        if self.dggrid_enabled:
            self.dggrid_grid()

    @pyqtSlot()
    def removeMarker(self):
        self._clear_cell_id_annotations()
        self.dggrid_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)

    def cleanup(self):
        self._teardown_cell_id_viz()
        try:
            self._extentTimer.stop()
            try:
                self._extentTimer.timeout.disconnect(self._refreshDGGRIDGridOnExtent)
            except Exception:  # nosec B110
                pass
            try:
                self.canvas.extentsChanged.disconnect(self._onExtentsChanged)
            except Exception:  # nosec B110
                pass
        except Exception:  # nosec B110
            pass
        try:
            self.dggrid_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.dggrid_marker.deleteLater()
        except Exception:  # nosec B110
            pass
