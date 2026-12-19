<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img alt="Home Aware" src="docs/assets/logo.svg" width="460">
  </picture>
</p>

<p align="center"><b>Room control for Home Assistant.</b><br>
Lights come on when you walk into a dark room, at a level set by the sun. Take over at the switch and Home Aware backs off. Every function starts in observation.</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=jwaldrip&repository=home-aware&category=integration">Add to Home Assistant</a>
  &nbsp;·&nbsp;
  <a href="https://jwaldrip.github.io/home-aware/">Documentation</a>
  &nbsp;·&nbsp;
  <a href="https://jwaldrip.github.io/home-aware/setup.html">Setup guide</a>
</p>

---

Home Aware is a custom integration with one entry per Home Assistant area. Each room watches its own presence sensors and controls only the devices you pick for it: dimmable lights, and optionally a shared thermostat, a circulation fan, a particle purifier, humidity equipment, a blind and a supply vent. Each function has a control switch that starts off and a decision sensor that shows the exact call Home Aware would make, so you can read its proposals before it sends anything.

<p align="center"><img src="docs/assets/diagrams/room-plan.svg" alt="Plan of a study with eleven numbered items: motion sensor, door, wall button, ceiling lights, reading lamp, smart plug, illuminance sensor, thermostat, ceiling fan, blind and supply vent." width="800"></p>

1. Motion sensor: any presence sensor on means occupied. Vacancy waits 300 seconds after the last one turns off.
2. Door: a contact opening can start occupancy. A running appliance can extend recent activity without switching on an empty room.
3. Wall button: stays bound to its lights in their own system. Its event pauses automatic lighting, and Home Aware never forwards the press.
4. Ceiling lights: lights and light groups resolve to individual dimmable bulbs, which get one combined command.
5. Reading lamp: another dimmable target in the same room.
6. Smart plug: a protected relay. Home Aware never switches it and sends no lighting command while it is off.
7. Illuminance sensor: daylight at or above 50 lx, the default, stops the entry turn-on. Without one, every entry counts as dark.
8. Thermostat: choose gentle adjustments or give a named zone permission to run heat and cool cycles.
9. Ceiling fan: starts at the upper comfort limit, steps up with heat, runs slowest during sleep and turns off when the room empties.
10. Blind: in daytime, shades a hot room and opens for a cold one. It never moves while anyone sleeps.
11. Supply vent: a damper that opens for matching heating or cooling demand and never closes on its own.

## It shows you first

With Lighting control off, walking into the study at night produced this, and no service call. Captured from Home Assistant Core 2026.12.2 with synthetic entities and reformatted for reading:

```text
binary_sensor.study_home_aware_study_occupancy: on
switch.study_home_aware_study_lighting_control: off
sensor.study_home_aware_study_lighting_decision: would_turn_on
  control_enabled: false
  reason: enter
  service: light.turn_on
  targets: [light.reading_lamp]
  parameters: {brightness_pct: 25, color_temp_kelvin: 2200}
service calls: 0
```

Turn the control on and the same decision becomes that one call. Change the room's mapping later and every control in the room goes back off.

<p align="center"><img src="docs/assets/diagrams/timing.svg" alt="Timing diagram of one evening: a proposal while control is off, one command on entry, a hold after the wall button, the hold cleared at vacancy and the lights back on at the next entry." width="860"></p>

## Light that follows the sun

On entry, brightness and color temperature follow the sun's elevation: 25% at 2200 K with the sun 6° or more below the horizon, 100% at 4500 K from 15° up, and a straight line in between. You can change all four values. Every 5 minutes, the room checks only lights already on. Scheduled wake lighting has its own switch.

<p align="center"><img src="docs/assets/diagrams/curve.svg" alt="Chart of brightness and color temperature against sun elevation with the default settings." width="860"></p>

## Manual control wins

A wall button, scene, manual change or outside light command pauses automatic lighting until vacancy or the end of a configurable hold (60 minutes by default). List bridge scenes under **Scenes that pause lighting**. Press **Resume automation** to clear the room's holds. Periodic adjustments never turn an off bulb back on.

If you consistently correct the brightness or color temperature on at least three separate days in two weeks, **Lighting suggestions** can show a better target. You decide whether to change it.

<p align="center"><img src="docs/assets/diagrams/hold.svg" alt="State chart showing what starts a manual hold and what ends it." width="860"></p>

## Comfort inside fixed limits

| Equipment | Home Aware may | Never |
| --- | --- | --- |
| Gentle thermostat | Adjust one setpoint within 3 °F (1.67 °C) of your setting | Switch HVAC mode, fan mode or presets |
| Forced zone | Select heat, cool or off and set one target after confirming the mode | Set a dual range, change fan mode or select a preset |
| Circulation fan | Run from the upper comfort limit at three speeds, slowest during sleep, off when the room empties | Use a special preset or start in an empty room |
| Purifier | Filter by local or shared PM2.5, boost while cooking, pre-clean before bed and limit noise during sleep | Use CO₂, VOC or outdoor PM2.5 to set speed |
| Humidity equipment | Move the target of a running humidifier or dehumidifier into your range | Switch it on or off or change its mode |
| Blind | In daytime, go to the hot-room position when too warm and open fully when too cool | Move while anyone sleeps or the sleep state is unknown |
| Supply vent | Open a damper for matching heating or cooling | Close a damper |
| Carbon dioxide and VOC | Show a ventilation advisory | Control any equipment |

<p align="center"><img src="docs/assets/diagrams/zone.svg" alt="Worked example: three rooms share one thermostat while heating and Home Aware proposes 69 °F." width="860"></p>

## Nights and mornings

Give each room its own bedtime. Use bed sensors or a sound machine's current favorite to suppress brightening. A stay signal lets a guest bedroom follow the ordinary daytime curve when it doubles as an office.

For each plan, subtract preparation and travel from the event start. The earliest eligible wake wins. Set a fallback only if you want one. **Wake control** fades the lights up. **Alarm control** calls a Home Assistant script you select. Both start off. Configure a stay or presence requirement to skip an absent sleeper. [Try the wake calculator](https://jwaldrip.github.io/home-aware/nights.html).

## HVAC zones

Choose **Add an HVAC zone**, name it, select a thermostat and check the rooms it serves. Give one room priority all day or during a daily window. Every member's temperature constrains the decision, even when the room is empty. [Try the zone simulator](https://jwaldrip.github.io/home-aware/zones.html) before enabling control.

## Air quality zones

Give the kitchen and dining room the same air quality zone name. Map the monitor in the kitchen only. Both rooms can now use its PM2.5 reading, even if the dining room has just a purifier. Each room keeps its own **Purifier control** switch, target and sleep settings. A room with door contacts shares only while at least one door reports open.

Set an optional cooking signal to boost filtration when particles reach the kitchen target. Bedrooms can pre-clean before their own bedtime, even without a monitor. Pick a sleep speed limit and, separately, the particle level that may override it. Repeated manual changes can produce **Air suggestions**. Only you can apply them.

An outdoor PM2.5 reading can change **Ventilation advisory** to `keep_closed` without hiding an indoor CO₂ or VOC warning. [Try the air quality simulator](https://jwaldrip.github.io/home-aware/air.html).

## Put your rooms on a map

[Home Aware Atlas](https://jwaldrip.github.io/home-aware-atlas/) is a separate, optional dashboard card. It shows live lights, climate, air, occupancy, openings and automation decisions on the same floor plan, 3D cutaway or photographic scene. A closed door can separate the bedroom from the kitchen while the kitchen and living room continue to share a monitor.

1. Build [Home Aware Scan](atlas/ios/) in Xcode. Scan connected rooms on a LiDAR-equipped iPhone or iPad and review the proposed geometry. Keep the `.hascan` capture private.
2. On a local computer, [convert the capture](atlas/spec/README.md) to `.haatlas`. The converter fuses registered color and depth into surface-aligned Gaussians. Use `--metadata-only` for a smaller file without a photographic scene.
3. Add [the Atlas repository](https://github.com/jwaldrip/home-aware-atlas) as a dashboard resource in Marketplace. Add `custom:home-aware-atlas` to a dashboard and import the file as a Home Assistant administrator.
4. Review matched areas, links, contacts and device positions. Use the map in observation first. Activate spatial rules separately, after checking the doors and room dimensions. [Setup and privacy](https://jwaldrip.github.io/home-aware/setup.html#atlas)

A scan never grants control of a light, thermostat or other device. Only the room or HVAC zone controls you enable can automate them. Camera-assisted identification is a separate manual request for one light.

## Install

Home Aware 0.4.0 needs Home Assistant 2026.12.0 or newer. It installs from this repository's URL and is not in the default Marketplace catalog.

1. Under **Settings > Marketplace**, install `https://github.com/jwaldrip/home-aware` as an integration, or use the [Add to Home Assistant link](https://my.home-assistant.io/redirect/marketplace_repository/?owner=jwaldrip&repository=home-aware&category=integration). Restart Home Assistant when prompted.
2. Under **Settings > Devices & services**, add the [Home Aware integration](https://my.home-assistant.io/redirect/config_flow_start/?domain=home_aware) and pick the room's area.
3. Choose motion, occupancy or activity pulses. Select only the lights and equipment you want managed.
4. Leave every control off and read the decision sensors until the proposals look right.
5. Take those lights out of other automatic controllers, then switch **Lighting control** on.

The [setup guide](https://jwaldrip.github.io/home-aware/setup.html) covers each field, and [migration](https://jwaldrip.github.io/home-aware/migration.html) covers moving a room off existing automations.

### Acceptance test

From a clone, with Python 3.14 and Home Assistant Core 2026.12.2 installed, the acceptance test loads the integration in Core with synthetic entities:

```console
$ python -m unittest discover -s tests -p 'test_entry.py' -v 2>&1 | grep -xE 'observe=.*|OK'
observe=0 entry=1 after_off=0
OK
```

`observe=0` is no call while observing, `entry=1` is one call on entry and `after_off=0` is no call after the wall button while the room stays occupied. The full output also includes Home Assistant's warning about untested custom integrations.

## Limits

- Tested in Home Assistant Core with synthetic entities. Nothing has been measured on physical devices, so check switch latency and appliance response on your own hardware.
- Home Aware writes only to entities you map. It never edits, disables or detects your automations.
- Forced control requires heat, cool and off, a supported setpoint step and a remote room temperature. Keep independent equipment safeguards. An outage can prevent a stop.
- Humidity equipment is adjusted only while it is running. Carbon dioxide and VOC readings produce advisories, never commands.
- Vents open and never close automatically. Blinds never move while anyone sleeps.
- Room settings remain under Configure. The optional Atlas map requires an administrator. The captured scene is a snapshot, not a live camera or a simulation of how each fixture lights the photographs.

The [questions and limits](https://jwaldrip.github.io/home-aware/faq.html) page lists every limit and edge case.

## Documentation

- [How it works](https://jwaldrip.github.io/home-aware/how-it-works.html): occupancy, entry, the sun curve, holds, vacancy, sleep and edge cases
- [Decisions](https://jwaldrip.github.io/home-aware/decisions.html): every state, attribute and reason
- [Nights and mornings](https://jwaldrip.github.io/home-aware/nights.html): bedtime, sleep, wake plans, the light fade-in and the alarm script
- [Comfort](https://jwaldrip.github.io/home-aware/comfort.html): thermostats, fans, purifiers, humidity, blinds and vents
- [HVAC zones](https://jwaldrip.github.io/home-aware/zones.html): one thermostat, its rooms, the priority window, gentle and forced control
- [Air quality zones](https://jwaldrip.github.io/home-aware/air.html): monitor sharing, doors, cooking, sleep, suggestions and outdoor air
- [Spatial setup](https://jwaldrip.github.io/home-aware/setup.html#atlas): private capture, device placement and room connections
- [Upgrade and rollback](https://jwaldrip.github.io/home-aware/upgrade.html): moving to 0.4.0 and back
- [Recipes](https://jwaldrip.github.io/home-aware/recipes.html): wall buttons, sleep switches, daylight, seasonal limits, alerts and cards
- [Reference](https://jwaldrip.github.io/home-aware/reference.html): every option, entity, timing and service call

The site's source is in [`docs/`](docs/).

## License

[MIT](LICENSE)
