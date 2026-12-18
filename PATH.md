# Home Aware acceptance

Add a room in Home Assistant, see what it would do without a device call, enable lighting, then turn a light off once and have it stay off while the room remains occupied.

In a Python 3.14 environment with Home Assistant Core 2026.12.2 installed, run `python -m unittest discover -s tests -p 'test_entry.py' -v` at the repository root. The test loads the custom integration through Core, submits the native flow, and records service calls against synthetic room entities. Expect `observe=0 entry=1 after_off=0` and `OK`. A missing room input, extra command or failed load must fail the run.

Install the public repository by URL under Settings > Marketplace, restart Home Assistant when prompted, and add Home Aware under Settings > Devices & services. Use one room with a motion or occupancy sensor, a dimmable light and a wall button that already controls it. Leave control off to inspect the proposed action. Remove that light from other automatic controllers before enabling lighting. Enter, press off once and remain present through the next adjustment. Check that the light stays off, then leave through the vacancy timeout and re-enter. Check the logbook for competing calls. Switch control off to stop automatic writes.

Physical switch latency and appliance response require a test on the installed hardware. Record the integration version, the observed response and any conflicting writer before enabling more rooms. No automated test uses a live home.

## HVAC zones and room routines

Add rooms with temperature sensors. In Home Aware, add an HVAC zone, select one thermostat and its rooms, and pick the room that should take priority. Set a daily window crossing midnight and check the decision before enabling anything. Verify that a room at the safety limit can stop a forced cycle even when it is vacant. A manual change must cancel pending commands. Switching a zone off must not leave a forced setpoint running.

For a shared room, select an activity source, a bedtime with a stay condition, a bed sensor and wake schedules. Check the next wake time against the earliest applicable appointment minus preparation and travel. Compare an absent day with an occupied night. Check that an unavailable calendar is reported separately from a free day and that no fallback fires unless configured. Test only the outputs you intend to use. Repeated corrections should produce advice without changing any target.

Run `python -m unittest discover -s tests -v` in the same environment. The tests use synthetic events, calendars and devices. For a hardware check, keep independent safety controls in place and remove competing automatic writers before enabling one function at a time. Verify heating and cooling on the physical thermostat, the actual wake time on the alarm device, and the response of a single light before widening control. If any action is unexpected, disable its control and check the device directly. Do not rely on an untested alarm.
