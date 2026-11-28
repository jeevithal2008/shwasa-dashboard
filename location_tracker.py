
from streamlit_js_eval import get_geolocation


def get_current_location():
    location = get_geolocation()

    if not location:
        return None

    if "error" in location:
        return {
            "error": location["error"]["message"]
        }

    return {
        "latitude": location["coords"]["latitude"],
        "longitude": location["coords"]["longitude"],
        "accuracy": location["coords"]["accuracy"],
        "timestamp": location["timestamp"]
    }
