"""A stand-in SMSC for the SMPP client tests: a TCP server on localhost that speaks enough of SMPP 3.4 to be wrong in the ways a real one is.

Written from the SMPP v3.4 specification, the same document the client was written from, so a green run proves the client matches that reading and
nothing more. It binds one session at a time, checks the password, answers submit_sm with a message id, and can be told to throttle, refuse one part
of a joined message, go silent, drop the connection, send delivery receipts and send an inbound text.
"""
from __future__ import annotations

import socket
import struct
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.smsgate import smpp  # noqa: E402


class StandInSmsc:
    def __init__(self, *, system_id: str = "outbound", password: str = "s3cret"):
        self.system_id, self.password = system_id, password
        self.received: list[smpp.SubmitRequest] = []
        self.sequences: list[int] = []
        self.throttle_next = 0            # answer this many submit_sm with ESME_RTHROTTLED
        self.refuse_parts: set[int] = set()   # a SAR part number answered once with ESME_RTHROTTLED, then accepted
        self.fail_status: int | None = None   # answer every submit_sm with this status
        self.silent = False               # read submit_sm and never answer
        self.hold = False                 # read submit_sm and keep it unanswered until release()
        self._held: list[tuple[socket.socket, smpp.Pdu, smpp.SubmitRequest]] = []
        self.drop_on_submit = False       # close the connection on the next submit_sm without answering
        self.receipt_stat = "DELIVRD"
        self.send_receipts = True
        self.pad_ids = False              # receipts carry the id with leading zeros, the way some SMSCs do
        self.binds = 0
        self._deaf: set[socket.socket] = set()     # connections whose bytes go nowhere, as after a NAT forgets an idle one
        self.pings = 0
        self.acks: list[tuple[int, int, int]] = []    # what the client answered to the SMSC's own PDUs: (command_id, sequence, status)
        self._ids = 0
        self._conn: socket.socket | None = None
        self._lock = threading.Lock()
        self._server = socket.socket()
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(4)
        self.port = self._server.getsockname()[1]
        self._stop = False
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    # -- lifecycle
    def close(self) -> None:
        self._stop = True
        try:
            self._server.close()
        except OSError:
            pass
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except OSError:
                    pass

    def __enter__(self) -> "StandInSmsc":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- serving
    def _accept(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _recv_exact(self, conn: socket.socket, n: int) -> bytes:
        out = b""
        while len(out) < n:
            chunk = conn.recv(n - len(out))
            if not chunk:
                raise ConnectionError("closed")
            out += chunk
        return out

    def _write(self, conn: socket.socket, data: bytes) -> None:
        with self._lock:
            conn.sendall(data)

    def _serve(self, conn: socket.socket) -> None:
        bound = False
        try:
            while True:
                pdu = smpp.read_pdu(lambda n: self._recv_exact(conn, n))
                if conn in self._deaf:
                    continue
                if pdu.command_id == smpp.BIND_TRANSCEIVER:
                    system_id, i = smpp.take_cstring(pdu.body, 0)
                    password, _ = smpp.take_cstring(pdu.body, i)
                    if system_id != self.system_id:
                        self._write(conn, smpp.encode(pdu.command_id | smpp.RESPONSE_BIT, pdu.sequence, b"", smpp.ESME_RINVSYSID))
                    elif password != self.password:
                        self._write(conn, smpp.encode(pdu.command_id | smpp.RESPONSE_BIT, pdu.sequence, b"", smpp.ESME_RINVPASWD))
                    else:
                        bound = True
                        self.binds += 1
                        with self._lock:
                            self._conn = conn
                        self._write(conn, smpp.encode(pdu.command_id | smpp.RESPONSE_BIT, pdu.sequence, smpp.cstring(self.system_id, 16, "id")))
                elif not bound:
                    self._write(conn, smpp.encode(smpp.GENERIC_NACK, pdu.sequence, b"", smpp.ESME_RINVBNDSTS))
                elif pdu.command_id == smpp.ENQUIRE_LINK:
                    self.pings += 1
                    self._write(conn, smpp.encode(smpp.ENQUIRE_LINK | smpp.RESPONSE_BIT, pdu.sequence))
                elif pdu.command_id == smpp.UNBIND:
                    self._write(conn, smpp.encode(smpp.UNBIND | smpp.RESPONSE_BIT, pdu.sequence))
                    return
                elif pdu.command_id == smpp.SUBMIT_SM:
                    self._on_submit(conn, pdu)
                elif pdu.command_id == smpp.DELIVER_SM | smpp.RESPONSE_BIT or pdu.command_id == smpp.ENQUIRE_LINK | smpp.RESPONSE_BIT:
                    self.acks.append((pdu.command_id, pdu.sequence, pdu.status))
                else:
                    self._write(conn, smpp.encode(smpp.GENERIC_NACK, pdu.sequence, b"", smpp.ESME_RINVCMDID))
        except (ConnectionError, OSError, smpp.ProtocolError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _on_submit(self, conn: socket.socket, pdu: smpp.Pdu) -> None:
        req = smpp.parse_submit(pdu.body)
        self.sequences.append(pdu.sequence)
        if self.drop_on_submit:
            self.drop_on_submit = False
            conn.close()
            raise ConnectionError("dropped on purpose")
        if self.silent:
            return
        if self.hold:
            self._held.append((conn, pdu, req))
            return
        self._answer(conn, pdu, req)

    def release(self) -> None:
        """Answer, in order, every submit_sm that was held."""
        self.hold = False
        held, self._held = self._held, []
        for conn, pdu, req in held:
            self._answer(conn, pdu, req)

    def _answer(self, conn: socket.socket, pdu: smpp.Pdu, req: smpp.SubmitRequest) -> None:
        part = struct.unpack(">B", req.tlvs[smpp.TLV_SAR_SEGMENT_SEQNUM])[0] if smpp.TLV_SAR_SEGMENT_SEQNUM in req.tlvs else 1
        status = smpp.ESME_ROK
        if self.fail_status is not None:
            status = self.fail_status
        elif self.throttle_next > 0:
            self.throttle_next -= 1
            status = smpp.ESME_RTHROTTLED
        elif part in self.refuse_parts:
            self.refuse_parts.discard(part)
            status = smpp.ESME_RTHROTTLED
        if status != smpp.ESME_ROK:
            self._write(conn, smpp.encode(smpp.SUBMIT_SM | smpp.RESPONSE_BIT, pdu.sequence, b"", status))
            return
        self.received.append(req)
        self._ids += 1
        message_id = "%d" % (1000 + self._ids)
        self._write(conn, smpp.encode(smpp.SUBMIT_SM | smpp.RESPONSE_BIT, pdu.sequence, smpp.cstring(message_id, 65, "message_id")))
        if req.registered_delivery & 1 and self.send_receipts:
            self.send_receipt(message_id, self.receipt_stat)

    def go_deaf(self) -> None:
        """The connection bound now stays open and nothing on it is read any more. A new one works."""
        with self._lock:
            if self._conn is not None:
                self._deaf.add(self._conn)

    # -- things the SMSC says on its own
    def _deliver(self, source: str, destination: str, esm_class: int, data_coding: int, payload: bytes) -> None:
        body = smpp.submit_body(source, destination, payload, data_coding=data_coding, registered_delivery=0, esm_class=esm_class)
        with self._lock:
            conn = self._conn
        if conn is None:
            raise RuntimeError("nothing is bound")
        self._seq = getattr(self, "_seq", 0) + 1
        self._write(conn, smpp.encode(smpp.DELIVER_SM, self._seq, body))

    def send_receipt(self, message_id: str, stat: str) -> None:
        shown = ("00" + message_id) if self.pad_ids else message_id
        text = "id:%s sub:001 dlvrd:%03d submit date:2612140600 done date:2612140601 stat:%s err:000 Text:..........." % (
            shown, 1 if stat == "DELIVRD" else 0, stat)
        self._deliver("+639170000000", "+15550100199", smpp.ESM_CLASS_DELIVERY_RECEIPT, 0, text.encode("ascii"))

    def send_inbound(self, source: str, destination: str, text: str) -> None:
        from app.smsgate import segments
        self._deliver(source, destination, 0, 0, segments.encode_gsm7(text))

    def send_enquire_link(self) -> None:
        with self._lock:
            conn = self._conn
        self._write(conn, smpp.encode(smpp.ENQUIRE_LINK, 777))
