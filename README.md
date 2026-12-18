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
2. Door: lights turn on only when the room goes from vacant to occupied. A restart never counts as an entry.
3. Wall button: stays bound to its lights in their own system. Its event pauses automatic lighting, and Home Aware never forwards the press.
4. Ceiling lights: lights and light groups resolve to individual dimmable bulbs, which get one combined command.
5. Reading lamp: another dimmable target in the same room.
6. Smart plug: a protected relay. Home Aware never switches it and sends no lighting command while it is off.
7. Illuminance sensor: daylight at or above 50 lx, the default, stops the entry turn-on. Without one, every entry counts as dark.
8. Thermostat: one heat or cool setpoint, shared with other rooms, kept within 3 °F of your own setting.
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

On entry, brightness and color temperature come from the sun's elevation: 25% at 2200 K with the sun 6° or more below the horizon, 100% at 4500 K from 15° up, and a straight line in between. All four values are settings. While the room stays occupied, Home Aware nudges lights that are on every 5 minutes. Entry is the only time it turns a light on.

<p align="center"><img src="docs/assets/diagrams/curve.svg" alt="Chart of brightness and color temperature against sun elevation with the default settings." width="860"></p>

## Manual control wins

A wall button event, a scene, a light changed by anything else, or a light call from an automation, script or dashboard holds lighting for that room. Scenes stored on a lighting bridge can be listed under Scenes that pause lighting. The hold lasts until the room is confirmed empty or the hold timer runs out, 60 minutes by default. A light you turned off stays off while you are in the room, with or without a hold, because only an entry turns lights on. The Resume automation button clears every hold in the room without turning anything on.

<p align="center"><img src="docs/assets/diagrams/hold.svg" alt="State chart showing what starts a manual hold and what ends it." width="860"></p>

## Comfort inside fixed limits

| Equipment | Home Aware may | Never |
| --- | --- | --- |
| Thermostat | Set one heat or cool setpoint within 3 °F (1.67 °C) of your own setting | Change the HVAC or fan mode, write two setpoints, or write more than once in 15 minutes or 24 times a day |
| Circulation fan | Run from the upper comfort limit at three speeds, slowest during sleep, off when the room empties | Use a special preset or start in an empty room |
| Purifier | Run at the PM2.5 target, faster at 1.5 and 2 times the target, stop at 80% of it | Respond to carbon dioxide or VOC readings |
| Humidity equipment | Move the target of a running humidifier or dehumidifier into your range | Switch it on or off or change its mode |
| Blind | In daytime, go to the hot-room position when too warm and open fully when too cool | Move while anyone sleeps or the sleep state is unknown |
| Supply vent | Open a damper for matching heating or cooling | Close a damper |
| Carbon dioxide and VOC | Show a ventilation advisory | Control any equipment |

<p align="center"><img src="docs/assets/diagrams/zone.svg" alt="Worked example: three rooms share one thermostat while heating and Home Aware proposes 69 °F." width="860"></p>

## Install

Home Aware 0.1.0 needs Home Assistant 2026.12.0 or newer. It installs from this repository's URL and is not in the default Marketplace catalog.

1. Under **Settings > Marketplace**, install `https://github.com/jwaldrip/home-aware` as an integration, or use the [Add to Home Assistant link](https://my.home-assistant.io/redirect/marketplace_repository/?owner=jwaldrip&repository=home-aware&category=integration). Restart Home Assistant when prompted.
2. Under **Settings > Devices & services**, add the [Home Aware integration](https://my.home-assistant.io/redirect/config_flow_start/?domain=home_aware) and pick the room's area.
3. Choose the room's motion or occupancy sensors, then only the lights and equipment you want managed.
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
- Thermostats: one setpoint in heat or cool mode, at most 3 °F from your setting, at most once every 15 minutes and 24 times a day.
- Humidity equipment is adjusted only while it is running. Carbon dioxide and VOC readings produce advisories, never commands.
- Vents open and never close automatically. Blinds never move while anyone sleeps.
- There is no custom panel. A room is a standard config entry with standard entities, edited with Configure.

The [questions and limits](https://jwaldrip.github.io/home-aware/faq.html) page lists every limit and edge case.

## Documentation

- [How it works](https://jwaldrip.github.io/home-aware/how-it-works.html): occupancy, entry, the sun curve, holds, vacancy, sleep and edge cases
- [Decisions](https://jwaldrip.github.io/home-aware/decisions.html): every state, attribute and reason
- [Comfort](https://jwaldrip.github.io/home-aware/comfort.html): thermostats, fans, purifiers, humidity, blinds and vents
- [Recipes](https://jwaldrip.github.io/home-aware/recipes.html): wall buttons, sleep switches, daylight, seasonal limits, alerts and cards
- [Reference](https://jwaldrip.github.io/home-aware/reference.html): every option, entity, timing and service call

The site's source is in [`docs/`](docs/).

## License

[MIT](LICENSE)
