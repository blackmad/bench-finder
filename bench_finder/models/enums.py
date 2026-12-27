from enum import StrEnum


class DataSource(StrEnum):
    OSM = "OSM"
    # maps scraped to a snapshot file (scrape_maps, import_listings)
    DE_BUURT = "DE_BUURT"  # de-buurt.nl's buurtbankjes map
    GOOGLE_LIST = "GOOGLE_LIST"  # a shared Google Maps list
    KLIMAATMUSEUM = "KLIMAATMUSEUM"  # the raised climate benches (data/listings)
    MAPILLARY = "MAPILLARY"  # Mapillary's own bench detections (mapillary_archive)
    BGT = "BGT"  # the city's street-furniture register (import_bgt)
    REPORT = "REPORT"  # a visitor's missing-bench report (bench_finder.reports)
    SWEEP = "SWEEP"  # seen in the city's panoramas, checked by eye (bench_finder.sweep)
    AERIAL = "AERIAL"  # seen in PDOK aerial photos, then in the city's panoramas (automatic gates)


class DetectionSource(StrEnum):
    ROBOFLOW = "ROBOFLOW"
    ULTRALYTICS = "ULTRALYTICS"
    MULTI_MODEL = "MULTI_MODEL"
    NONE = "NONE"


class BenchCandidateStatus(StrEnum):
    PENDING = "pending"
    IMAGE_DOWNLOAD_DONE = "image_download_done"
    DETECTION_DONE = "detection_done"


class SearchStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"


class BenchReportType(StrEnum):
    BAD_DETECTION = "bad_detection"
    INCORRECT_LOCATION = "incorrect_location"
    POOR_IMAGE_QUALITY = "poor_image_quality"


class BenchReportStatus(StrEnum):
    PENDING = "pending"
    REVIEWED = "reviewed"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class MissingBenchReportStatus(StrEnum):
    PENDING = "pending"
    VERIFIED = "verified"
    ADDED = "added"
    DISMISSED = "dismissed"


class LocationMethod(StrEnum):
    GPS = "gps"
    MAP_CLICK = "map_click"


class BenchUserStatus(StrEnum):
    BEEN = "been"
    WANT_TO_GO = "want_to_go"
    FAVORITE = "favorite"


class ImageKind(StrEnum):
    """What an images row holds."""

    AIMED = "aimed"  # perspective view aimed at the bench
    FRAMED = "framed"  # an aimed view framed by hand in the hero explorer
    SUGGESTED = "suggested"  # a Street View camera a visitor framed on the site
    SCENIC = (
        "scenic"  # a wide 4:3 view toward what the bench faces (bench_finder.scenic)
    )
    PANO = "pano"  # raw panorama
    LEGACY = "legacy"  # pre-resurrection rows
    PRIVACY_HELD = "privacy_held"  # preserved capture withheld from every publish path


class ImageSource(StrEnum):
    """Source of the street view image."""

    STREETVIEW_API = "streetview_api"  # Google Street View Static API
    STREETVIEW_STREETLEVEL = (
        "streetview_streetlevel"  # Google Street View via streetlevel library
    )
    APPLE_STREETLEVEL = "apple_streetlevel"  # Apple Look Around via streetlevel library
    AMSTERDAM_PANORAMA = "amsterdam_panorama"  # City of Amsterdam panoramas (open data)
