"""High-level ProSYS panel over the ACM SOAP channel (no Home Assistant dependency).

Discovery (read only, once): model and firmware (113), partition labels (114), zone types
(121), zone partitions (25), zone presence flags (105), zone labels (115), partitions with
zones (18). Status (read only, every cycle): system block (18) and zone block (19);
troubles (3) on request, at a slower rate.

Commands (guarded by the client's allow_write): arm away (32), arm stay (33), disarm (34),
zone bypass (136, a TOGGLE: the bypass map is read first and the toggle is sent only when
the state differs), set clock (9).

Verified on ProSYS 16 and ProSYS 128: the layout of blocks 18/19 is
taken from the reply lengths. HYPOTHESIS: status bits of partitions 5-8 (reported in
PanelInfo.limitations) and everything on ProSYS 40 (not tested on hardware; timers read at
the RP116/RP128 address only after check_system_params()).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .soap import (
    CMD_BYPASS,
    CMD_PANEL_VERSION,
    CMD_PARTITION_LABELS,
    CMD_SYSTEM_STATUS,
    CMD_TROUBLES,
    CMD_ZONE_LABELS,
    CMD_ZONE_PARTITION,
    CMD_ZONE_STATUS,
    AcmSoapClient,
    ClockRejected,
    SoapProtocolError,
    clock_set_accepted,
)
from .status import (
    SystemState,
    Troubles,
    ZoneState,
    decode_system_block,
    decode_troubles,
    decode_zone_block,
    partition_slots,
    zone_slots,
)

CMD_ZONE_FLAGS = 105   # 0x80 = zone not present (no expander)   [hypothesis]
CMD_ZONE_TYPES = 121   # zone type per zone                      [fact]

ZONE_NOT_PRESENT = 0x80
PARTITION_LABEL_SIZE = 13   # bytes per partition label
ZONE_LABEL_SIZE = 16        # bytes per zone label
BYPASS_MAP_SIZE = 16        # command 136: 128-zone bitmap (ProSYS 16 and 128)
# Partition status bits verified on hardware for partitions 1-4 (ProSYS 16) and 1-2 (ProSYS 128);
# partitions 5-8 are decoded by analogy. Zone bits verified on ProSYS 128 up to zone 56
# (open, armed, bypass, tamper).
VERIFIED_PARTITIONS = 4

# Zone type codes of command 121 = numbers 00-22 of the installer manual (ProSYS 7, menu [2][3]).
# FACT on hardware: 0, 1, 2, 4, 5 (ProSYS 128 configuration printout vs command 121) and 6.
# HYPOTHESIS for the others.
KNOWN_ZONE_TYPES = range(0, 23)
# Manual: Int+Exit/Entry 1, Int+Exit/Entry 2, Int+Exit(OP)/Entry, Int+Entry Follower,
# Int+Instant have arming level "Arm" = not armed in Stay (left out of the Stay ready check).
STAY_BYPASSED_TYPES = frozenset({6, 7, 8, 9, 10})
# Entry/exit zones (entry delay): Exit/Entry 1, 2, Exit(OP)/Entry and Int+ variants 6, 7, 8.
ENTRY_EXIT_TYPES = frozenset({1, 2, 3, 6, 7, 8})
# ... plus Entry Follower + Stay (20), which acts as an entry/exit zone in Stay. A partition
# with any of these behaves differently in Stay than in full arming.
STAY_RELEVANT_TYPES = STAY_BYPASSED_TYPES | {20}


def stay_relevant(zone_type: int) -> bool:
    """Zone type that makes Stay differ from full arming; unknown codes (> 22) count too."""
    return zone_type in STAY_RELEVANT_TYPES or zone_type not in KNOWN_ZONE_TYPES


ZONE_TYPE_NAMES = {0: "Unused", 1: "Exit/Entry 1", 2: "Exit/Entry 2", 3: "Exit(Open)/Entry",
                   4: "Entry follower", 5: "Instant", 6: "Interior + Exit/Entry 1",
                   7: "Interior + Exit/Entry 2"}

ZONE_TYPE_KEYS = {0: "unused", 1: "exit_entry_1", 2: "exit_entry_2", 3: "exit_open_entry",
                  4: "entry_follower", 5: "instant", 6: "interior_exit_entry_1",
                  7: "interior_exit_entry_2"}

# Configuration memory reads replayed from RiscoUD "Upload" (ProSYS 16 / 128, FW 7.31).
# Other models / firmware: addresses unknown (hypothesis: different base) -> not read.
MEMORY_READS = {
    "RP116": {
        "system_params": bytes.fromhex("02 11 00 18 00"),   # F160 offset 0, 24 bytes
        "system_params_85": bytes.fromhex("02 66 00 06 00"),  # F160 offset 85, 6 bytes
    },
    # same addresses as RP116: RiscoUD Upload recorded on ProSYS 128 FW 7.31
    "RP128": {
        "system_params": bytes.fromhex("02 11 00 18 00"),
        "system_params_85": bytes.fromhex("02 66 00 06 00"),
    },
    # HYPOTHESIS (no hardware): same as RP116/RP128 - the ProSYS 40 configuration has the same F160 field
    # offsets and the address was identical on 16 and 128. Guarded by check_system_params().
    "RP140": {
        "system_params": bytes.fromhex("02 11 00 18 00"),
        "system_params_85": bytes.fromhex("02 66 00 06 00"),
    },
}
MEMORY_READS_HYPOTHESIS = {"RP140"}

_MODELS = json.loads((Path(__file__).parent / "maps" / "models.json").read_text(encoding="utf-8"))


def bypass_bit(bypass_map: bytes, zone: int) -> bool:
    """Bypass map of command 136 is a bitmap: zone n -> byte (n-1)//8, bit (n-1)%8
    (HA test 2026-11-20: zone 3 -> 04, zones 2+3 -> 06; 16 bytes = 128 zones)."""
    i = zone - 1
    return bool(bypass_map[i // 8] >> (i % 8) & 1)


class UnknownModel(RuntimeError):
    """Panel version string does not match a known ProSYS model."""


@dataclass(frozen=True)
class Model:
    code: str
    name: str
    zones: int
    partitions: int
    status: str


def model_from_version(version: str) -> Model:
    """'RP116-7.31  POL' -> ProSYS 16. Prefixes RP116 / RP140 / RP128 (UP1xx variants)."""
    code = version[:5].upper()
    code = _MODELS["aliases"].get(code, code)
    m = _MODELS["models"].get(code)
    if m is None:
        raise UnknownModel(f"unsupported panel version {version!r}")
    return Model(code=code, name=m["name"], zones=m["zones"], partitions=m["partitions"],
                 status=m["status"])


@dataclass(frozen=True)
class PartitionInfo:
    number: int
    label: str


@dataclass(frozen=True)
class ZoneInfo:
    number: int
    label: str
    zone_type: int
    partition: int

    @property
    def type_name(self) -> str:
        return ZONE_TYPE_NAMES.get(self.zone_type, f"type {self.zone_type}")

    @property
    def type_key(self) -> str:
        """Stable key for translations (HA state attribute values)."""
        return ZONE_TYPE_KEYS.get(self.zone_type, f"type_{self.zone_type}")

    @property
    def entry_exit(self) -> bool:
        """Zone types with an entry delay: Exit/Entry 1/2, Exit(Open)/Entry and their interior
        variants Int+EE1/2, Int+Exit(OP)/Entry (manual; types 1 and 6 fact, others hypothesis)."""
        return self.zone_type in ENTRY_EXIT_TYPES

    @property
    def interior(self) -> bool:
        """Not armed in Stay (manual: arming level "Arm")."""
        return self.zone_type in STAY_BYPASSED_TYPES


@dataclass(frozen=True)
class Timers:
    """System timers from configuration memory (compared with the configuration printout)."""
    exit_delay_1: int     # s
    exit_delay_2: int     # s
    entry_delay_1: int    # s
    entry_delay_2: int    # s
    bell_timeout: int     # min
    bell_delay: int       # min
    ac_off_delay: int | None = None  # min


class ImplausibleTimers(ValueError):
    """The memory block does not look like F160 system parameters (wrong address for this
    model?). Not retried; the timers are not shown."""


def check_system_params(block: bytes) -> None:
    """Plausibility of F160+0 before it is shown: RiscoUD ranges for bell timeout (1-90 min),
    bell delay (0-90 min) and S. aux break (1-90 s), and a system label of 16 characters
    without control bytes. Real blocks of ProSYS 16 and 128 pass."""
    problems = []
    if not 1 <= block[4] <= 90:
        problems.append(f"bell timeout {block[4]}")
    if not 0 <= block[5] <= 90:
        problems.append(f"bell delay {block[5]}")
    if not 1 <= block[6] <= 90:
        problems.append(f"aux break {block[6]}")
    if any(b < 0x20 or b == 0x7F for b in block[7:23]):
        problems.append(f"label bytes {block[7:23].hex(' ')}")
    if problems:
        raise ImplausibleTimers("system timers look wrong (memory address not confirmed for "
                                "this model?): " + ", ".join(problems))


def decode_system_params(block: bytes, block_85: bytes | None = None) -> tuple[Timers, str]:
    """F160 offset 0..23: exit1, exit2, entry1, entry2, bell timeout, bell delay, S.aux break,
    system label (16 chars). F160 offset 85..90: control byte 6, AC off delay, line cut delay,
    guard period, ..."""
    timers = Timers(exit_delay_1=block[0], exit_delay_2=block[1], entry_delay_1=block[2],
                    entry_delay_2=block[3], bell_timeout=block[4], bell_delay=block[5],
                    ac_off_delay=block_85[1] if block_85 and len(block_85) > 1 else None)
    return timers, _label(block[7:23])


@dataclass(frozen=True)
class PanelInfo:
    model: Model
    version: str
    partitions: tuple[PartitionInfo, ...]
    zones: tuple[ZoneInfo, ...]
    limitations: tuple[str, ...] = ()
    timers: Timers | None = None
    system_label: str = ""


def configuration_key(info: PanelInfo) -> tuple:
    """What the entities are built from (model, partitions, zones with label, type and
    partition); a change found at re-discovery requires reloading the integration."""
    return info.model.code, info.partitions, info.zones


@dataclass(frozen=True)
class PanelState:
    system: SystemState
    zones: dict[int, ZoneState] = field(default_factory=dict)


def _label(raw: bytes) -> str:
    # [hypothesis] panel text is single-byte; Polish letters not yet verified
    return raw.split(b"\x00", 1)[0].decode("latin-1").strip()


def _chunks(data: bytes, size: int) -> list[bytes]:
    return [data[i:i + size] for i in range(0, len(data) - size + 1, size)]


VERSION_RE = re.compile(rb"^\x01[RU]P\d{3}-")
ZONE_BLOCK_PARAMS = bytes([0x00, 0x08])
# The ACM returns at most 120 zones for command 19 (ProSYS 128): a first parameter byte of
# exactly 120 (0x78) gives a 16 B block, any other value zones 1-120 [fact]; that the block
# holds zones 121-128 is a [hypothesis] (no zone above 120 tested).


class Panel:
    """Replies of user commands carry no command echo. With two clients on the ACM (RiscoUD,
    a second integration instance, test scripts) a reply can belong to another request
    (2026-11-21: an empty version string). Every read is therefore validated - version
    format, and the same reply length as the first read of that command - and a reply
    that does not fit is retried like a transient error."""

    READ_ATTEMPTS = 3

    def __init__(self, client: AcmSoapClient) -> None:
        self.client = client
        self.info: PanelInfo | None = None
        self._lengths: dict[int, int] = {}
        self._zone_page: tuple[bytes, int] | None = None   # (params, reply length) of zones > 120
        self.timers_implausible = False   # set once: timers are then never read again

    def _read(self, cmd: int, params: bytes = b"", *, strict: bool = True,
              valid=None) -> bytes:
        """User command reply data (incl. the leading result byte), validated."""
        for _ in range(self.READ_ATTEMPTS):
            data = self.client.user_command(cmd, params, strict=strict).data
            ok = valid(data) if valid else self._lengths.setdefault(cmd, len(data)) == len(data)
            if ok and data[:1] == b"\x01":
                return data
        raise SoapProtocolError(f"reply to command {cmd} does not match the request "
                                f"(another client on the ACM?): {data[:16].hex(' ')}")

    # --- discovery (read only) ------------------------------------------------------
    def discover(self, read_timers: bool = True) -> PanelInfo:
        c = self.client
        raw_version = self._read(CMD_PANEL_VERSION, valid=lambda d: bool(VERSION_RE.match(d)))
        version = raw_version[1:].split(b"\x00", 1)[0].decode("ascii", errors="replace")
        model = model_from_version(version)
        limitations = []

        types = self._read(CMD_ZONE_TYPES)[1:]
        n = len(types)  # zone-indexed replies must have the same length
        parts_of_zone = self._read(CMD_ZONE_PARTITION, valid=lambda d: len(d) == n + 1)[1:]
        flags = self._read(CMD_ZONE_FLAGS, valid=lambda d: len(d) == n + 1)[1:]
        zone_labels = _chunks(self._read(CMD_ZONE_LABELS, bytes([0, 0]), strict=False,
                                         valid=lambda d: len(d) > ZONE_LABEL_SIZE)[1:],
                              ZONE_LABEL_SIZE)
        part_labels = _chunks(self._read(CMD_PARTITION_LABELS,
                                         valid=lambda d: (len(d) - 1) % PARTITION_LABEL_SIZE == 0)[1:],
                              PARTITION_LABEL_SIZE)
        system_block = self._read(CMD_SYSTEM_STATUS)[1:]
        slots = partition_slots(system_block)
        if slots < model.partitions:
            limitations.append(f"system block has {slots} partition slots, model "
                               f"{model.partitions}: partitions above {slots} not supported")
        system = decode_system_block(system_block, model.partitions)
        # learn the reply lengths of the status reads used later (cross-talk check)
        zone_block = self._read(CMD_ZONE_STATUS, ZONE_BLOCK_PARAMS,
                                valid=lambda d: len(d) >= 2 * min(n, 16) + 1
                                and self._lengths.setdefault(CMD_ZONE_STATUS, len(d)) == len(d))[1:]
        zone_capacity = zone_slots(zone_block)
        self._read(CMD_TROUBLES)

        zone_count = min(model.zones, len(types), len(parts_of_zone), len(flags))
        present = [i for i in range(zone_count) if types[i] != 0 and not flags[i] & ZONE_NOT_PRESENT]
        self._zone_page = None
        if present and present[-1] >= zone_capacity and zone_capacity < 256:
            params = bytes([zone_capacity, 0x08])
            size = 1 + 2 * (zone_count - zone_capacity)
            try:
                self._read(CMD_ZONE_STATUS, params, valid=lambda d: len(d) == size)
            except SoapProtocolError as err:
                limitations.append(f"zones above {zone_capacity}: second zone block not read ({err})")
            else:
                self._zone_page = (params, size)
                limitations.append(f"zones above {zone_capacity}: second zone block, status bits "
                                   "by analogy (not verified)")
                zone_capacity = zone_count
        zones = []
        for i in range(zone_count):
            if types[i] == 0 or flags[i] & ZONE_NOT_PRESENT:
                continue
            if i >= zone_capacity:
                limitations.append(f"zone {i + 1}: not in the zone status block")
                continue
            label = _label(zone_labels[i]) if i < len(zone_labels) else ""
            zones.append(ZoneInfo(number=i + 1, label=label or f"Zone {i + 1}",
                                  zone_type=types[i], partition=parts_of_zone[i]))

        partitions = []
        for p in system.partitions:
            if p.has_zones or any(z.partition == p.number for z in zones):
                label = _label(part_labels[p.number - 1]) if p.number <= len(part_labels) else ""
                partitions.append(PartitionInfo(number=p.number, label=label or f"Partition {p.number}"))
        if any(p.number > VERIFIED_PARTITIONS for p in partitions):
            limitations.append(f"partitions above {VERIFIED_PARTITIONS}: status bits by analogy "
                               "(not verified)")

        timers, system_label = None, ""
        if read_timers and model.code in MEMORY_READS:
            try:
                timers, system_label = self._read_timers(model.code)
            except Exception as err:  # noqa: BLE001 - timers are optional
                limitations.append(f"system timers not read: {err}")
        elif read_timers:
            limitations.append("system timers: configuration memory layout not verified")

        self.info = PanelInfo(model=model, version=version, partitions=tuple(partitions),
                              zones=tuple(zones), limitations=tuple(limitations),
                              timers=timers, system_label=system_label)
        return self.info

    @property
    def supports_timers(self) -> bool:
        return (self.info is not None and self.info.model.code in MEMORY_READS
                and not self.timers_implausible)

    def refresh_timers(self) -> PanelInfo:
        """Read the system timers again (e.g. after a failed read at discovery)."""
        timers, label = self._read_timers(self._info().model.code)
        self.info = dataclasses.replace(self._info(), timers=timers,
                                        system_label=label or self._info().system_label)
        return self.info

    def _read_timers(self, model_code: str) -> tuple[Timers, str]:
        """Read both F160 blocks in a memory session. A memory reply has no header at all, so
        the only check against a reply of another client is its exact length."""
        reads = MEMORY_READS[model_code]
        last: Exception | None = None
        for _ in range(self.READ_ATTEMPTS):
            try:
                with self.client.memory_session():
                    block = self.client.memory_read_raw(reads["system_params"])
                    block_85 = self.client.memory_read_raw(reads["system_params_85"])
                for params, data in ((reads["system_params"], block), (reads["system_params_85"], block_85)):
                    if len(data) != params[3]:
                        raise SoapProtocolError(f"memory read {params.hex(' ')}: got {len(data)} bytes "
                                                f"({data[:8].hex(' ')})")
                try:
                    check_system_params(block)
                except ImplausibleTimers:
                    self.timers_implausible = True
                    raise
                return decode_system_params(block, block_85)
            except ImplausibleTimers:
                raise
            except Exception as err:  # noqa: BLE001 - retried, then re-raised
                last = err
        raise last if last else RuntimeError("timers not read")

    # --- status (read only) -----------------------------------------------------------
    def read_state(self) -> PanelState:
        info = self._info()
        system = decode_system_block(self._read(CMD_SYSTEM_STATUS)[1:], info.model.partitions)
        block = self._read(CMD_ZONE_STATUS, ZONE_BLOCK_PARAMS)[1:]
        if self._zone_page is not None:
            params, size = self._zone_page
            block += self._read(CMD_ZONE_STATUS, params, valid=lambda d: len(d) == size)[1:]
        decoded = decode_zone_block(block, info.model.zones)
        wanted = {z.number for z in info.zones}
        return PanelState(system=system, zones={z.number: z for z in decoded if z.number in wanted})

    def read_troubles(self) -> Troubles:
        return decode_troubles(self._read(CMD_TROUBLES))

    # --- commands (guarded by the client) ---------------------------------------------
    def arm_away(self, partition: int) -> None:
        self.client.arm_raw(self._partition_index(partition))

    def arm_home(self, partition: int) -> None:
        self.client.stay_raw(self._partition_index(partition))

    def disarm(self, partition: int) -> None:
        self.client.disarm_raw(self._partition_index(partition))

    def set_bypass(self, zone: int, bypassed: bool) -> bool:
        """Bring the zone to the wanted bypass state. Returns True if a toggle was sent.
        Reads the bypass map first; the toggle itself is never retried."""
        if zone not in {z.number for z in self._info().zones}:
            raise ValueError(f"unknown zone {zone}")
        current = self.read_bypass_map()
        if bypass_bit(current, zone) == bypassed:
            return False
        new_map = self.client.bypass_toggle_raw(zone - 1)
        if len(new_map) != BYPASS_MAP_SIZE:   # never re-sent: the toggle may have been executed
            raise RuntimeError(f"zone {zone}: reply to the bypass toggle is not a bypass map "
                               f"({new_map[:8].hex(' ')}; another client?) - check the zone state")
        if bypass_bit(new_map, zone) != bypassed:
            raise RuntimeError(f"zone {zone} bypass did not change (map {new_map.hex(' ')})")
        return True

    def read_bypass_map(self) -> bytes:
        """Command 136 without parameter (read), validated like the other reads: exactly
        BYPASS_MAP_SIZE bytes, otherwise treated as a reply to another client and re-read."""
        return self._read(CMD_BYPASS, valid=lambda d: len(d) == BYPASS_MAP_SIZE + 1)[1:]

    def has_stay_zones(self, partition: int) -> bool:
        """Stay changes something only if the partition has a used zone of a Stay-relevant
        type (STAY_RELEVANT_TYPES or an unknown code); from the current discovery result."""
        return any(z.partition == partition and stay_relevant(z.zone_type)
                   for z in self._info().zones)

    def set_clock(self, t: dt.datetime | None = None) -> None:
        """Set the panel clock (minute resolution). Raises ClockRejected when the panel's reply
        says the setting was not accepted (the caller may try again later)."""
        reply = self.client.set_clock(t or dt.datetime.now())
        if clock_set_accepted(reply) is False:
            d = reply.data[1:]
            raise ClockRejected(f"panel rejected the clock setting (panel clock "
                                f"{d[2]:02d}.{d[3]:02d}.{d[5] | d[6] << 8} {d[1]:02d}:{d[0]:02d})")

    # --- helpers --------------------------------------------------------------------------
    def _info(self) -> PanelInfo:
        if self.info is None:
            raise RuntimeError("call discover() first")
        return self.info

    def _partition_index(self, partition: int) -> int:
        if partition not in {p.number for p in self._info().partitions}:
            raise ValueError(f"unknown partition {partition}")
        return partition - 1
