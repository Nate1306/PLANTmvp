# PlantBot

## Publish on GitHub Pages
1. Create a repository and upload `index.html` (and `main.py`, `README.md`).
2. Settings > Pages > Source: "Deploy from a branch", branch `main`, folder `/ (root)`.
3. Open the address GitHub shows. It is HTTPS, which Bluetooth and USB need.

Local test: `python -m http.server 8000`, then open http://localhost:8000

## Set up the ESP32 (once)
1. In Thonny, save `main.py` to the MicroPython device.
2. Press reset. Close Thonny before connecting over USB from the site.

## Use
1. Connect (Bluetooth or USB).
2. Calibrate the sensor: dry in air, then in water.
3. Pick or photograph a plant, set pot size and pump flow, press Send.

Pump flow: run the pump into a measuring cup for 10 seconds and divide the ml by 10.

The ESP32 saves received settings in `config.json`. Uploading a `main.py` with different values overrides them.

Never commit an API key.

Note: anyone near the device can connect over Bluetooth and change its settings. Fine for a demo, not for unattended use.

## Several machines
Upload the same `main.py` to every ESP32. Each board names itself (for example `PlantBot-A1B2`).
On "My machines", add a machine, then connect its board. Use "Blink its light" to see which pot is selected.
Machine settings are saved in the browser you use. Connections must be reopened after reloading the page.
