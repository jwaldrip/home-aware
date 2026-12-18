# Home Aware acceptance

Add a room in Home Assistant, see what it would do without a device call, enable lighting, then turn a light off once and have it stay off while the room remains occupied.

In a Python 3.14 environment with Home Assistant Core 2026.12.2 installed, run `python -m unittest discover -s tests -p 'test_entry.py' -v` at the repository root. The test loads the custom integration through Core, submits the native flow, and records service calls against synthetic room entities. Expect `observe=0 entry=1 after_off=0` and `OK`. A missing room input, extra command or failed load must fail the run.

Install the public repository by URL under Settings > Marketplace, restart Home Assistant when prompted, and add Home Aware under Settings > Devices & services. Use one room with a motion or occupancy sensor, a dimmable light and a wall button that already controls it. Leave control off to inspect the proposed action. Remove that light from other automatic controllers before enabling lighting. Enter, press off once and remain present through the next adjustment. Check that the light stays off, then leave through the vacancy timeout and re-enter. Check the logbook for competing calls. Switch control off to stop automatic writes.

Physical switch latency and appliance response require a test on the installed hardware. Record the integration version, the observed response and any conflicting writer before enabling more rooms. No automated test uses a live home.
