from qgis.core import (
    QgsWkbTypes,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsProject,
)
from qgis.PyQt.QtCore import QObject, QTimer
from qgis.gui import QgsRubberBand
from qgis.PyQt.QtCore import pyqtSlot

from math import log2, floor

from ..utils.latlon import epsg4326
from ..settings import settings
from vgrid.utils.io import validate_coordinate
from vgrid.utils.antimeridian import fix_polygon

# DGGAL imports
from dggal import *
from vgrid.utils.geometry import dggal_to_geo
from vgrid.utils.constants import DGGAL_TYPES

# Initialize dggal application
app = Application(appGlobals=globals())
pydggal_setup(app)


from .cell_label import CellIdVizMixin, should_show_cell_ids
from vgrid.conversion.latlon2dggs import latlon2dggal

class DGGALRTEA9RGrid(CellIdVizMixin, QObject):
    _cell_id_enabled_attr = "dggal_enabled"
    _cell_id_menu_name = "Copy DGGAL RTEA9R ID"

    def __init__(self, vgridtools, canvas, iface):
        super(DGGALRTEA9RGrid, self).__init__()
        self.canvas = canvas
        self.vgridtools = vgridtools
        self.iface = iface

        self.dggal_marker = QgsRubberBand(self.canvas, QgsWkbTypes.GeometryType.PolygonGeometry)
        self.dggal_marker.setStrokeColor(settings.dggal_rtea9rColor)
        self.dggal_marker.setWidth(settings.gridWidth)

        # DGGAL auto-update toggle and debounced extent listener
        self.dggal_enabled = False
        self._extentTimer = QTimer(self)
        self._extentTimer.setSingleShot(True)
        self._extentTimer.setInterval(150)
        self.canvas.extentsChanged.connect(self._onExtentsChanged)
        self._extentTimer.timeout.connect(self._refreshDGGALGridOnExtent)
        self._setup_cell_id_viz()
        self.removeMarker()

        # Initialize DGGAL instance for rtea9r type
        self.dggs_type = "rtea9r"
        dggs_class_name = DGGAL_TYPES[self.dggs_type]["class_name"]
        self.dggrs = globals()[dggs_class_name]()

    def _onExtentsChanged(self):
        self._extentTimer.start()

    def dggal_grid(self):
        try:
            # Clear previous grid before drawing a new one
            self.removeMarker()
            self.dggal_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.dggal_marker.setStrokeColor(settings.dggal_rtea9rColor)
            self.dggal_marker.setWidth(settings.gridWidth)

            canvas_extent = self.canvas.extent()
            canvas_crs = QgsProject.instance().crs()

            scale = self.canvas.scale()
            show_labels = should_show_cell_ids(scale)
            resolution = self.dggrs.getLevelFromScaleDenominator(
                scale, relativeDepth=5, mmPerPixel=0.28
            )
            if settings.zoomLevel:
                zoom = 29.1402 - log2(scale)
                self.iface.mainWindow().statusBar().showMessage(
                    f"Zoom: {zoom:.2f} | DGGAL RTEA9R res: {resolution}"
                )

            # Define bbox in canvas CRS
            if resolution <= 2:
                min_lon, min_lat, max_lon, max_lat = -180, -90, 180, 90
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
            ll = GeoPoint(min_lat, min_lon)
            ur = GeoPoint(max_lat, max_lon)
            geo_extent = GeoExtent(ll, ur)

            # Get zones for the current extent and resolution
            zones = self.dggrs.listZones(resolution, geo_extent)
            for zone in zones:
                try:
                    zone_id = self.dggrs.getZoneTextID(zone)
                    # Convert zone to geometry using dggal_to_geo
                    cell_polygon = dggal_to_geo(self.dggs_type, zone_id)
                    if settings.splitAntimeridian:
                        cell_polygon = fix_polygon(cell_polygon)

                    if epsg4326 != canvas_crs:
                        trans_to_canvas = QgsCoordinateTransform(
                            epsg4326, canvas_crs, QgsProject.instance()
                        )
                        cell_polygon = fix_polygon(cell_polygon)
                        cell_geometry = QgsGeometry.fromWkt(cell_polygon.wkt)
                        cell_geometry.transform(trans_to_canvas)
                    else:
                        cell_geometry = QgsGeometry.fromWkt(cell_polygon.wkt)
                    self.dggal_marker.addGeometry(cell_geometry, None)
                    if show_labels:
                        self._add_cell_id_annotation(zone_id, cell_polygon, canvas_crs)

                except Exception:  # nosec B112
                    continue

            self.canvas.refresh()

        except Exception:
            return


    def _cell_id_at_lonlat(self, lon, lat):
        scale = self.canvas.scale()
        resolution = self.dggrs.getLevelFromScaleDenominator(
            scale, relativeDepth=5, mmPerPixel=0.28
        )
        return latlon2dggal(self.dggs_type, lat, lon, resolution)

    def enable_dggal(self, enabled: bool):
        self.dggal_enabled = bool(enabled)
        if not self.dggal_enabled:
            self.removeMarker()

    def _refreshDGGALGridOnExtent(self):
        if self.dggal_enabled:
            self.dggal_grid()

    def _get_dggal_resolution(self, scale):
        # Map scale to zoom, then to DGGAL resolution

        zoom = 29.1402 - log2(scale)
        # DGGAL resolution mapping - similar to other grids
        min_res = DGGAL_TYPES[self.dggs_type]["min_res"]
        max_res = DGGAL_TYPES[self.dggs_type]["max_res"]

        res = max(min_res, int(floor(zoom / 1.7)))

        # Respect configured bounds (DGGAL typically supports 0-33)
        if res > max_res:
            return max_res
        return res

    @pyqtSlot()
    def removeMarker(self):
        self._clear_cell_id_annotations()
        self.dggal_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)

    def cleanup(self):
        # Disconnect signals and delete rubber band
        self._teardown_cell_id_viz()
        try:
            self._extentTimer.stop()
            try:
                self._extentTimer.timeout.disconnect(self._refreshDGGALGridOnExtent)
            except Exception:  # nosec B110
                pass
            try:
                self.canvas.extentsChanged.disconnect(self._onExtentsChanged)
            except Exception:  # nosec B110
                pass
        except Exception:  # nosec B110
            pass

        try:
            self.dggal_marker.reset(QgsWkbTypes.GeometryType.PolygonGeometry)
            self.dggal_marker.deleteLater()
        except Exception:  # nosec B110
            pass
