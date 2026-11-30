from shapely.geometry import box
from qgis.core import (
    QgsWkbTypes,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
)
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSlot
from qgis.gui import QgsRubberBand

import h3
from ..utils.latlon import epsg4326
from ..settings import settings
from vgrid.conversion.dggs2geo.h32geo import h32geo
from math import log2, floor
from vgrid.utils.io import validate_coordinate
from vgrid.utils.geometry import get_h3_resolution_from_scale_denominator
from vgrid.utils.constants import DGGS_TYPES
from vgrid.conversion.latlon2dggs import latlon2h3

from .cell_label import CellIdVizMixin, should_show_cell_ids


class H3Grid(CellIdVizMixin, QObject):
    _cell_id_enabled_attr = "h3_enabled"
    _cell_id_menu_name = "Copy H3 ID"

    def __init__(self, vgridtools, canvas, iface):
        super(H3Grid, self).__init__()
        self.canvas = canvas
        self.vgridtools = vgridtools
        self.iface = iface

        self.h3_marker = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.PolygonGeometry)
        self.h3_marker.setStrokeColor(settings.h3Color)
        self.h3_marker.setWidth(settings.gridWidth)

        # H3 auto-update toggle and debounced extent listener
        self.h3_enabled = False
        self._extentTimer = QTimer(self)
        self._extentTimer.setSingleShot(True)
        self._extentTimer.setInterval(150)
        self.canvas.extentsChanged.connect(self._onExtentsChanged)
        self._extentTimer.timeout.connect(self._refreshH3GridOnExtent)
        self._setup_cell_id_viz()
        self.removeMarker()

    def _onExtentsChanged(self):
        self._extentTimer.start()

    def _cell_id_at_lonlat(self, lon, lat):
        scale = self.canvas.scale()
        resolution = get_h3_resolution_from_scale_denominator(
            scale, relative_depth=6, mm_per_pixel=0.28
        )
        return latlon2h3(lat, lon, resolution)

    def _draw_cell(self, cell_id, canvas_crs, show_labels):
        if settings.splitAntimeridian:
            cell_polygon = h32geo(cell_id, fix_antimeridian="split")
        else:
            cell_polygon = h32geo(cell_id, fix_antimeridian="shift_west")
        if epsg4326 != canvas_crs:
            trans_to_canvas = QgsCoordinateTransform(
                epsg4326, canvas_crs, QgsProject.instance()
            )
            cell_geometry = QgsGeometry.fromWkt(cell_polygon.wkt)
            cell_geometry.transform(trans_to_canvas)
        else:
            cell_geometry = QgsGeometry.fromWkt(cell_polygon.wkt)
        self.h3_marker.addGeometry(cell_geometry, None)
        if show_labels:
            self._add_cell_id_annotation(cell_id, cell_polygon, canvas_crs)

    def h3_grid(self):
        try:
            # Clear previous grid before drawing a new one
            self.removeMarker()
            self.h3_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.h3_marker.setStrokeColor(settings.h3Color)
            self.h3_marker.setWidth(settings.gridWidth)

            canvas_extent = self.canvas.extent()
            canvas_crs = QgsProject.instance().crs()

            scale = self.canvas.scale()
            resolution = get_h3_resolution_from_scale_denominator(
                scale, relative_depth=6, mm_per_pixel=0.28
            )
            zoom = 29.1402 - log2(scale)
            show_labels = should_show_cell_ids(scale)
            if settings.zoomLevel:
                self.iface.mainWindow().statusBar().showMessage(
                    f"Zoom: {zoom:.2f} | H3 res: {resolution}"
                )

            if resolution == 0:
                base_cells = h3.get_res0_cells()
                for cell in base_cells:
                    child_cells = h3.cell_to_children(cell, resolution)
                    for child_cell in child_cells:
                        self._draw_cell(child_cell, canvas_crs, show_labels)
            else:
                min_lon, min_lat, max_lon, max_lat = (
                    canvas_extent.xMinimum(),
                    canvas_extent.yMinimum(),
                    canvas_extent.xMaximum(),
                    canvas_extent.yMaximum(),
                )
                # Transform extent to EPSG:4326 if needed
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

                # buffer the extent because the h3.geo_to_cells function only returns the
                # cells that are center_within the extent
                extent_bbox = box(min_lon, min_lat, max_lon, max_lat)

                bbox_cells = h3.geo_to_cells(extent_bbox, resolution)
                for bbox_cell in bbox_cells:
                    self._draw_cell(bbox_cell, canvas_crs, show_labels)
            self.canvas.refresh()

        except Exception:
            return

    def enable_h3(self, enabled: bool):
        self.h3_enabled = bool(enabled)
        if not self.h3_enabled:
            self.removeMarker()

    def _refreshH3GridOnExtent(self):
        if self.h3_enabled:
            self.h3_grid()

    def _get_h3_resolution(self, scale):
        zoom = 29.1402 - log2(scale)
        min_res = DGGS_TYPES["h3"]["min_res"]
        max_res = DGGS_TYPES["h3"]["max_res"]
        res = min(max_res, max(min_res, floor((zoom - 2) * 0.8)))
        return res

    @pyqtSlot()
    def removeMarker(self):
        self._clear_cell_id_annotations()
        self.h3_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)

    def cleanup(self):
        # Disconnect signals and delete rubber band
        self._teardown_cell_id_viz()
        try:
            self._extentTimer.stop()
            try:
                self._extentTimer.timeout.disconnect(self._refreshH3GridOnExtent)
            except Exception:  # nosec B110
                pass
            try:
                self.canvas.extentsChanged.disconnect(self._onExtentsChanged)
            except Exception:  # nosec B110
                pass
        except Exception:  # nosec B110
            pass

        try:
            self.h3_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.h3_marker.deleteLater()
        except Exception:  # nosec B110
            pass
