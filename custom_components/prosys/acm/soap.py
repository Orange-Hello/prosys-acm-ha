"""SOAP client for the Risco ACM web-services port (what RiscoUD uses), reverse engineered
from RiscoUD <-> ACM traffic.

Transport: HTTPS POST to https://<ACM>:3000/ over TLS 1.0, cipher AES256-SHA, ACM certificate
is self-signed (expired 2004) and the ACM does not support RFC 5746 secure renegotiation.
Envelope: gSOAP 2.6, namespace urn:engineapi, operations `serverusercommand` and `acmcommand`,
each with <commandtype> and <data> (base64 of a binary packet).

Request packet (data):
    [n] [remote_id: 2 B BCD] [class] [cmd] [params...] [sum] [access_code: 2 B BCD]
    n   = number of bytes from remote_id to the end of params
    sum = end-around-carry sum of those n bytes: (sum - 1) % 255 + 1, i.e. mod 255 with
          0 written as 0xFF (verified on recorded replies)
    class 0x21 = serverusercommand, 0x40 = acmcommand
Reply packet (result):
    [n] [0x03] [0x30 for user commands | cmd echo for acm commands] [data...] [sum]
    sum = same end-around-carry sum of the n bytes after [n]

Authentication is ONLY the Remote ID and the remote access code from the ACM configuration
(no user code). Keep them in secrets, never in code.

Writes (arm/disarm) are disabled unless allow_write=True AND the host is listed in
PROSYS_WRITE_ALLOWED_HOSTS or the explicit write_hosts (prosys.guard).
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import http.client
import re
import ssl
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass

from .guard import WriteNotAllowed, allowed_write_hosts

CLASS_USER = 0x21
CLASS_ACM = 0x40

# commandtype values seen in RiscoUD traffic
CMD_ACM_POLL = 8            # acmcommand, sent before user commands
CMD_SYSTEM_STATUS = 18      # system/partition block (prosys.status)  [fact]
CMD_ZONE_STATUS = 19        # zone block, params 00 08 (RiscoUD also 00 0f) [fact, 16 zones]
CMD_ZONE_PARTITION = 25     # data[n-1] = partition of zone n        [fact]
CMD_PANEL_VERSION = 113     # ASCII, e.g. "RP116-7.31  POL"          [fact]
CMD_PARTITION_LABELS = 114
CMD_ZONE_LABELS = 115
CMD_ARM = 32                # 0x20, param 1 B (0x00 for P1)           [fact]
CMD_STAY = 33               # 0x21, param partition-1 (arm stay)     [fact]
CMD_DISARM = 34             # 0x22, param 1 B (0x00 for P1)           [fact]
CMD_BYPASS = 136            # no param: bypass bitmap; param [zone-1]: TOGGLE bypass, reply = new bitmap [fact]
CMD_SET_CLOCK = 9           # params: see clock_params()              [fact]
CMD_TROUBLES = 3            # data[3]: trouble bits (TROUBLE_*)       [fact]

# Commands known to be READS. Every other command - arm,
# stay, disarm, clock, bypass toggle (136 WITH a parameter), 112, anything unknown - is treated
# as a write and needs allow_write + an allow-listed host (unknown = write).
# The memory session (acmcommand 2) and memory reads do not go through _call.
READ_USER_COMMANDS = frozenset({3, 18, 19, 25, 105, 113, 114, 115, 121, 128, 160})
READ_ACM_COMMANDS = frozenset({8, 33, 34})


def is_read_command(klass: int, cmd: int, params: bytes) -> bool:
    if klass == CLASS_ACM:
        return cmd in READ_ACM_COMMANDS
    if cmd == CMD_BYPASS:
        return not params            # without a parameter: bitmap read; with one: TOGGLE
    return cmd in READ_USER_COMMANDS



def clock_params(t: dt.datetime) -> bytes:
    """Parameters of command 9 as sent by RiscoUD "PC time -> Panel time":
    minute, hour, day, month, day of week (Sunday = 1), year little-endian, 0x00. Binary."""
    dow = (t.weekday() + 1) % 7 + 1
    return bytes([t.minute, t.hour, t.day, t.month, dow, t.year & 0xFF, t.year >> 8, 0])


_ENVELOPE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/" '
    'xmlns:SOAP-ENC="http://schemas.xmlsoap.org/soap/encoding/" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:ns="urn:engineapi">'
    '<SOAP-ENV:Body id="_0"><{op} xmlns="urn:engineapi"><commandtype>{ct}</commandtype>'
    '<data xsi:type="xsd:byte">{data}</data></{op}></SOAP-ENV:Body></SOAP-ENV:Envelope>'
)
_RESULT_RE = re.compile(r"<result[^>]*>([^<]*)</result>")


class SoapProtocolError(RuntimeError):
    """Malformed or unexpected reply from the ACM."""


class ClockRejected(RuntimeError):
    """The panel did not accept the clock setting (command 9): the reply carries its current
    clock after the result byte. Seen on the RS485 bus (stage C, 4 of 4 such replies left the
    clock unchanged); over the ACM the same reply form is assumed. Try again later."""


def clock_set_accepted(reply: "Reply") -> bool | None:
    """Result of command 9: True = accepted (data 01), False = rejected (data 01 + 7 bytes of
    the panel clock: minute, hour, day, month, day of week, year LE), None = other form."""
    if reply.data == bytes([0x01]):
        return True
    if len(reply.data) == 8 and reply.data[:1] == bytes([0x01]):
        return False
    return None


class InvalidAccessCode(PermissionError):
    """The panel rejected the remote access code: reply type 0x09 with error 0x0a to a user
    command. Not retried. The Remote ID is NOT verified by the ACM/panel (any value
    works); acmcommand 8 and the memory session flag (acmcommand 2) do not check the code."""


REPLY_REJECTED = 0x09        # reply type of a rejected user command      [fact]
ERROR_ACCESS_CODE = 0x0A     # with REPLY_REJECTED: wrong access code       [fact]

_TRANSIENT_ERRORS = (http.client.RemoteDisconnected, ConnectionError, ssl.SSLEOFError,
                     TimeoutError, SoapProtocolError)


def _bcd(digits: str, name: str) -> bytes:
    if len(digits) != 4 or not digits.isdigit():
        raise ValueError(f"{name} must be exactly 4 decimal digits")
    return bytes.fromhex(digits)


@dataclass(frozen=True)
class Credentials:
    remote_id: str      # 4 digits, ACM/panel "Remote ID code"
    access_code: str    # 4 digits, "Remote access code"

    def __repr__(self) -> str:  # never print secrets
        return "Credentials(remote_id=****, access_code=****)"


def checksum(data: bytes) -> int:
    """End-around-carry byte sum: result in 1..255, i.e. sum mod 255 with 0 written as 0xFF.

    Plain mod 256 fails on longer packets; plain mod 255 fails when the sum is a
    multiple of 255 - the ACM then sends 0xFF (e.g. reply with sum 765 = 3*255).
    """
    s = sum(data)
    return 0 if s == 0 else (s - 1) % 255 + 1


def build_packet(creds: Credentials, klass: int, cmd: int, params: bytes = b"") -> bytes:
    body = _bcd(creds.remote_id, "remote_id") + bytes([klass, cmd]) + params
    if len(body) > 255:
        raise ValueError("packet too long")
    return bytes([len(body)]) + body + bytes([checksum(body)]) + _bcd(creds.access_code, "access_code")


@dataclass(frozen=True)
class Reply:
    status: int      # byte after length, 0x03 in all observed replies
    kind: int        # 0x30 for user commands, cmd echo for acm commands
    data: bytes      # everything between header and checksum


def parse_reply(raw: bytes) -> Reply:
    if len(raw) < 4:
        raise SoapProtocolError(f"reply too short: {raw.hex(' ')}")
    n = raw[0]
    if len(raw) != n + 2:
        raise SoapProtocolError(f"length byte {n} does not match reply size {len(raw)}")
    body, chk = raw[1:1 + n], raw[1 + n]
    if checksum(body) != chk:
        raise SoapProtocolError(f"bad checksum in reply: {raw.hex(' ')}")
    return Reply(status=body[0], kind=body[1], data=bytes(body[2:]))


def parse_reply_lenient(raw: bytes) -> Reply:
    """For replies longer than 255 bytes (zone labels, command 115): the length byte
    and checksum do not follow the usual rule [hypothesis: ACM overflows them]. Takes
    everything after the 3-byte header except the last 2 bytes, without validation."""
    if len(raw) < 5:
        raise SoapProtocolError(f"reply too short: {raw.hex(' ')}")
    return Reply(status=raw[1], kind=raw[2], data=bytes(raw[3:-2]))


def build_envelope(operation: str, commandtype: int, packet: bytes) -> bytes:
    return _ENVELOPE.format(op=operation, ct=commandtype,
                            data=base64.b64encode(packet).decode()).encode()


def parse_envelope(xml: bytes) -> bytes:
    m = _RESULT_RE.search(xml.decode("utf-8", errors="replace"))
    if not m:
        raise SoapProtocolError(f"no <result> in reply: {xml[:200]!r}")
    return base64.b64decode(m.group(1)) if m.group(1) else b""


def legacy_tls_context() -> ssl.SSLContext:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        ctx.maximum_version = ssl.TLSVersion.TLSv1
    ctx.set_ciphers("AES256-SHA:@SECLEVEL=0")
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE           # ACM cert is self-signed and expired (2004)
    ctx.options |= ssl.OP_LEGACY_SERVER_CONNECT  # ACM lacks RFC 5746
    return ctx


class AcmSoapClient:
    def __init__(
        self,
        host: str,
        creds: Credentials,
        port: int = 3000,
        *,
        allow_write: bool = False,
        timeout: float = 5.0,
        trace: Callable[[str, bytes], None] | None = None,
        transport: Callable[[bytes], bytes] | None = None,
        write_hosts: set[str] | None = None,
    ) -> None:
        self.host, self.port, self.creds = host, port, creds
        self.allow_write = allow_write
        self._write_hosts = write_hosts  # None -> PROSYS_WRITE_ALLOWED_HOSTS
        self.timeout = timeout
        self._trace = trace
        self._transport = transport or self._https_post
        self._ctx = legacy_tls_context()
        self.retry_count = 0  # transient failures that were retried (diagnostics)

    # --- transport ---------------------------------------------------------------
    def _https_post(self, body: bytes) -> bytes:
        # One TLS connection per request, like RiscoUD (ACM replies "Connection: close").
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout,
                                           context=self._ctx)
        try:
            conn.request("POST", "/", body=body, headers={
                "Host": f"{self.host}:{self.port}",
                "User-Agent": "gSOAP/2.6",
                "Content-Type": "text/xml; charset=utf-8",
                "Connection": "close",
                "SOAPAction": '""',
            })
            resp = conn.getresponse()
            data = resp.read()
            if resp.status != 200:
                raise SoapProtocolError(f"HTTP {resp.status}: {data[:200]!r}")
            return data
        finally:
            conn.close()

    def _call(self, operation: str, klass: int, cmd: int, params: bytes = b"",
              retries: int = 2, strict: bool = True) -> Reply:
        # Transient failures seen on the ACM: first connection after idle dropped, timeouts and malformed replies while RiscoUD is connected.
        # Arm/disarm/set clock are idempotent, so repeating them is safe. TOGGLE commands
        # (bypass) must be sent with retries=0: a lost reply may hide an executed toggle.
        if not is_read_command(klass, cmd, params):
            self._check_write_allowed()   # second guard, also for callers of user_command()
        packet = build_packet(self.creds, klass, cmd, params)
        body = build_envelope(operation, cmd, packet)
        for attempt in range(retries + 1):
            try:
                if self._trace:
                    self._trace("TX", packet)
                raw = parse_envelope(self._transport(body))
                if self._trace:
                    self._trace("RX", raw)
                if not raw:
                    raise SoapProtocolError(f"empty result for {operation} {cmd}")
                reply = parse_reply(raw) if strict else parse_reply_lenient(raw)
                if reply.kind == REPLY_REJECTED and reply.data[:1] == bytes([ERROR_ACCESS_CODE]):
                    raise InvalidAccessCode("remote access code rejected by the panel")
                return reply
            except _TRANSIENT_ERRORS:
                if attempt == retries:
                    raise
                self.retry_count += 1
                time.sleep(0.5)
        raise AssertionError("unreachable")

    def _memory_session_flag(self, flag: int) -> None:
        """acmcommand 2 with packet [flag][access code]: 01 opens, 00 closes the memory
        session (RiscoUD Upload). The ACM answers with an empty response."""
        packet = bytes([flag]) + _bcd(self.creds.access_code, "access_code")
        raw = self._post_with_flag(build_envelope("acmcommand", 2, packet))
        if b"acmcommandResponse" not in raw:
            raise SoapProtocolError(f"unexpected memory session reply: {raw[:200]!r}")

    def _post_with_flag(self, envelope: bytes, retries: int = 2) -> bytes:
        for attempt in range(retries + 1):
            try:
                return self._transport(envelope)
            except _TRANSIENT_ERRORS:
                if attempt == retries:
                    raise
                self.retry_count += 1
                time.sleep(0.5)
        raise AssertionError("unreachable")

    @contextlib.contextmanager
    def memory_session(self):
        """Open a configuration memory session and ALWAYS close it (the panel stays
        disarmed/ready; reads without a session are refused with 03 03 09 0b).
        The open is inside the try: when its reply is lost the ACM may still have opened the
        session, so the close is sent in every case. A failing close never hides the original
        error."""
        try:
            self._memory_session_flag(1)
            yield self
        except BaseException:
            with contextlib.suppress(Exception):
                self._memory_session_flag(0)
            raise
        else:
            self._memory_session_flag(0)

    def memory_read_raw(self, params: bytes, retries: int = 2) -> bytes:
        """Read panel configuration memory (servermemorycommand 2, as RiscoUD "Upload").

        Packet: [n] 00 09 [params] [sum] [access code 2 B BCD] - no Remote ID. The reply is the
        raw memory content without header or checksum. Only request parameters captured from
        RiscoUD are used (see prosys.panel.MEMORY_READS); their field meaning is not decoded."""
        body = bytes([0x00, 0x09]) + params
        packet = bytes([len(body)]) + body + bytes([checksum(body)]) + _bcd(self.creds.access_code,
                                                                              "access_code")
        envelope = build_envelope("servermemorycommand", 2, packet)
        for attempt in range(retries + 1):
            try:
                raw = parse_envelope(self._transport(envelope))
                if not raw:
                    raise SoapProtocolError("empty memory read result")
                return raw
            except _TRANSIENT_ERRORS:
                if attempt == retries:
                    raise
                self.retry_count += 1
                time.sleep(0.5)
        raise AssertionError("unreachable")

    def user_command(self, cmd: int, params: bytes = b"", retries: int = 2,
                     strict: bool = True) -> Reply:
        return self._call("serverusercommand", CLASS_USER, cmd, params, retries, strict)

    def acm_command(self, cmd: int, params: bytes = b"") -> Reply:
        return self._call("acmcommand", CLASS_ACM, cmd, params)

    # --- read --------------------------------------------------------------------
    def acm_poll(self) -> Reply:
        return self.acm_command(CMD_ACM_POLL)

    def panel_version(self) -> str:
        r = self.user_command(CMD_PANEL_VERSION)
        return r.data[1:].split(b"\x00", 1)[0].decode("ascii", errors="replace")

    def system_block(self) -> bytes:
        """Reply data of command 18 without the leading result byte (system block)."""
        return self.user_command(CMD_SYSTEM_STATUS).data[1:]

    def zone_block(self, params: bytes = b"\x00\x08") -> bytes:
        """Reply data of command 19 without the leading result byte (zone block)."""
        return self.user_command(CMD_ZONE_STATUS, params).data[1:]

    # --- write (guarded) ---------------------------------------------------------------
    def _check_write_allowed(self) -> None:
        if not self.allow_write:
            raise WriteNotAllowed("write disabled: client created with allow_write=False")
        hosts = self._write_hosts if self._write_hosts is not None else allowed_write_hosts()
        if self.host not in hosts:
            raise WriteNotAllowed(f"write disabled: host {self.host!r} not allow-listed")

    def arm_raw(self, param: int) -> Reply:
        """Send command 32: arm away partition param+1 (00 = P1, 01 = P2)."""
        self._check_write_allowed()
        return self.user_command(CMD_ARM, bytes([param]))

    def bypass_map(self) -> bytes:
        """Command 136 without parameter: bypass BITMAP, zone n = byte (n-1)//8 bit (n-1)%8."""
        return self.user_command(CMD_BYPASS).data[1:]

    def bypass_toggle_raw(self, zone_index: int) -> bytes:
        """TOGGLE bypass of zone (index = zone number - 1). Sent once, never retried; returns
        the new bypass map. Callers must read the state first and toggle only when needed."""
        self._check_write_allowed()
        return self.user_command(CMD_BYPASS, bytes([zone_index]), retries=0).data[1:]

    def set_clock(self, t: dt.datetime) -> Reply:
        """Set the panel clock (command 9, minute resolution)."""
        self._check_write_allowed()
        return self.user_command(CMD_SET_CLOCK, clock_params(t))

    def stay_raw(self, param: int) -> Reply:
        """Send command 33: arm stay (home) partition param+1. Idempotent."""
        self._check_write_allowed()
        return self.user_command(CMD_STAY, bytes([param]))

    def disarm_raw(self, param: int) -> Reply:
        """Send command 34 with one raw parameter byte (0x00 = P1)."""
        self._check_write_allowed()
        return self.user_command(CMD_DISARM, bytes([param]))
