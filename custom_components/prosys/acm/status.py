"""Decoding of ProSYS status replies received through the ACM (SOAP).

  * system block: reply data of command 18 without the leading result byte;
  * zone block:   reply data of command 19 without the leading result byte;
  * troubles:     reply data of command 3 (including the leading result byte 0x01).

Bit meanings verified on ProSYS 16 [fact] unless marked [hypothesis]. System block length = 19 + 2 x partition slots (fact: 27 on
ProSYS 16, 35 on ProSYS 128). Zone bits above zone 16 verified on ProSYS 128
(open, armed, tamper, bypass; alarm bit by analogy). Bits of partitions 5-8
are assumed to be the same as for partitions 1-4 [HYPOTHESIS].
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

# --- system block (command 18) -------------------------------------------------
# S = 2 x partition slots (8 on ProSYS 16, 16 on ProSYS 128)        [fact]
# offset 2*(p-1): partition p arm byte
PART_ALARM = 0x01      # bit 0: alarm, held until disarm          [fact]
PART_ARMED = 0x40      # bit 6: armed away                         [fact]
PART_STAY = 0x80       # bit 7: armed stay (interior zones off)    [fact]
# offset 2*(p-1)+1: partition p status byte
PART_READY = 0x01      # bit 0: ready to arm                       [fact]
PART_HAS_ZONES = 0x04  # bit 2: partition has zones                [fact]
# offset S: system byte
BELL_ACTIVE = 0x80        # bit 7: siren active                    [fact]
ACCESSORY_TROUBLE = 0x10  # bit 4: accessory trouble summary       [hypothesis]
# offset S+6 seconds, S+8 minute, S+10 hour, S+11 day, S+12 day of week (Sun = 1),
# S+13 month, S+14..S+15 year (big endian)                  [fact]
# offset S+18: tampers (live state)
BOX_TAMPER = 0x01      # bit 0: panel box                          [fact]
BELL_TAMPER = 0x02     # bit 1: siren                              [fact]

# --- zone block (command 19): zone n -> byte 2*(n-1) ---------------------------
ZONE_OPEN = 0x01       # bit 0                                     [fact]
ZONE_ARMED = 0x02      # bit 1                                     [fact]
ZONE_ALARM = 0x04      # bit 2: alarm (memory until disarm)        [fact]
ZONE_TAMPER = 0x08     # bit 3: tamper, live (DEOL)                [fact]
ZONE_BYPASSED = 0x10   # bit 4                                     [fact]

# --- troubles (command 3), byte data[3] ------------------------------------------
TROUBLE_LOW_BATTERY = 0x01    # panel battery low / missing        [fact]
TROUBLE_AC_LOSS = 0x02        # mains lost (after AC off delay)    [fact]
TROUBLE_BELL = 0x04           # siren trouble                      [fact]
TROUBLE_CLOCK_NOT_SET = 0x10  #                                    [fact]
TROUBLE_BUS_ACCESSORY = 0x80  # bus accessory (keypad comm)        [fact]


@dataclass(frozen=True)
class PartitionState:
    number: int
    armed: bool          # away
    stay: bool           # stay / home
    alarm: bool
    ready: bool
    has_zones: bool


@dataclass(frozen=True)
class SystemState:
    partitions: tuple[PartitionState, ...]
    bell_active: bool
    clock: datetime | None
    box_tamper: bool = False
    bell_tamper: bool = False
    accessory_trouble: bool = False


@dataclass(frozen=True)
class ZoneState:
    number: int
    open: bool
    armed: bool
    alarm: bool
    bypassed: bool
    tamper: bool = False


@dataclass(frozen=True)
class Troubles:
    low_battery: bool
    ac_loss: bool
    clock_not_set: bool
    bus_accessory: bool
    bell: bool
    raw: bytes


SYSTEM_BLOCK_TAIL = 19       # bytes after the partition pairs           [fact]
DEFAULT_PARTITION_SLOTS = 4  # ProSYS 16 (and short blocks in unit tests)


def partition_slots(block: bytes) -> int:
    """Number of partition byte pairs in a system block: 4 on ProSYS 16, 8 on ProSYS 128."""
    n = len(block) - SYSTEM_BLOCK_TAIL
    return n // 2 if n >= 2 * DEFAULT_PARTITION_SLOTS else DEFAULT_PARTITION_SLOTS


def decode_system_block(block: bytes, partitions: int) -> SystemState:
    b = bytes(block)
    s = 2 * partition_slots(b)
    partitions = min(partitions, s // 2)
    parts = []
    for p in range(1, partitions + 1):
        arm, st = b[2 * (p - 1)], b[2 * (p - 1) + 1]
        parts.append(PartitionState(
            number=p,
            armed=bool(arm & PART_ARMED),
            stay=bool(arm & PART_STAY),
            alarm=bool(arm & PART_ALARM),
            ready=bool(st & PART_READY),
            has_zones=bool(st & PART_HAS_ZONES),
        ))
    clock = None
    if len(b) >= s + 16:
        try:
            clock = datetime(year=(b[s + 14] << 8) | b[s + 15], month=b[s + 13], day=b[s + 11],
                             hour=b[s + 10], minute=b[s + 8])
        except ValueError:
            clock = None
    tamper = b[s + 18] if len(b) > s + 18 else 0
    return SystemState(partitions=tuple(parts), bell_active=bool(b[s] & BELL_ACTIVE), clock=clock,
                       box_tamper=bool(tamper & BOX_TAMPER), bell_tamper=bool(tamper & BELL_TAMPER),
                       accessory_trouble=bool(b[s] & ACCESSORY_TROUBLE))


def zone_slots(block: bytes) -> int:
    """Zones covered by a zone block (2 bytes each): 16 on ProSYS 16, 120 on ProSYS 128
    with params 00 08 [fact]."""
    return len(block) // 2


def decode_zone_block(block: bytes, zones: int) -> tuple[ZoneState, ...]:
    b = bytes(block)
    out = []
    for n in range(1, min(zones, zone_slots(b)) + 1):
        v = b[2 * (n - 1)]
        out.append(ZoneState(number=n, open=bool(v & ZONE_OPEN), armed=bool(v & ZONE_ARMED),
                             alarm=bool(v & ZONE_ALARM), bypassed=bool(v & ZONE_BYPASSED),
                             tamper=bool(v & ZONE_TAMPER)))
    return tuple(out)


def decode_troubles(data: bytes) -> Troubles:
    t = data[3]
    return Troubles(low_battery=bool(t & TROUBLE_LOW_BATTERY), ac_loss=bool(t & TROUBLE_AC_LOSS),
                    clock_not_set=bool(t & TROUBLE_CLOCK_NOT_SET),
                    bus_accessory=bool(t & TROUBLE_BUS_ACCESSORY), bell=bool(t & TROUBLE_BELL),
                    raw=bytes(data))


DEVICE_KEYPAD = 0x01           # trouble entry type: keypad             [fact]
DEVICE_ZONE_EXPANDER = 0x11    # [fact, ProSYS 128 printout]; number = expander ID - 1
DEVICE_POWER_SUPPLY = 0x21     # [fact]; number = power supply ID - 1
DEVICE_TAMPER = 0x01           # bit 0 of a device trouble byte: tamper   [fact]
DEVICE_COMM = 0x80             # bit 7: communication trouble             [fact]
SYSTEM_BIT5 = 0x20  # system block byte S bit 5: set by keypad tamper, not by PSU tamper [hypothesis]


def trouble_entries(data: bytes) -> list[tuple[int, int, int]]:
    """Command 3 data after the result byte = 3-byte entries (device type, number from 0,
    trouble byte); the first one (type 00) is the panel [fact]."""
    body = bytes(data[1:])
    return [tuple(body[i:i + 3]) for i in range(0, len(body) - 2, 3)]


def keypad_comm_troubles(data: bytes) -> list[int]:
    """Keypad numbers (from 1) with "Comm. trouble" (RiscoUD: "LCD Keypad 01 Comm. trouble")."""
    return [n + 1 for t, n, b in trouble_entries(data) if t == DEVICE_KEYPAD and b & DEVICE_COMM]


DEVICE_KINDS = {DEVICE_KEYPAD: "keypad", DEVICE_ZONE_EXPANDER: "zone_expander",
                DEVICE_POWER_SUPPLY: "power_supply"}


@dataclass(frozen=True)
class DeviceTrouble:
    kind: str      # keypad / zone_expander / power_supply / device_0xNN (type not identified)
    number: int    # device ID as in RiscoUD / configuration printout (entry number + 1)
    tamper: bool
    comm: bool
    other: int     # remaining (unidentified) bits of the trouble byte


def device_troubles(data: bytes) -> list[DeviceTrouble]:
    """Bus devices with any trouble bit set (command 3 entries except the panel)."""
    out = []
    for t, n, b in trouble_entries(data):
        if t == 0 or not b:
            continue
        out.append(DeviceTrouble(kind=DEVICE_KINDS.get(t, f"device_0x{t:02x}"), number=n + 1,
                                 tamper=bool(b & DEVICE_TAMPER), comm=bool(b & DEVICE_COMM),
                                 other=b & ~(DEVICE_TAMPER | DEVICE_COMM)))
    return out


def keypad_tampers(data: bytes) -> list[int]:
    """Keypad numbers (from 1) with an open tamper."""
    return [n + 1 for t, n, b in trouble_entries(data) if t == DEVICE_KEYPAD and b & DEVICE_TAMPER]
