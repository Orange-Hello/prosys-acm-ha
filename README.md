# Risco ProSYS (ACM) for Home Assistant

> **Not affiliated with RISCO Group.** This is an independent, unofficial project. Risco, ProSYS and RiscoUD are names of their respective owners and are used only to identify compatible products. Provided "AS IS", without warranty of any kind (MIT License).

Local integration for Risco **ProSYS 16 / 40 / 128** panels through the **ACM** IP module (the same web-services channel RiscoUD uses, port 3000 by default). No cloud.

Verified on ProSYS 16 (firmware 7.31) and ProSYS 128 (firmware 7.31). ProSYS 40 is expected to work but has not been tested on hardware (see below).

> **Warning: remote arming is immediate and needs no user code.** The panel arms a partition as soon as the command arrives, without the exit delay, and does not ask for a user code (the optional code in Home Assistant is checked by Home Assistant only). Make sure nobody is inside an armed area. Control is disabled by default.

### Features
- Alarm panel per partition: arm away, arm home (stay), disarm, alarm, exit delay. "Arm home" is offered only for partitions with interior zones (types 06-10) or an Entry Follower + Stay zone (20); elsewhere Stay would arm exactly like away.
- Zone sensors with armed / alarm / bypassed attributes, zone bypass switches
- Trouble (one problem binary sensor, on while any trouble is active; the texts are listed in the `troubles` attribute): AC power, battery low, clock not set, siren trouble, communication and other troubles of bus accessories (keypads, zone expanders, power supplies), e.g. "Keypad 02: communication trouble"
- Tamper (one sensor): panel box, siren, any zone, any bus accessory (keypad, zone expander, power supply); active tampers listed in the `tampers` attribute (tampers are not reported by the Trouble sensor)
- Siren active (separate sensor)
- Alarm (one safety sensor: alarm in any partition, held until disarm)
- Panel clock: button and optional automatic sync with Home Assistant time
- Zones, partitions, names and zone types are read from the panel during setup
- **Read-only by default**: control (arming, clock) must be enabled explicitly; zone bypass needs a second, separate opt-in

### Installation
**Home Assistant 2026.11 or newer (Marketplace):** Settings → Marketplace → **Add from link** (upper-right corner) → GitHub link: `https://github.com/Orange-Hello/prosys-acm-ha` → Add (connect GitHub when asked) → install **Risco ProSYS (ACM)** → Settings → Devices & services → Add integration → **Risco ProSYS (ACM)**.

**Home Assistant 2026.10 or older (HACS):** HACS → ⋮ → Custom repositories → `https://github.com/Orange-Hello/prosys-acm-ha` (type: Integration) → install **Risco ProSYS (ACM)** → restart Home Assistant → Settings → Devices & services → Add integration.

The user interface of the integration is available in English and Polish (follows the Home Assistant language).

### Configuration
ACM IP address, web-services port (default 3000, as set in the ACM), **Remote ID** and **remote access code** (4 digits each, from the ACM configuration). Optionally a code that Home Assistant asks for before arming/disarming. If the access code is changed in the panel, Home Assistant asks for the new one (re-authentication).

### Entities
One device per panel. 

| Entity | State | Attributes |
|---|---|---|
| Alarm panel, one per partition (partition name from the panel) | disarmed, arming (exit delay), armed away, armed home, pending (entry delay: an armed entry/exit zone is open), triggered | `ready` (partition ready to arm), `partition` (number) |
| Zone, one per zone (zone name from the panel; binary sensor, device class motion: change it per zone in Home Assistant for doors and windows) | on = zone open | `zone`, `partition`, `zone_type` (`unused`, `exit_entry_1`, `exit_entry_2`, `exit_open_entry`, `entry_follower`, `instant`, `interior_exit_entry_1`, `interior_exit_entry_2`, other types as `type_N`), `armed`, `alarm` (alarm memory until disarm), `bypassed`, `tamper` |
| &lt;partition&gt; ready | Ready / Not ready | - |
| Trouble (device class problem) | on = any trouble is active (tampers excluded) | `troubles`, `codes`, `raw` (see below) |
| Tamper (device class tamper) | on = panel box, siren, zone or bus accessory tamper | `tampers`, `codes` (see below) |
| AC power (device class power) | on = mains power present | - |
| Battery (device class battery) | on = low battery | - |
| Alarm (device class safety) | on = alarm in any partition (held by the panel until disarm) | `partitions`, `zones` (names of the partitions and zones in alarm) |
| Siren active | on = siren output active (also when no siren is connected) | - |
| Exit delay 1/2, Entry delay 1/2, Siren timeout, Siren delay, AC loss report delay (diagnostic) | value from the panel configuration, read when the panel connects | - |
| Bypass &lt;zone&gt; (switch, configuration; only with control and the bypass opt-in) | on = zone bypassed | - |
| Sync time with HA (button, configuration; only with control and automatic clock sync off) | - | - |

#### Troubles and tampers
Trouble sensor:
- `troubles`: texts in the Home Assistant language, e.g. `["AC power loss", "Keypad 02: communication trouble"]`
- `codes`: the same as stable keys for automations (independent of the language), e.g. `ac_loss`, `low_battery`, `clock_not_set`, `bell` (siren trouble), `bus_accessory`, `keypad_comm:2`, `zone_expander_comm:1`, `power_supply_comm:1`
- `raw`: panel reply (diagnostics, useful in bug reports)

Tamper sensor:
- `tampers`: texts of the active tampers, e.g. `["Box tamper", "Tamper: Garage door"]`
- `codes`: stable keys, e.g. `box_tamper`, `bell_tamper`, `zone_tamper:5`, `keypad_tamper:1`, `zone_expander_tamper:1`, `power_supply_tamper:1`

Troubles and bus accessory tampers are read every ~30 s, everything else every status cycle (3 s).

Entity IDs depend on the device name: the examples below use `binary_sensor.prosys_trouble`; check yours under Settings → Entities.

Markdown card with the current list:
```yaml
type: markdown
content: >
  {% set p = state_attr('binary_sensor.prosys_trouble', 'troubles') or [] %}
  {{ p | join('<br>') if p else 'No trouble' }}
```

Notification with the details:
```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.prosys_trouble
    to: "on"
actions:
  - action: notify.notify
    data:
      message: "{{ state_attr(trigger.entity_id, 'troubles') | join(', ') }}"
```

Condition on one trouble: `{{ 'ac_loss' in (state_attr('binary_sensor.prosys_trouble', 'codes') or []) }}`

### ProSYS 40 (not tested on hardware)
The ProSYS 40 has not been tested. It uses the same ACM, protocol and firmware family (7.x) as the tested ProSYS 16 and 128, and the integration takes the number of partitions and zones from the panel replies, so status, zones, troubles, tampers, arming, bypass and clock are expected to work.
Not verified on a ProSYS 40:
- whether the zone status block covers all 40 zones (zones outside it are skipped and logged as a limitation);
- system timers (entry/exit delays, siren): read from the same configuration memory address as on ProSYS 16 and 128 (confirmed only there). The values are shown only if they pass a plausibility check (siren times and the system label within the ranges used by RiscoUD); otherwise the timer sensors stay unavailable and a warning is logged.

If you own a ProSYS 40, please report your results in an [issue](https://github.com/Orange-Hello/prosys-acm-ha/issues). Useful information:
- panel model and firmware as shown on the integration's device page (e.g. `RP140-7.xx`), Home Assistant version and integration version;
- number of zones and partitions in your panel versus the zone and partition entities created;
- which entities show correct values (zones open/closed, partitions armed/ready, troubles, tamper, system timers) and which do not;
- whether arming, disarming and zone bypass work (only if you enabled control);
- the Home Assistant log lines of the integration: enable **Settings → Devices & services → Risco ProSYS (ACM) → ⋮ → Enable debug logging**, reload the integration, wait a minute, then **Disable debug logging** to download the log. Lines starting with `custom_components.prosys` are the relevant ones, in particular warnings about limitations or system timers.

Before posting, replace IP addresses and anything else you consider private. The integration never writes the Remote ID or the access code to the log.

### Requirements and security notes
- The ACM only speaks **TLS 1.0 with AES256-SHA** and an expired self-signed certificate. The integration accepts this; anyone on your local network can intercept the traffic. Keep the ACM on a trusted network segment.
- **Only the 4-digit remote access code protects the connection.** The panel does not verify the Remote ID (any value works), and there is no lockout or trouble report after wrong access codes (10,000 combinations). Use a non-default access code and do not expose the web-services port outside a trusted network.
- The ACM also exposes Modbus TCP (port 502) without any authentication; consider disabling it in the ACM configuration if you do not use it.
- Home Assistant stores the Remote ID and access code of the config entry in its configuration storage (`.storage`); protect access to Home Assistant and to its backups.

Recommended network setup:
- Put the ACM in a separate network segment (VLAN) for alarm / IoT devices, not in the same network as computers, phones and guests.
- Firewall rules: allow TCP to the ACM web-services port (default 3000) **only from the Home Assistant host** (and, temporarily, from the PC running RiscoUD when you program the panel); block all other traffic to the ACM.
- Disable the ACM ports you do not use (Aux 1 / Modbus 502, Aux 2, Aux 3, software update) in the ACM configuration.
- Never forward the ACM ports to the internet. For remote access use a VPN to your network, or the Home Assistant remote access you already use.
- Do not give the ACM internet access unless it needs it (monitoring station, time server); allow only those destinations.
- Change the default remote access code (and the panel's installer codes).

### Communication with the panel
Each request is a separate HTTPS (TLS) connection to the ACM, about 1 s.

| Group | When | Requests | Purpose |
|---|---|---|---|
| Status cycle | every 3 s | system block, zone block | partitions (armed, stay, ready, alarm), siren, tampers, panel clock; zones (open, armed, alarm, tamper, bypass) |
| Troubles | every 10th cycle (~30 s) | troubles | AC, battery, clock not set, siren; troubles and tampers of keypads, zone expanders, power supplies |
| Connection | integration start and every time the panel becomes reachable again | version, zone types, zone partitions, zone presence, zone and partition labels, status, troubles | system discovery; after a reconnection a changed configuration reloads the integration |
| System timers | after every connection (retried every 10 min if it failed) | configuration memory session (open, 2 reads, close) | entry/exit delays, siren timeout and delay, AC loss report delay, system label |
| Commands | on demand | arm / arm home / disarm, then status cycles every ~0.5 s until confirmed (max 10 s) | confirmation that the panel executed the command |
| Bypass | on demand | read bypass map, toggle (never repeated), then status cycles until confirmed | |
| Clock | automatically (clock not set or off by more than 2 min, at most every 10 min, immediately after a reconnection) or button | set clock, then status cycles until confirmed | |

The panel clock is part of the system block, so checking it costs no extra request. Normal load: 2 requests every 3 s (~0.67/s) plus one every 30 s; RiscoUD's status view sends ~0.9 requests/s. Transient errors (dropped connection, timeout, reply of another client) are retried up to 2 times.

### RiscoUD while the integration is running
The integration and RiscoUD use the same ACM. Running both is not supported: with two clients the ACM answers more slowly and some replies fail or reach the wrong client, so **RiscoUD itself may report communication errors** while the integration polls the panel. **Disable the integration before programming the panel with RiscoUD** and enable it afterwards. If you leave it enabled: the state in Home Assistant can be delayed or stale for ~20 s, commands from Home Assistant may fail or be delayed, and changing the Remote ID, access code, ACM address or zones/partitions in RiscoUD requires reconfiguring the integration.

## How this was made

The code was written by Claude (Anthropic's AI) in Claude Code, directed, reviewed and tested on real ProSYS 16 and 128 panels by the maintainer.

## License

MIT, see [LICENSE](LICENSE). Provided "AS IS", without warranty. Not affiliated with, endorsed or supported by RISCO Group.
