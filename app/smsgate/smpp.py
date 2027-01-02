"""An SMPP 3.4 client for a direct aggregator or SMSC link (standard library only).

Written from the SMPP v3.4 specification (Issue 1.2) and tested only against a stand-in SMSC on localhost (tests/smsc_stand_in.py).
It has never been bound to a real carrier or aggregator; see docs/sms-platform.md.

Rules that shape it:

* A bind is a session, not a request. One client owns one TCP connection and is used by one worker at a time.
* The window is respected: at most `window` submit_sm are unanswered at once, because an SMSC that is flooded answers ESME_RTHROTTLED
  or just stops reading.
* ESME_RTHROTTLED and ESME_RMSGQFUL are not failures of the message. They raise `Throttled`, and the parts the SMSC DID accept before it are
  carried on the exception so the caller never sends them twice.
* A response that never arrives is `SubmitUnknown`, never a retry: the SMSC may already hold the message, and a second submit texts the person twice.
* A delivery receipt arrives as a deliver_sm with esm_class bit 0x04 and is acknowledged at once; an inbound text is a deliver_sm without it.
* The password never reaches a log line, an exception message or a repr.
"""
from __future__ import annotations

import logging
import re
import select
import socket
import struct
import time
from dataclasses import dataclass, field, replace
from typing import Callable

from . import segments

log = logging.getLogger("app.smsgate.smpp")

HEADER = struct.Struct(">IIII")
#: The largest PDU this client will read. The spec leaves it to the SMSC; 64 KiB is far above any submit_sm and stops a bad length from allocating gigabytes.
MAX_PDU_BYTES = 65536
RESPONSE_BIT = 0x80000000

BIND_RECEIVER, BIND_TRANSMITTER, SUBMIT_SM, DELIVER_SM, UNBIND, BIND_TRANSCEIVER, ENQUIRE_LINK = 0x01, 0x02, 0x04, 0x05, 0x06, 0x09, 0x15
GENERIC_NACK = 0x80000000

ESME_ROK, ESME_RINVMSGLEN, ESME_RINVCMDLEN, ESME_RINVCMDID, ESME_RINVBNDSTS = 0x00, 0x01, 0x02, 0x03, 0x04
ESME_RMSGQFUL, ESME_RBINDFAIL, ESME_RINVPASWD, ESME_RINVSYSID = 0x14, 0x0D, 0x0E, 0x0F
ESME_RSUBMITFAIL, ESME_RTHROTTLED = 0x45, 0x58
STATUS_NAMES = {
    0x00: "ESME_ROK", 0x01: "ESME_RINVMSGLEN", 0x02: "ESME_RINVCMDLEN", 0x03: "ESME_RINVCMDID", 0x04: "ESME_RINVBNDSTS", 0x05: "ESME_RALYBND",
    0x0D: "ESME_RBINDFAIL", 0x0E: "ESME_RINVPASWD", 0x0F: "ESME_RINVSYSID", 0x14: "ESME_RMSGQFUL", 0x45: "ESME_RSUBMITFAIL", 0x58: "ESME_RTHROTTLED",
}
#: Statuses that mean "slow down and try again later", not "this message is bad".
BACK_OFF_STATUSES = frozenset({ESME_RTHROTTLED, ESME_RMSGQFUL})

TLV_RECEIPTED_MESSAGE_ID, TLV_SAR_MSG_REF_NUM, TLV_SAR_TOTAL_SEGMENTS, TLV_SAR_SEGMENT_SEQNUM = 0x001E, 0x020C, 0x020E, 0x020F
TLV_MESSAGE_PAYLOAD, TLV_MESSAGE_STATE = 0x0424, 0x0427

DATA_CODING_DEFAULT, DATA_CODING_UCS2 = 0x00, 0x08
ESM_CLASS_DELIVERY_RECEIPT = 0x04
#: The short_message begins with a header of its own (the numbering of a long text), which is not part of what was written.
ESM_CLASS_UDHI = 0x40
DATA_CODING_IA5, DATA_CODING_LATIN1 = 0x01, 0x03
SEQUENCE_MAX = 0x7FFFFFFF
MAX_SHORT_MESSAGE = 254

_E164 = re.compile(r"\+[1-9][0-9]{7,14}")
_ALPHA_SENDER = re.compile(r"[A-Za-z][A-Za-z0-9 ]{0,10}")


# ---------------------------------------------------------------- errors

class SmppError(Exception):
    """Base class. Messages are built from known-safe parts, never from the password."""


class ProtocolError(SmppError):
    """The peer sent something that is not a valid PDU (a bad length, a truncated body)."""


class Disconnected(SmppError):
    """The connection closed before a full PDU arrived."""


class BindFailed(SmppError):
    def __init__(self, status: int):
        super().__init__("bind refused: %s" % STATUS_NAMES.get(status, "0x%08x" % status))
        self.status = status


class SubmitFailed(SmppError):
    """The SMSC refused a part for a reason that retrying will not fix."""

    def __init__(self, status: int, accepted: list["Submitted"]):
        super().__init__("submit refused: %s" % STATUS_NAMES.get(status, "0x%08x" % status))
        self.status = status
        self.accepted = accepted


class Throttled(SmppError):
    """The SMSC asked for less traffic. `accepted` are the parts it took before saying so; they must not be sent again."""

    def __init__(self, status: int, accepted: list["Submitted"]):
        super().__init__("back off: %s" % STATUS_NAMES.get(status, "0x%08x" % status))
        self.status = status
        self.accepted = accepted


class SubmitUnknown(SmppError):
    """No answer arrived in time. The message may or may not be queued; the caller decides, and a blind resend is the wrong default."""

    def __init__(self, sequences: list[int], accepted: list["Submitted"]):
        super().__init__("no response for %d submit_sm" % len(sequences))
        self.sequences = sequences
        self.accepted = accepted


# ---------------------------------------------------------------- PDUs

@dataclass(frozen=True)
class Pdu:
    command_id: int
    status: int
    sequence: int
    body: bytes = b""

    @property
    def is_response(self) -> bool:
        return bool(self.command_id & RESPONSE_BIT)


def encode(command_id: int, sequence: int, body: bytes = b"", status: int = ESME_ROK) -> bytes:
    if not 1 <= sequence <= SEQUENCE_MAX:
        raise ValueError("a sequence number is 1 to 0x7FFFFFFF, got %r" % (sequence,))
    return HEADER.pack(HEADER.size + len(body), command_id, status, sequence) + body


def decode(data: bytes) -> Pdu:
    """Parse one complete PDU, checking that its own length field matches the bytes given."""
    if len(data) < HEADER.size:
        raise ProtocolError("a PDU is at least 16 bytes")
    length, command_id, status, sequence = HEADER.unpack_from(data)
    if length != len(data):
        raise ProtocolError("command_length %d does not match %d bytes" % (length, len(data)))
    return Pdu(command_id, status, sequence, data[HEADER.size:])


def read_pdu(recv_exact: Callable[[int], bytes]) -> Pdu:
    """Read one PDU from a source of exact-length reads. The length is checked BEFORE the body is requested."""
    head = recv_exact(4)
    (length,) = struct.unpack(">I", head)
    if length < HEADER.size or length > MAX_PDU_BYTES:
        raise ProtocolError("command_length %d is outside 16 to %d" % (length, MAX_PDU_BYTES))
    return decode(head + recv_exact(length - 4))


def cstring(value: str, max_bytes: int, field_name: str) -> bytes:
    raw = value.encode("ascii")
    if b"\x00" in raw:
        raise ValueError("%s holds a NUL byte" % field_name)
    if len(raw) + 1 > max_bytes:
        raise ValueError("%s is %d bytes, the limit with its NUL is %d" % (field_name, len(raw) + 1, max_bytes))
    return raw + b"\x00"


def take_cstring(body: bytes, offset: int) -> tuple[str, int]:
    end = body.find(b"\x00", offset)
    if end < 0:
        raise ProtocolError("a C-string has no terminating NUL")
    return body[offset:end].decode("ascii", "replace"), end + 1


def tlv(tag: int, value: bytes) -> bytes:
    return struct.pack(">HH", tag, len(value)) + value


def parse_tlvs(data: bytes) -> dict[int, bytes]:
    out: dict[int, bytes] = {}
    i = 0
    while i < len(data):
        if i + 4 > len(data):
            raise ProtocolError("a TLV header is cut short")
        tag, length = struct.unpack_from(">HH", data, i)
        i += 4
        if i + length > len(data):
            raise ProtocolError("a TLV value is cut short")
        out[tag] = data[i:i + length]
        i += length
    return out


def bind_body(system_id: str, password: str, system_type: str = "", interface_version: int = 0x34, address_range: str = "") -> bytes:
    return (cstring(system_id, 16, "system_id") + cstring(password, 9, "password") + cstring(system_type, 13, "system_type")
            + bytes([interface_version, 0, 0]) + cstring(address_range, 41, "address_range"))


def address(value: str, field_name: str) -> tuple[int, int, str]:
    """(ton, npi, digits). A plus-prefixed E.164 number is international/ISDN; a short alphanumeric sender is alphanumeric/unknown."""
    if _E164.fullmatch(value):
        return 1, 1, value[1:]
    if field_name == "source_addr" and _ALPHA_SENDER.fullmatch(value):
        return 5, 0, value
    raise ValueError("%s %r is neither an E.164 number nor (for a source) an alphanumeric sender of 11 characters or fewer" % (field_name, value))


def submit_body(source: str, destination: str, short_message: bytes, *, data_coding: int, registered_delivery: int = 1, esm_class: int = 0,
                tlvs: bytes = b"", priority: int = 0) -> bytes:
    if len(short_message) > MAX_SHORT_MESSAGE:
        raise ValueError("short_message is %d octets, the limit is %d" % (len(short_message), MAX_SHORT_MESSAGE))
    s_ton, s_npi, s_addr = address(source, "source_addr")
    d_ton, d_npi, d_addr = address(destination, "destination_addr")
    return (cstring("", 6, "service_type") + bytes([s_ton, s_npi]) + cstring(s_addr, 21, "source_addr")
            + bytes([d_ton, d_npi]) + cstring(d_addr, 21, "destination_addr")
            + bytes([esm_class, 0, priority]) + cstring("", 17, "schedule_delivery_time") + cstring("", 17, "validity_period")
            + bytes([registered_delivery, 0, data_coding, 0, len(short_message)]) + short_message + tlvs)


@dataclass(frozen=True)
class SubmitRequest:
    source: str
    destination: str
    esm_class: int
    registered_delivery: int
    data_coding: int
    short_message: bytes
    tlvs: dict[int, bytes]


def number(ton: int, digits: str, *, beside_us: bool = False) -> str:
    """The number as it is stored, "+" and country code. SMSCs do not agree on how they mark one (international, unknown, national), and a STOP
    read as bare digits matches nobody. Short codes and sender names are returned as they came.
    `beside_us`: the other end is a US number, so ten unmarked digits are a US number written without its 1."""
    if ton not in (0, 1, 2) or not digits.isdigit() or digits.startswith("0"):
        return digits
    if len(digits) == 10 and digits[0] >= "2" and (ton == 2 or (ton == 0 and beside_us)):
        return "+1" + digits
    return "+" + digits if 8 <= len(digits) <= 15 else digits


def parse_submit(body: bytes) -> SubmitRequest:
    """Read a submit_sm or deliver_sm body (the two share one layout)."""
    _, i = take_cstring(body, 0)
    s_ton = body[i]
    source, i = take_cstring(body, i + 2)
    d_ton = body[i]
    destination, i = take_cstring(body, i + 2)
    esm_class = body[i]
    i += 3
    _, i = take_cstring(body, i)
    _, i = take_cstring(body, i)
    registered_delivery, data_coding, sm_length = body[i], body[i + 2], body[i + 4]
    i += 5
    if i + sm_length > len(body):
        raise ProtocolError("sm_length runs past the end of the PDU")
    short = body[i:i + sm_length]
    destination = number(d_ton, destination)
    return SubmitRequest(number(s_ton, source, beside_us=destination.startswith("+1")), destination,
                         esm_class, registered_delivery, data_coding, short, parse_tlvs(body[i + sm_length:]))


def inbound_text(req: SubmitRequest) -> str:
    """What a person texted. Whatever the bytes hold, something readable comes back: a reply is read between two submits, so an error here would
    stop the texts still waiting to go out."""
    # a link may carry the text, a STOP included, in message_payload and leave short_message empty
    data = req.short_message or req.tlvs.get(TLV_MESSAGE_PAYLOAD, b"")
    if req.esm_class & ESM_CLASS_UDHI and data:
        data = data[data[0] + 1:]
    if req.data_coding == DATA_CODING_UCS2:
        return data.decode("utf-16-be", "replace")
    if req.data_coding not in (DATA_CODING_IA5, DATA_CODING_LATIN1):
        try:
            return segments.decode_gsm7(data)
        except ValueError:
            pass
    return data.decode("latin-1")


@dataclass(frozen=True)
class Receipt:
    message_id: str
    submitted: int
    delivered: int
    submit_date: str
    done_date: str
    stat: str
    err: str
    text: str
    #: which deliver_sm carried it, and on which connection, so it can be acknowledged later
    sequence: int = field(default=0, compare=False)
    session: int = field(default=0, compare=False)


_RECEIPT = re.compile(
    r"id:(?P<id>\S+)\s+sub:(?P<sub>\d+)\s+dlvrd:(?P<dlvrd>\d+)\s+submit date:(?P<sd>\d+)\s+done date:(?P<dd>\d+)\s+stat:(?P<stat>[A-Z]+)\s+err:(?P<err>\w+)"
    r"(?:\s+text:(?P<text>.*))?", re.IGNORECASE | re.DOTALL)
FINAL_STATS = frozenset({"DELIVRD", "EXPIRED", "DELETED", "UNDELIV", "REJECTD", "UNKNOWN"})


def parse_receipt(text: str) -> Receipt:
    m = _RECEIPT.search(text)
    if m is None:
        raise ProtocolError("the short_message is not a delivery receipt")
    return Receipt(m["id"], int(m["sub"]), int(m["dlvrd"]), m["sd"], m["dd"], m["stat"].upper(), m["err"], (m["text"] or "")[:20])


def same_message_id(a: str, b: str) -> bool:
    """Receipts and responses often disagree on zero padding (and, on old SMSCs, decimal against hex); compare without the padding and the case."""
    return a.lstrip("0").lower() == b.lstrip("0").lower()


@dataclass(frozen=True)
class Submitted:
    message_id: str
    sequence: int
    part: int


@dataclass(frozen=True)
class Inbound:
    """A text a person sent to one of our numbers (a deliver_sm that is not a receipt)."""
    source: str
    destination: str
    text: str
    sequence: int = field(default=0, compare=False)
    session: int = field(default=0, compare=False)


def build_submit_pdus(source: str, destination: str, text: str, *, first_sequence: int, sar_reference: int, registered_delivery: int = 1,
                      skip_parts: frozenset[int] = frozenset()) -> list[bytes]:
    """One submit_sm per segment. A joined message carries the SAR TLVs, which the spec defines for exactly this.
    `skip_parts` (1 based part numbers) leaves out parts the SMSC already accepted, so a retry continues the message instead of repeating it.
    The accepted parts are a set, not a prefix, because with a window of several the SMSC can take part 3 and refuse part 2."""
    seg = segments.split(text)
    out = []
    total = seg.count
    for n, part in enumerate(seg.parts, start=1):
        if n in skip_parts:
            continue
        if seg.encoding == "gsm7":
            data, coding = segments.encode_gsm7(part), DATA_CODING_DEFAULT
        else:
            data, coding = part.encode("utf-16-be"), DATA_CODING_UCS2
        extra = b""
        if total > 1:
            extra = (tlv(TLV_SAR_MSG_REF_NUM, struct.pack(">H", sar_reference & 0xFFFF)) + tlv(TLV_SAR_TOTAL_SEGMENTS, bytes([total]))
                     + tlv(TLV_SAR_SEGMENT_SEQNUM, bytes([n])))
        body = submit_body(source, destination, data, data_coding=coding, registered_delivery=registered_delivery, tlvs=extra)
        out.append(encode(SUBMIT_SM, first_sequence + len(out), body))
    return out


# ---------------------------------------------------------------- client

class SmppClient:
    """One bound transceiver session. Not thread safe: give each worker its own."""

    def __init__(self, host: str, port: int, system_id: str, password: str, *, system_type: str = "", window: int = 8, timeout: float = 5.0,
                 clock: Callable[[], float] = time.monotonic):
        if window < 1:
            raise ValueError("the window is at least 1")
        self.host, self.port, self.system_id, self.system_type = host, port, system_id, system_type
        self._password = password
        self.window = window
        self.timeout = timeout
        self._clock = clock
        self._sock: socket.socket | None = None
        self._sequence = 0
        self._sar = 0
        self.last_sar_reference = 0
        self.bound = False
        self.last_activity = clock()
        self.events: list[Receipt | Inbound] = []
        #: False when the caller acknowledges each deliver_sm itself, after storing it: what was never acknowledged, the SMSC still holds.
        self.ack_on_receive = True
        self._session = 0
        self._answers: dict[int, Pdu] = {}

    def __repr__(self) -> str:
        return "SmppClient(%s:%s system_id=%r bound=%s)" % (self.host, self.port, self.system_id, self.bound)

    # -- plumbing
    def _next_sequence(self) -> int:
        self._sequence = self._sequence % SEQUENCE_MAX + 1
        return self._sequence

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        chunks, got = [], 0
        while got < n:
            try:
                chunk = self._sock.recv(n - got)
            except socket.timeout as exc:
                raise TimeoutError("no data within %.1f s" % self.timeout) from exc
            if not chunk:
                raise Disconnected("the SMSC closed the connection")
            chunks.append(chunk)
            got += len(chunk)
        return b"".join(chunks)

    def _send(self, data: bytes) -> None:
        if self._sock is None:
            raise Disconnected("not connected")
        self._sock.sendall(data)
        self.last_activity = self._clock()

    def _read_one(self) -> Pdu:
        try:
            pdu = read_pdu(self._recv_exact)
        except TimeoutError:
            # Half a PDU may have been read, so the framing of the stream is lost. The session is dropped and the caller rebinds.
            self.close()
            raise
        self.last_activity = self._clock()
        return pdu

    def _handle_unsolicited(self, pdu: Pdu) -> None:
        if pdu.command_id == DELIVER_SM:
            req = parse_submit(pdu.body)
            if req.esm_class & 0x3C == ESM_CLASS_DELIVERY_RECEIPT:
                try:
                    # some links carry the receipt in message_payload and leave short_message empty, as they do a reply
                    event = parse_receipt((req.short_message or req.tlvs.get(TLV_MESSAGE_PAYLOAD, b"")).decode("ascii", "replace"))
                except ProtocolError:
                    event = None  # a receipt that cannot be read is acknowledged and dropped
            else:
                event = Inbound(req.source, req.destination, inbound_text(req))
            if event is not None:
                self.events.append(replace(event, sequence=pdu.sequence, session=self._session))
            if self.ack_on_receive:
                self._send(encode(DELIVER_SM | RESPONSE_BIT, pdu.sequence, b"\x00", ESME_ROK))
        elif pdu.command_id == ENQUIRE_LINK:
            self._send(encode(ENQUIRE_LINK | RESPONSE_BIT, pdu.sequence))
        elif pdu.command_id == UNBIND:
            self._send(encode(UNBIND | RESPONSE_BIT, pdu.sequence))
            self.bound = False
        elif pdu.is_response:
            self._answers[pdu.sequence] = pdu
        else:
            self._send(encode(GENERIC_NACK, pdu.sequence, status=ESME_RINVCMDID))

    def _pump_until(self, sequences: set[int]) -> None:
        """Read and file PDUs until every sequence has an answer in `_answers`."""
        while not sequences <= self._answers.keys():
            self._handle_unsolicited(self._read_one())

    # -- session
    def connect(self) -> None:
        self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._sock.settimeout(self.timeout)
        self._session += 1

    def bind(self) -> None:
        if self._sock is None:
            self.connect()
        seq = self._next_sequence()
        self._send(encode(BIND_TRANSCEIVER, seq, bind_body(self.system_id, self._password, self.system_type)))
        self._pump_until({seq})
        answer = self._answers.pop(seq)
        if answer.command_id == GENERIC_NACK or answer.status != ESME_ROK:
            self.close()
            raise BindFailed(answer.status)
        self.bound = True

    def enquire_link(self) -> None:
        seq = self._next_sequence()
        self._send(encode(ENQUIRE_LINK, seq))
        self._pump_until({seq})
        self._answers.pop(seq)

    def keepalive_due(self, interval: float) -> bool:
        return self.bound and self._clock() - self.last_activity >= interval

    def unbind(self) -> None:
        if self._sock is not None and self.bound:
            try:
                seq = self._next_sequence()
                self._send(encode(UNBIND, seq))
                self._pump_until({seq})
            except (SmppError, OSError, TimeoutError):
                pass
        self.close()

    def close(self) -> None:
        self.bound = False
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def acknowledge(self, event: Receipt | Inbound) -> bool:
        """Answer the deliver_sm that carried this event. False when that connection is gone: the SMSC then delivers it again."""
        if self._sock is None or event.session != self._session:
            return False
        try:
            self._send(encode(DELIVER_SM | RESPONSE_BIT, event.sequence, b"\x00", ESME_ROK))
        except OSError:
            self.close()
            return False
        return True

    # -- traffic
    def submit(self, source: str, destination: str, text: str, *, register_delivery: bool = True, sar_reference: int | None = None,
               skip_parts: frozenset[int] = frozenset()) -> list[Submitted]:
        """Send one text, as many submit_sm as it has segments, never more than `window` unanswered at once.

        To continue a message after `Throttled`, pass the same `sar_reference` (it is `last_sar_reference` of the first attempt) and `skip_parts`
        = the part numbers already accepted; the SMSC then sees one joined message, not two."""
        if not self.bound:
            raise SmppError("not bound")
        if sar_reference is None:
            self._sar = (self._sar + 1) & 0xFFFF
            sar_reference = self._sar
        self.last_sar_reference = sar_reference
        total = segments.count(text)
        remaining = [n for n in range(1, total + 1) if n not in skip_parts]
        to_send = len(remaining)
        if to_send < 1:
            raise ValueError("every part was already accepted")
        if self._sequence + to_send > SEQUENCE_MAX:
            self._sequence = 0  # wrap before a run of numbers would cross the top, so one message never straddles it
        first = self._sequence + 1
        pdus = build_submit_pdus(source, destination, text, first_sequence=first, sar_reference=sar_reference,
                                 registered_delivery=1 if register_delivery else 0, skip_parts=skip_parts)
        self._sequence += len(pdus)
        sequences = list(range(first, first + len(pdus)))
        outstanding: list[int] = []
        accepted: list[Submitted] = []
        refusal: int | None = None

        def settle(seq: int) -> None:
            nonlocal refusal
            answer = self._answers.pop(seq)
            part = remaining[seq - first]
            if answer.status == ESME_ROK:
                message_id, _ = take_cstring(answer.body, 0)
                accepted.append(Submitted(message_id, seq, part))
            elif refusal is None:
                refusal = answer.status

        try:
            for seq, pdu in zip(sequences, pdus):
                while len(outstanding) >= self.window:
                    oldest = outstanding.pop(0)
                    self._pump_until({oldest})
                    settle(oldest)
                if refusal is not None:
                    break
                self._send(pdu)
                outstanding.append(seq)
            for seq in outstanding:
                self._pump_until({seq})
                settle(seq)
        except TimeoutError as exc:
            unanswered = [s for s in outstanding if s not in self._answers]
            raise SubmitUnknown(unanswered, accepted) from exc
        if refusal is not None:
            if refusal in BACK_OFF_STATUSES:
                raise Throttled(refusal, accepted)
            raise SubmitFailed(refusal, accepted)
        return accepted

    def receive(self, timeout: float = 0.2) -> list[Receipt | Inbound]:
        """Read whatever the SMSC has sent (receipts, inbound texts, its own enquire_link) and return what became an event."""
        if self._sock is None:
            raise Disconnected("not connected")
        while self._sock is not None:
            readable, _, _ = select.select([self._sock], [], [], timeout)
            if not readable:
                break
            # Something has started to arrive, so the whole PDU is read under the normal timeout; an idle wait never cuts one in half.
            self._handle_unsolicited(self._read_one())
            timeout = 0.0
        out, self.events = self.events, []
        return out
