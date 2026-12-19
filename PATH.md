# Home Aware acceptance

Add a room in Home Assistant, see what it would do without a device call, enable lighting, then turn a light off once and have it stay off while the room remains occupied.

In a Python 3.14 environment with Home Assistant Core 2026.12.2 installed, run `python -m unittest discover -s tests -p 'test_entry.py' -v` at the repository root. The test loads the custom integration through Core, submits the native flow, and records service calls against synthetic room entities. Expect `observe=0 entry=1 after_off=0` and `OK`. A missing room input, extra command or failed load must fail the run.

Install the public repository by URL under Settings > Marketplace, restart Home Assistant when prompted, and add Home Aware under Settings > Devices & services. Use one room with a motion or occupancy sensor, a dimmable light and a wall button that already controls it. Leave control off to inspect the proposed action. Remove that light from other automatic controllers before enabling lighting. Enter, press off once and remain present through the next adjustment. Check that the light stays off, then leave through the vacancy timeout and re-enter. Check the logbook for competing calls. Switch control off to stop automatic writes.

Physical switch latency and appliance response require a test on the installed hardware. Record the integration version, the observed response and any conflicting writer before enabling more rooms. No automated test uses a live home.

## Spatial layout and Atlas

Walk a LiDAR device through connected rooms, review the measured geometry in Home Aware Scan, then build a private `.haatlas` file locally. Import that file through the Atlas card as an administrator. Check the proposed areas and opening endpoints, map a door contact and confirm a light's position. The plan, dollhouse and photographic view must agree about the room and the device. Importing a model must not enable any switch. Activate spatial rules separately. A closed or unknown door must stop a shared reading from crossing it.

Run `python -m unittest discover -s tests -p 'test_atlas*.py' -v` with the same Core environment. These checks use a disposable HTTP server, real Home Assistant authentication, a synthetic model and simulated entities. Expect `atlas_import=1 anonymous=401 guest=403 scene=match calls=0` and `OK`. The physical check requires a LiDAR device and a person on site. Check door positions and dimensions against the real rooms before activating rules. Compare the photographic view with the floor plan. Identify only one selected, off, dimmable light while awake, and check that it returns to off. Disable spatial rules and stop using identification if a position, contact or response is wrong. Do not place private scan files in the public dashboard resource directory.

## Air quality zones

Give two rooms the same air quality zone name. Map a PM2.5 monitor in the first and a three-speed purifier and door contact in the second. With the door open and the first room reading 25 µg/m³, look for a full-speed proposal in the second room. No command should run until Purifier control is on. Closing the door ends the confirmed automatic run in the room without a monitor. A new spike outside that room must not restart it.

Run `python -m unittest discover -s tests -p 'test_air_path.py' -v`. Expect `air_observe=0 shared=100 closed=off isolated_starts=0` and `OK`. Run `python -m unittest discover -s tests -p 'test_filtration.py' -v` for quiet hours, manual changes and schedules. These checks use synthetic equipment. On physical devices, verify that open doors read on, check the monitor's report interval, and check each purifier's speed and manual hold before enabling another room. Leave competing writers off. To stop automatic writes, turn Purifier control off and check the unit's power directly.

## HVAC zones and room routines

Add rooms with temperature sensors. In Home Aware, add an HVAC zone, select one thermostat and its rooms, and pick the room that should take priority. Set a daily window crossing midnight and check the decision before enabling anything. Verify that a room at the safety limit can stop a forced cycle even when it is vacant. A manual change must cancel pending commands. Switching a zone off must not leave a forced setpoint running.

For a shared room, select an activity source, a bedtime with a stay condition, a bed sensor and wake schedules. Check the next wake time against the earliest applicable appointment minus preparation and travel. Compare an absent day with an occupied night. Check that an unavailable calendar is reported separately from a free day and that no fallback fires unless configured. Test only the outputs you intend to use. Repeated corrections should produce advice without changing any target.

Run `python -m unittest discover -s tests -v` in the same environment. The tests use synthetic events, calendars and devices. For a hardware check, keep independent safety controls in place and remove competing automatic writers before enabling one function at a time. Verify heating and cooling on the physical thermostat, the actual wake time on the alarm device, and the response of a single light before widening control. If any action is unexpected, disable its control and check the device directly. Do not rely on an untested alarm.
