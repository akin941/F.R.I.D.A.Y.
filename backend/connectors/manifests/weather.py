"""Weather -- Open-Meteo forecast and place search (Phase 15 D4).

A declarative HTTP bridge (`connectors.bridges.http`, ADR-010 amendment
2026-12-04): two keyless GETs to Open-Meteo's public API. **Personal**
data class and personal workspaces only: a home place or its coordinates
are personal data sent to a third party (coordinates are rounded to two
decimals, ~1 km, before they leave). Open-Meteo's free API is for
non-commercial use; data CC BY 4.0 -- every result carries the
attribution. Reads only, opted into approved flows (Phase 15 D1).
"""

from rest_framework import serializers

from connectors.bridges.http import HttpBridge, HttpOperation
from connectors.manifest import (
    KIND_NATIVE,
    STATUS_ACTIVE,
    TOOL_READ,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
    ToolPolicy,
)
from core.channels import CHANNEL_WEB

ATTRIBUTION = "Weather data by Open-Meteo.com (CC BY 4.0)"
PLACE_ATTRIBUTION = "Place data from GeoNames via Open-Meteo.com (CC BY 4.0)"
LANGUAGES = ("tr", "en", "de", "fr", "es")


class ForecastArgs(serializers.Serializer):
    latitude = serializers.FloatField(min_value=-90, max_value=90)
    longitude = serializers.FloatField(min_value=-180, max_value=180)
    days = serializers.IntegerField(min_value=1, max_value=7, required=False, default=3)

    def validate(self, attrs):
        # ~1 km: enough for a forecast, no more precise than needed.
        attrs["latitude"] = round(attrs["latitude"], 2)
        attrs["longitude"] = round(attrs["longitude"], 2)
        return attrs


class PlaceSearchArgs(serializers.Serializer):
    name = serializers.CharField(min_length=2, max_length=80)
    language = serializers.ChoiceField(choices=LANGUAGES, required=False, default="tr")


FORECAST = HttpOperation(
    server_tool="forecast",
    host="api.open-meteo.com",
    path="/v1/forecast",
    query={
        "latitude": "arg:latitude",
        "longitude": "arg:longitude",
        "forecast_days": "arg:days",
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum",
        "timezone": "auto",
    },
    projection={
        "timezone": "timezone",
        "current_time": "current.time",
        "temperature_c": "current.temperature_2m",
        "feels_like_c": "current.apparent_temperature",
        "weather_code": "current.weather_code",
        "wind_kmh": "current.wind_speed_10m",
        "dates": ("daily.time", ""),
        "max_c": ("daily.temperature_2m_max", ""),
        "min_c": ("daily.temperature_2m_min", ""),
        "precipitation_mm": ("daily.precipitation_sum", ""),
        "daily_codes": ("daily.weather_code", ""),
    },
    list_cap=7,
    max_bytes=65_536,
    cache_seconds=600,
    attribution=ATTRIBUTION,
)

PLACE_SEARCH = HttpOperation(
    server_tool="place_search",
    host="geocoding-api.open-meteo.com",
    path="/v1/search",
    query={"name": "arg:name", "language": "arg:language", "count": "5", "format": "json"},
    projection={
        "places": (
            "results",
            {
                "name": "name",
                "country": "country",
                "region": "admin1",
                "latitude": "latitude",
                "longitude": "longitude",
            },
        )
    },
    list_cap=5,
    max_bytes=65_536,
    cache_seconds=86_400,
    attribution=PLACE_ATTRIBUTION,
)

BRIDGE = HttpBridge((FORECAST, PLACE_SEARCH), server_name="open-meteo")

# The sha256 of each operation's declared shape; a changed shape must update
# these (and the version) in the same reviewed commit (the boot check and
# `connectors/tests/test_catalogue.py` compare them).
FORECAST_PIN = "c8afab34dbfbe93118760edeaf9e5e1c6327deab4fd010fc23a16896e279b95b"
PLACE_SEARCH_PIN = "67007a3887040268daa741c140f48f0ec5b07b3f0f9c80fcc5bb6cf5c40b733b"

MANIFEST = ConnectorManifest(
    name="weather",
    version=1,
    display_name="Hava durumu (Open-Meteo)",
    kind=KIND_NATIVE,
    status=STATUS_ACTIVE,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset({CHANNEL_WEB}),
    tools=(
        ToolPolicy(
            name="weather_forecast",
            server_tool="forecast",
            kind=TOOL_READ,
            description=(
                "Current weather and a 1-7 day forecast (°C, km/h, mm) for a latitude and "
                "longitude (rounded to ~1 km). Weather codes follow WMO 4677."
            ),
            argument_serializer=ForecastArgs,
            schema_sha256=FORECAST_PIN,
            label="Hava durumu",
            flow_read=True,
        ),
        ToolPolicy(
            name="weather_place_search",
            server_tool="place_search",
            kind=TOOL_READ,
            description=(
                "Find a place by name (city, town) and return up to five matches with their "
                "country, region, latitude and longitude, for a weather forecast."
            ),
            argument_serializer=PlaceSearchArgs,
            schema_sha256=PLACE_SEARCH_PIN,
            label="Yer arama",
            flow_read=True,
        ),
    ),
)
