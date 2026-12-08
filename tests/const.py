"""Constants for tests."""

VERSION = "1"

API_KEY = "actual_abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG"

URL = "http://actual.local:5006"

HEADERS = {
    "User-Agent": f"python-actualbudget/{VERSION}",
    "X-ACTUAL-TOKEN": API_KEY,
}
