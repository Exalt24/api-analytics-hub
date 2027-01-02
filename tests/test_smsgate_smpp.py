"""The SMPP client against the stand-in SMSC (tests/smsc_stand_in.py), plus the PDU codec on its own.

Each behaviour has a test and, where it could pass for the wrong reason, a control. tests/mutation_check_smsgate.py breaks each guard in the code
and requires the named test to go red. The stand-in was written from the same specification as the client, so green means "matches that reading".
"""
from __future__ import annotations

import random
import struct
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.smsgate import segments, smpp  # noqa: E402
from smsc_stand_in import StandInSmsc  # noqa: E402

PASSWORD = "pw" + "-Zk3" + "q"
SOURCE = "+1" + "555" + "010" + "0199"
DEST = "+63" + "917" + "000" + "0000"


@pytest.fixture
def smsc():
    with StandInSmsc(system_id="outbound", password=PASSWORD) as server:
        yield server


def client(server, **kw) -> smpp.SmppClient:
    kw.setdefault("timeout", 2.0)
    c = smpp.SmppClient("127.0.0.1", server.port, "outbound", PASSWORD, **kw)
    return c


@pytest.fixture
def bound(smsc):
    c = client(smsc)
    c.bind()
    yield c
    c.close()


# ---------------------------------------------------------------- the codec

def test_a_pdu_round_trips_and_its_length_field_is_checked():
    data = smpp.encode(smpp.ENQUIRE_LINK, 7)
    pdu = smpp.decode(data)
    assert (pdu.command_id, pdu.status, pdu.sequence, pdu.body) == (smpp.ENQUIRE_LINK, 0, 7, b"")
    with pytest.raises(smpp.ProtocolError):
        smpp.decode(data + b"\x00")
    with pytest.raises(smpp.ProtocolError):
        smpp.decode(data[:10])


def test_a_length_outside_the_sane_range_is_refused_before_any_body_is_read():
    asked: list[int] = []

    def feed(n: int) -> bytes:
        asked.append(n)
        return struct.pack(">I", 10)[:n] if n == 4 else b""

    with pytest.raises(smpp.ProtocolError):
        smpp.read_pdu(feed)
    assert asked == [4]
    big = struct.pack(">I", smpp.MAX_PDU_BYTES + 1)
    asked_big: list[int] = []

    def feed_big(n: int) -> bytes:
        asked_big.append(n)
        return big if n == 4 else b""

    with pytest.raises(smpp.ProtocolError):
        smpp.read_pdu(feed_big)
    assert asked_big == [4]                  # refused on the length alone, before the body was requested


def test_a_sequence_number_outside_1_to_7fffffff_is_refused():
    for bad in (0, smpp.SEQUENCE_MAX + 1, -1):
        with pytest.raises(ValueError):
            smpp.encode(smpp.ENQUIRE_LINK, bad)
    smpp.encode(smpp.ENQUIRE_LINK, smpp.SEQUENCE_MAX)


def test_a_c_string_over_its_limit_or_holding_a_nul_is_refused():
    assert smpp.cstring("a" * 15, 16, "system_id") == b"a" * 15 + b"\x00"
    with pytest.raises(ValueError):
        smpp.cstring("a" * 16, 16, "system_id")
    with pytest.raises(ValueError):
        smpp.cstring("a\x00b", 16, "system_id")


def test_addresses_are_typed_e164_or_alphanumeric_and_nothing_else():
    assert smpp.address(SOURCE, "source_addr") == (1, 1, SOURCE[1:])
    assert smpp.address("OutboundX", "source_addr") == (5, 0, "OutboundX")
    for bad in ("15550100199", "+0123456789", "+1555", "Way too long sender", "bad;sender"):
        with pytest.raises(ValueError):
            smpp.address(bad, "source_addr")
    with pytest.raises(ValueError):
        smpp.address("OutboundX", "destination_addr")   # a destination is always a number


def test_a_tlv_cut_short_is_refused():
    assert smpp.parse_tlvs(smpp.tlv(0x020E, b"\x03")) == {0x020E: b"\x03"}
    with pytest.raises(smpp.ProtocolError):
        smpp.parse_tlvs(b"\x02\x0e\x00\x05\x01")
    with pytest.raises(smpp.ProtocolError):
        smpp.parse_tlvs(b"\x02\x0e")


def test_a_receipt_parses_and_a_text_that_is_not_one_is_refused():
    r = smpp.parse_receipt("id:0012345 sub:001 dlvrd:001 submit date:2612140600 done date:2612140601 stat:DELIVRD err:000 Text:hello")
    assert (r.message_id, r.stat, r.err, r.submitted, r.delivered, r.text) == ("0012345", "DELIVRD", "000", 1, 1, "hello")
    assert smpp.parse_receipt("id:9 sub:001 dlvrd:000 submit date:1 done date:2 stat:undeliv err:069").stat == "UNDELIV"
    with pytest.raises(smpp.ProtocolError):
        smpp.parse_receipt("thanks for your order")


def test_message_ids_match_ignoring_zero_padding_and_case_but_not_otherwise():
    assert smpp.same_message_id("0012AB", "12ab")
    assert not smpp.same_message_id("12ab", "12ac")
    assert not smpp.same_message_id("120", "12")       # trailing zeros are part of the id; only leading padding is dropped


def test_submit_body_refuses_a_short_message_over_254_octets():
    with pytest.raises(ValueError):
        smpp.submit_body(SOURCE, DEST, b"x" * 255, data_coding=0)


# ---------------------------------------------------------------- bind

def test_a_correct_bind_succeeds(smsc):
    c = client(smsc)
    c.bind()
    assert c.bound and smsc.binds == 1
    c.close()


def test_a_wrong_password_is_refused_with_the_status_name_and_never_echoes_the_password(smsc):
    c = smpp.SmppClient("127.0.0.1", smsc.port, "outbound", "wrong-pw", timeout=2.0)
    with pytest.raises(smpp.BindFailed) as err:
        c.bind()
    assert err.value.status == smpp.ESME_RINVPASWD
    assert "ESME_RINVPASWD" in str(err.value) and "wrong-pw" not in str(err.value) and "wrong-pw" not in repr(c)
    assert not c.bound and c._sock is None          # a failed bind leaves no connection open


def test_a_wrong_system_id_is_refused(smsc):
    c = smpp.SmppClient("127.0.0.1", smsc.port, "someone", PASSWORD, timeout=2.0)
    with pytest.raises(smpp.BindFailed) as err:
        c.bind()
    assert err.value.status == smpp.ESME_RINVSYSID


def test_submitting_before_binding_is_refused(smsc):
    with pytest.raises(smpp.SmppError, match="not bound"):
        client(smsc).submit(SOURCE, DEST, "hello")


# ---------------------------------------------------------------- submit

def test_a_short_gsm_text_is_one_submit_with_default_coding_and_a_message_id(smsc, bound):
    done = bound.submit(SOURCE, DEST, "Your code is 1234 {ok}")
    assert len(done) == 1 and done[0].message_id == "1001" and done[0].part == 1
    req = smsc.received[0]
    assert (req.source, req.destination, req.data_coding, req.registered_delivery) == (SOURCE, DEST, 0, 1)
    assert segments.decode_gsm7(req.short_message) == "Your code is 1234 {ok}"
    assert smpp.TLV_SAR_MSG_REF_NUM not in req.tlvs


def test_a_text_with_an_emoji_goes_as_ucs2(smsc, bound):
    bound.submit(SOURCE, DEST, "ok \U0001F600")
    req = smsc.received[0]
    assert req.data_coding == smpp.DATA_CODING_UCS2 and req.short_message.decode("utf-16-be") == "ok \U0001F600"


def test_a_long_text_goes_as_one_submit_per_segment_with_matching_sar_tlvs(smsc, bound):
    text = "".join(chr(97 + i % 26) for i in range(400))
    done = bound.submit(SOURCE, DEST, text)
    assert len(done) == segments.count(text) == 3
    assert [d.part for d in done] == [1, 2, 3] and len({d.message_id for d in done}) == 3
    refs = {struct.unpack(">H", r.tlvs[smpp.TLV_SAR_MSG_REF_NUM])[0] for r in smsc.received}
    assert len(refs) == 1
    assert [r.tlvs[smpp.TLV_SAR_SEGMENT_SEQNUM][0] for r in smsc.received] == [1, 2, 3]
    assert {r.tlvs[smpp.TLV_SAR_TOTAL_SEGMENTS][0] for r in smsc.received} == {3}
    assert "".join(segments.decode_gsm7(r.short_message) for r in smsc.received) == text


def test_two_long_messages_get_different_sar_references(smsc, bound):
    bound.submit(SOURCE, DEST, "x" * 200)
    bound.submit(SOURCE, DEST, "y" * 200)
    refs = [struct.unpack(">H", r.tlvs[smpp.TLV_SAR_MSG_REF_NUM])[0] for r in smsc.received]
    assert refs[0] == refs[1] and refs[2] == refs[3] and refs[0] != refs[2]


def test_sequence_numbers_are_consecutive_and_never_repeat_inside_a_session(smsc, bound):
    for _ in range(5):
        bound.submit(SOURCE, DEST, "z" * 200)
    seqs = smsc.sequences
    assert seqs == sorted(set(seqs)) and len(seqs) == 10


def test_a_window_of_one_still_delivers_a_long_message_in_order(smsc):
    c = client(smsc, window=1)
    c.bind()
    done = c.submit(SOURCE, DEST, "q" * 500)
    assert [d.part for d in done] == [1, 2, 3, 4]
    c.close()


def test_the_window_caps_how_many_submits_are_unanswered_at_once(smsc):
    import threading
    c = client(smsc, window=2)
    c.bind()
    smsc.hold = True
    outcome: list = []
    worker = threading.Thread(target=lambda: outcome.append(c.submit(SOURCE, DEST, "h" * 700)), daemon=True)   # five segments
    worker.start()
    assert wait_for(lambda: len(smsc._held) == 2)
    time.sleep(0.3)                                  # the client must not send a third while two are unanswered
    assert len(smsc._held) == 2 and len(smsc.sequences) == 2
    smsc.release()                                   # answers the two; the client then sends more, which the stand-in holds again unless released
    smsc.hold = False
    worker.join(timeout=5)
    assert not worker.is_alive() and [s.part for s in outcome[0]] == [1, 2, 3, 4, 5]
    c.close()


def test_the_sequence_wraps_before_a_message_would_cross_the_top(smsc, bound):
    bound._sequence = smpp.SEQUENCE_MAX - 1
    bound.submit(SOURCE, DEST, "w" * 400)       # three segments
    assert smsc.sequences == [1, 2, 3]


def test_a_malformed_destination_is_refused_before_anything_is_sent(smsc, bound):
    before = len(smsc.sequences)
    with pytest.raises(ValueError):
        bound.submit(SOURCE, "09171234567", "hi")
    assert len(smsc.sequences) == before


def test_throttling_raises_throttled_and_the_message_is_not_marked_accepted(smsc, bound):
    smsc.throttle_next = 1
    with pytest.raises(smpp.Throttled) as err:
        bound.submit(SOURCE, DEST, "hello")
    assert err.value.status == smpp.ESME_RTHROTTLED and err.value.accepted == []
    assert smsc.received == []


def test_a_part_refused_after_others_were_accepted_names_the_accepted_ones_and_the_retry_sends_only_the_rest(smsc):
    c = client(smsc, window=8)
    c.bind()
    text = "m" * 700            # five segments
    smsc.refuse_parts = {2}
    with pytest.raises(smpp.Throttled) as err:
        c.submit(SOURCE, DEST, text)
    got = {s.part for s in err.value.accepted}
    assert 2 not in got and got            # the SMSC took some parts, and not part 2
    sar = c.last_sar_reference
    again = c.submit(SOURCE, DEST, text, sar_reference=sar, skip_parts=frozenset(got))
    assert {s.part for s in again} == set(range(1, 6)) - got
    parts_at_smsc = sorted(r.tlvs[smpp.TLV_SAR_SEGMENT_SEQNUM][0] for r in smsc.received)
    assert parts_at_smsc == [1, 2, 3, 4, 5]                      # every part exactly once, none doubled
    assert len({struct.unpack(">H", r.tlvs[smpp.TLV_SAR_MSG_REF_NUM])[0] for r in smsc.received}) == 1
    c.close()


def test_a_message_queue_full_status_is_also_a_back_off(smsc, bound):
    smsc.fail_status = smpp.ESME_RMSGQFUL
    with pytest.raises(smpp.Throttled):
        bound.submit(SOURCE, DEST, "hello")


def test_a_permanent_refusal_raises_submit_failed_not_throttled(smsc, bound):
    smsc.fail_status = smpp.ESME_RINVMSGLEN
    with pytest.raises(smpp.SubmitFailed) as err:
        bound.submit(SOURCE, DEST, "hello")
    assert err.value.status == smpp.ESME_RINVMSGLEN
    assert not isinstance(err.value, smpp.Throttled)


def test_no_answer_is_submit_unknown_not_a_retry_and_the_session_is_dropped(smsc):
    c = client(smsc, timeout=0.4)
    c.bind()
    smsc.silent = True
    with pytest.raises(smpp.SubmitUnknown) as err:
        c.submit(SOURCE, DEST, "hello")
    assert len(err.value.sequences) == 1
    assert len(smsc.sequences) == 1                 # sent once, never resent by the client
    assert not c.bound                              # the framing of the stream cannot be trusted, so the session is dropped


def test_a_connection_dropped_mid_submit_is_a_disconnect_not_a_hang(smsc, bound):
    smsc.drop_on_submit = True
    with pytest.raises(smpp.Disconnected):
        bound.submit(SOURCE, DEST, "hello")


# ---------------------------------------------------------------- things the SMSC sends

def test_a_delivery_receipt_is_parsed_acknowledged_and_matches_the_message_id(smsc, bound):
    done = bound.submit(SOURCE, DEST, "hello")
    events = bound.receive(timeout=1.0)
    receipts = [e for e in events if isinstance(e, smpp.Receipt)]
    assert len(receipts) == 1 and receipts[0].stat == "DELIVRD"
    assert smpp.same_message_id(receipts[0].message_id, done[0].message_id)


def test_a_failed_receipt_carries_its_stat(smsc, bound):
    smsc.receipt_stat = "UNDELIV"
    bound.submit(SOURCE, DEST, "hello")
    (receipt,) = bound.receive(timeout=1.0)
    assert receipt.stat == "UNDELIV" and receipt.delivered == 0


def test_a_receipt_with_a_zero_padded_id_still_matches(smsc, bound):
    smsc.pad_ids = True
    done = bound.submit(SOURCE, DEST, "hello")
    (receipt,) = bound.receive(timeout=1.0)
    assert receipt.message_id != done[0].message_id and smpp.same_message_id(receipt.message_id, done[0].message_id)


def test_an_inbound_text_is_an_inbound_event_not_a_receipt(smsc, bound):
    smsc.send_inbound(DEST, SOURCE, "STOP")
    (event,) = bound.receive(timeout=1.0)
    assert event == smpp.Inbound(DEST, SOURCE, "STOP")


def wait_for(predicate, seconds=3.0):
    """Poll in short steps for something another thread does (the stand-in reading our answer)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_the_smsc_enquire_link_is_answered(smsc, bound):
    smsc.send_enquire_link()
    assert bound.receive(timeout=1.0) == []
    assert wait_for(lambda: (smpp.ENQUIRE_LINK | smpp.RESPONSE_BIT, 777, 0) in smsc.acks)
    bound.enquire_link()                    # the session is still in step afterwards


def test_every_deliver_sm_is_acknowledged_with_its_own_sequence_number(smsc, bound):
    smsc.send_inbound(DEST, SOURCE, "hello")
    bound.receive(timeout=1.0)
    assert wait_for(lambda: len(smsc.acks) == 1)
    command, sequence, status = smsc.acks[0]
    assert command == smpp.DELIVER_SM | smpp.RESPONSE_BIT and sequence == 1 and status == smpp.ESME_ROK


def test_receive_returns_empty_when_nothing_is_waiting(smsc, bound):
    assert bound.receive(timeout=0.2) == []
    assert bound.bound


def test_keepalive_is_due_only_when_bound_and_idle_long_enough(smsc):
    now = [100.0]
    c = client(smsc, clock=lambda: now[0])
    assert not c.keepalive_due(30)
    c.bind()
    assert not c.keepalive_due(30)
    now[0] += 31
    assert c.keepalive_due(30)
    c.enquire_link()
    assert not c.keepalive_due(30)
    c.close()


def test_unbind_closes_the_session(smsc, bound):
    bound.unbind()
    assert not bound.bound


@pytest.mark.parametrize("seed", range(25))
def test_property_random_texts_arrive_whole_and_each_part_once(seed):
    rng = random.Random(seed)
    with StandInSmsc(system_id="outbound", password=PASSWORD) as smsc:
        c = client(smsc, window=rng.choice([1, 2, 3, 8]))
        c.bind()
        for _ in range(4):
            alphabet = rng.choice(["abc xyz", "ab{}€ ", "ab ’\U0001F600中"])
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 400)))
            start = len(smsc.received)
            done = c.submit(SOURCE, DEST, text)
            seg = segments.split(text)
            got = smsc.received[start:]
            assert len(done) == len(got) == seg.count
            decoded = [segments.decode_gsm7(r.short_message) if r.data_coding == 0 else r.short_message.decode("utf-16-be") for r in got]
            assert "".join(decoded) == text
        c.close()


@pytest.mark.parametrize("esm_class, data_coding, data, text", [
    (0x00, 0x03, "Sí, gracias".encode("latin-1"), "Sí, gracias"),
    (0x00, 0x00, "Sí".encode("latin-1"), "Sí"),  # said to be the default alphabet, and is not
    (0x40, 0x00, bytes([5, 0x00, 0x03, 0xAB, 2, 1]) + b"STOP", "STOP"),  # the numbering of a long text is not part of it
    (0x00, 0x08, "ok".encode("utf-16-be") + b"x", "ok\ufffd"),
])
def test_whatever_a_reply_holds_it_is_read_and_never_stops_the_send(esm_class, data_coding, data, text):
    assert smpp.inbound_text(smpp.SubmitRequest("+1", "+2", esm_class, 0, data_coding, data, {})) == text


def test_a_stop_carried_in_message_payload_is_read():
    """short_message is empty then, and the text read as nothing at all."""
    req = smpp.SubmitRequest("+1", "+2", 0, 0, 0, b"", {smpp.TLV_MESSAGE_PAYLOAD: smpp.segments.encode_gsm7("STOP")})
    assert smpp.inbound_text(req) == "STOP"


def delivered(source: str, s_ton: int, destination: str, d_ton: int) -> smpp.SubmitRequest:
    """A deliver_sm body whose numbers are marked the way the caller says, international or not."""
    body = (b"\x00" + bytes([s_ton, 1]) + source.encode("ascii") + b"\x00" + bytes([d_ton, 1]) + destination.encode("ascii") + b"\x00"
            + bytes([0, 0, 0]) + b"\x00\x00" + bytes([0, 0, 0, 0, 4]) + b"STOP")
    return smpp.parse_submit(body)


@pytest.mark.parametrize("ton", [0, 1, 2])
def test_a_number_is_read_whole_however_the_smsc_marks_it(ton):
    ours, theirs = "1" + "555" + "010" + "0199", "1" + "555" + "010" + "0001"
    got = delivered(theirs, ton, ours, ton)
    assert (got.source, got.destination) == ("+" + theirs, "+" + ours)


def test_a_us_number_written_without_its_country_code_gets_it_back():
    ours = "1" + "555" + "010" + "0199"
    # marked national, and marked unknown on a text to one of our US numbers
    assert delivered("5550100001", 2, ours, 1).source == "+15550100001"
    assert delivered("5550100001", 0, ours, 0).source == "+15550100001"


def test_a_short_code_and_a_sender_name_are_left_as_they_are():
    assert delivered("12345", 0, "15550100199", 0).source == "12345"
    assert delivered("72345678", 5, "15550100199", 1).source == "72345678"
    assert delivered("BANK", 5, "15550100199", 1).source == "BANK"


def gateway_after_a_quiet_minute(smsc, deaf: bool):
    """A gateway whose link has carried nothing for a minute, then one reading pass."""
    import asyncio

    pytest.importorskip("asyncpg")
    from app.smsgate import dispatch, service

    now = [100.0]
    link = client(smsc, clock=lambda: now[0], timeout=0.5)
    link.bind()
    provider = dispatch.SmppProvider("smsc", link, 0, 10.0, 10)
    gateway = service.Gateway(None, [provider])
    now[0] += 61
    if deaf:
        smsc.go_deaf()
    asyncio.run(gateway._listen(provider))
    return link


def test_a_quiet_link_is_pinged_and_kept(smsc):
    link = gateway_after_a_quiet_minute(smsc, deaf=False)
    assert (smsc.pings, smsc.binds, link.bound) == (1, 1, True)
    link.close()


def test_a_link_gone_dead_while_quiet_is_bound_again_before_anything_is_sent_on_it(smsc):
    link = gateway_after_a_quiet_minute(smsc, deaf=True)
    assert (smsc.binds, link.bound) == (2, True)
    assert [part.part for part in link.submit(SOURCE, DEST, "See you at ten.")] == [1]
    link.close()

