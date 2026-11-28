
import streamlit as st


HTML = """
<div id="gps-status">GPS tracker is ready.</div>
"""


JS = """
export default function(component) {
    const { data, setStateValue, parentElement } = component;
    const status = parentElement.querySelector("#gps-status");

    // Maintain one tracker across Streamlit reruns
    if (!window.shwasaGpsTracker) {
        window.shwasaGpsTracker = {
            active: null,
            timer: null
        };
    }

    const tracker = window.shwasaGpsTracker;

    // Avoid restarting the timer on ordinary reruns
    if (tracker.active === data.active) {
        return;
    }

    // Clear any previous timer
    if (tracker.timer !== null) {
        clearInterval(tracker.timer);
        tracker.timer = null;
    }

    tracker.active = data.active;

    if (!data.active) {
        status.textContent = "GPS tracking is stopped.";
        return;
    }

    if (!navigator.geolocation) {
        status.textContent = "Geolocation is not supported.";

        setStateValue("location", {
            error: "Geolocation is not supported."
        });

        return;
    }

    status.textContent = "GPS tracking is active.";

    function captureLocation() {
        navigator.geolocation.getCurrentPosition(
            (position) => {
                const coords = position.coords;

                setStateValue("location", {
                    latitude: coords.latitude,
                    longitude: coords.longitude,
                    accuracy: coords.accuracy,
                    timestamp: position.timestamp
                });

                status.textContent =
                    "Last capture: " +
                    new Date(position.timestamp).toLocaleTimeString();
            },
            (error) => {
                setStateValue("location", {
                    error: error.message
                });

                status.textContent = "GPS error: " + error.message;
            },
            {
                enableHighAccuracy: true,
                maximumAge: 0,
                timeout: 20000
            }
        );
    }

    // Capture immediately
    captureLocation();

    // Capture every five minutes
    tracker.timer = setInterval(captureLocation, 300000);
}
"""


gps_component = st.components.v2.component(
    "shwasa_gps_tracker",
    html=HTML,
    js=JS
)


def get_gps_component(active):
    return gps_component(
        data={"active": active},
        key="shwasa_gps",
        on_location_change=lambda: None
    )

