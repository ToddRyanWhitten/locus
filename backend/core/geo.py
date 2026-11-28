"""
Geospatial utility functions for Locus.

Provides exact geodesic distance calculations (in meters) between two WGS84
coordinates (latitude, longitude). GeoDjango's PostGIS functions
(ST_DistanceSphere / ST_DWithin) can also be used directly at the database level.
"""

import math
from typing import Tuple


def parse_coordinates(lat, lon) -> Tuple[float, float]:
    """
    Parse and validate WGS84 coordinates.
    Rejects non-numeric types, NaN/Infinity, and out-of-range latitude/longitude.
    Raises ValueError on invalid input.
    """
    if isinstance(lat, bool) or isinstance(lon, bool):
        raise ValueError("Coordinates must be numeric.")
    try:
        parsed_lat = float(lat)
        parsed_lon = float(lon)
    except (TypeError, ValueError) as exc:
        raise ValueError("Coordinates must be valid numbers.") from exc

    if not (math.isfinite(parsed_lat) and math.isfinite(parsed_lon)):
        raise ValueError("Coordinates must be finite numbers.")
    if not (-90.0 <= parsed_lat <= 90.0):
        raise ValueError("Latitude must be between -90 and 90 degrees.")
    if not (-180.0 <= parsed_lon <= 180.0):
        raise ValueError("Longitude must be between -180 and 180 degrees.")
    return parsed_lat, parsed_lon


def calculate_distance_meters(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
    """
    Calculate the great-circle distance in meters between two points
    on the Earth's surface specified in decimal degrees (WGS84).
    """
    lat1, lon1 = parse_coordinates(lat1, lon1)
    lat2, lon2 = parse_coordinates(lat2, lon2)
    earth_radius_meters = 6371008.8  # Mean Earth radius in meters (IUGG)

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    a = min(1.0, max(0.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))

    return round(earth_radius_meters * c, 2)
