"""Home Aware speaks only to entities explicitly mapped by the user."""

DOMAIN = "home_aware"
LIGHTING = "lighting"
HVAC_ZONE = "hvac_zone"
DEFAULTS = {
    "vacancy": 300,
    "hold": 60,
    "dark_below": 50,
    "day_brightness": 100,
    "night_brightness": 25,
    "day_kelvin": 4500,
    "night_kelvin": 2200,
}
