from shapely.geometry import box, Polygon
from qgis.core import (
    QgsWkbTypes,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
)
from qgis.PyQt.QtCore import QObject, QTimer
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtCore import pyqtSlot

import traceback
from math import log2, floor

from ..utils.latlon import epsg4326
from ..settings import settings

# Quadkey imports
from vgrid.dggs import mercantile

from vgrid.utils.constants import DGGS_TYPES
from vgrid.utils.geometry import get_tilecode_resolution_from_scale_denominator


from .cell_label import CellIdVizMixin, should_show_cell_ids
from vgrid.conversion.latlon2dggs import latlon2quadkey

class QuadkeyGrid(CellIdVizMixin, QObject):
    _cell_id_enabled_attr = "quadkey_enabled"
    _cell_id_menu_name = "Copy Quadkey ID"

    def __init__(self, vgridtools, canvas, iface):
        super(QuadkeyGrid, self).__init__()
        self.canvas = canvas
        self.vgridtools = vgridtools
        self.iface = iface

        self.quadkey_marker = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.PolygonGeometry)
        self.quadkey_marker.setStrokeColor(settings.quadkeyColor)
        self.quadkey_marker.setWidth(settings.gridWidth)

        # Quadkey auto-update toggle and debounced extent listener
        self.quadkey_enabled = False
        self._extentTimer = QTimer(self)
        self._extentTimer.setSingleShot(True)
        self._extentTimer.setInterval(150)
        self.canvas.extentsChanged.connect(self._onExtentsChanged)
        self._extentTimer.timeout.connect(self._refreshQuadkeyGridOnExtent)
        self._setup_cell_id_viz()
        self.removeMarker()

    def _onExtentsChanged(self):
        self._extentTimer.start()

    def quadkey_grid(self):
        try:
            # Clear previous grid before drawing a new one
            self.removeMarker()
            self.quadkey_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.quadkey_marker.setStrokeColor(settings.quadkeyColor)
            self.quadkey_marker.setWidth(settings.gridWidth)

            canvas_extent = self.canvas.extent()
            scale = self.canvas.scale()
            show_labels = should_show_cell_ids(scale)
            # Same geometry resolution as Tilecode
            resolution = get_tilecode_resolution_from_scale_denominator(
                scale, relative_depth=8, mm_per_pixel=0.28
            )
            if settings.zoomLevel:
                zoom = 29.1402 - log2(scale)
                self.iface.mainWindow().statusBar().showMessage(
                    f"Zoom: {zoom:.2f} | Quadkey res: {resolution}"
                )
            canvas_crs = self.canvas.mapSettings().destinationCrs()
            if resolution <= 4:
                min_lon, min_lat, max_lon, max_lat = (
                    -180.0,
                    -85.05112878,
                    180.0,
                    85.051128780,
                )
            else:
                # Define bbox in canvas CRS
                extent_polygon_canvas = box(
                    canvas_extent.xMinimum(),
                    canvas_extent.yMinimum(),
                    canvas_extent.xMaximum(),
                    canvas_extent.yMaximum(),
                )

                # Transform extent to EPSG:4326 if needed
                if epsg4326 != canvas_crs:
                    extent_geom = QgsGeometry.fromWkt(extent_polygon_canvas.wkt)
                    trans_to_4326 = QgsCoordinateTransform(
                        canvas_crs, epsg4326, QgsProject.instance()
                    )
                    extent_geom.transform(trans_to_4326)
                    rect = extent_geom.boundingBox()
                    min_lon, min_lat, max_lon, max_lat = (
                        rect.xMinimum(),
                        rect.yMinimum(),
                        rect.xMaximum(),
                        rect.yMaximum(),
                    )
                else:
                    min_lon, min_lat, max_lon, max_lat = (
                        extent_polygon_canvas.bounds[0],
                        extent_polygon_canvas.bounds[1],
                        extent_polygon_canvas.bounds[2],
                        extent_polygon_canvas.bounds[3],
                    )

            tiles = list(
                mercantile.tiles(min_lon, min_lat, max_lon, max_lat, resolution)
            )
            # Iterate over each tile to create features
            for tile in tiles:
                # Get the tile's bounding box in geographic coordinates
                bounds = mercantile.bounds(tile)

                # Create a Shapely polygon
                cell_polygon = Polygon(
                    [
                        (bounds.west, bounds.south),
                        (bounds.east, bounds.south),
                        (bounds.east, bounds.north),
                        (bounds.west, bounds.north),
                        (bounds.west, bounds.south),  # Closing the polygon
                    ]
                )

                cell_geom = QgsGeometry.fromWkt(cell_polygon.wkt)
                if epsg4326 != canvas_crs:
                    cell_geom = QgsGeometry.fromWkt(cell_polygon.wkt)
                    trans = QgsCoordinateTransform(
                        epsg4326, canvas_crs, QgsProject.instance()
                    )
                    cell_geom.transform(trans)
                self.quadkey_marker.addGeometry(cell_geom, None)
                if show_labels:
                    quadkey_id = latlon2quadkey(
                        cell_polygon.centroid.y, cell_polygon.centroid.x, resolution
                    )
                    self._add_cell_id_annotation(quadkey_id, cell_polygon, canvas_crs)

            self.canvas.refresh()

        except Exception as e:
            print(e)
            traceback.print_exc()
            return


    def _cell_id_at_lonlat(self, lon, lat):
        scale = self.canvas.scale()
        resolution = get_tilecode_resolution_from_scale_denominator(
            scale, relative_depth=8, mm_per_pixel=0.28
        )
        return latlon2quadkey(lat, lon, resolution)

    def enable_quadkey(self, enabled: bool):
        self.quadkey_enabled = bool(enabled)
        if not self.quadkey_enabled:
            self.removeMarker()

    def _refreshQuadkeyGridOnExtent(self):
        if self.quadkey_enabled:
            self.quadkey_grid()

    def _get_quadkey_resolution(self, scale):
        # Map scale to zoom, then to Quadkey resolution (same as Tilecode)
        zoom = 29.1402 - log2(scale)
        min_res = DGGS_TYPES["quadkey"]["min_res"]
        max_res = DGGS_TYPES["quadkey"]["max_res"]

        res = max(min_res, floor(zoom * 1.1))

        if res > max_res:
            return max_res
        return res

    @pyqtSlot()
    def removeMarker(self):
        self._clear_cell_id_annotations()
        self.quadkey_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)

    def cleanup(self):
        # Disconnect signals and delete rubber band
        self._teardown_cell_id_viz()
        try:
            self._extentTimer.stop()
            try:
                self._extentTimer.timeout.disconnect(self._refreshQuadkeyGridOnExtent)
            except Exception:  # nosec B110
                pass
            try:
                self.canvas.extentsChanged.disconnect(self._onExtentsChanged)
            except Exception:  # nosec B110
                pass
        except Exception:  # nosec B110
            pass

        try:
            self.quadkey_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.quadkey_marker.deleteLater()
        except Exception:  # nosec B110
            pass
