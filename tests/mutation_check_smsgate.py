# LIFESPAN: permanent (the repo's own mutation check for app/smsgate, run by hand)
"""Mutation control for app/smsgate: break each guard one at a time and prove the smsgate tests notice.

Like tests/mutation_check_sms.py it needs no database and no Docker, and each mutant names the test that must be among the failures, so a guard
cannot be "covered" by an unrelated test that happens to break.

THIS EDITS the files under app/smsgate IN PLACE and writes the original bytes back after every mutant. Run it in a COPY of the repository, never
in a tree a sync might commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check.

    python tests/mutation_check_smsgate.py --check-targets      only confirm every guard finds its text
    python tests/mutation_check_smsgate.py --match smpp,cap     only the guards whose name holds a word
    python tests/mutation_check_smsgate.py                      every guard
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "app" / "smsgate"
SUITE = ["tests/test_smsgate_segments.py", "tests/test_smsgate_smpp.py", "tests/test_smsgate_tendlc.py", "tests/test_smsgate_dispatch.py"]
BASELINE_TIMEOUT_SECONDS = 300
MUTANT_TIMEOUT_SECONDS = 240


def venv_python() -> Path:
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    candidate = ROOT.joinpath(".venv", *rel)
    return candidate if candidate.exists() else Path(sys.executable)


PY = venv_python()

# (name, file, old text, new text, test-name fragments of which at least one must fail, why it matters)
MUTATIONS = [
    # -- segments
    ("segments joined GSM 154", "segments.py", "SINGLE_GSM, JOINED_GSM = 160, 153", "SINGLE_GSM, JOINED_GSM = 160, 154", ["153", "property"], "153 septets per joined segment"),
    ("segments single GSM 161", "segments.py", "SINGLE_GSM, JOINED_GSM = 160, 153", "SINGLE_GSM, JOINED_GSM = 161, 153", ["160_gsm", "property"], "160 septets in one segment"),
    ("segments joined UCS2 68", "segments.py", "SINGLE_UCS2, JOINED_UCS2 = 70, 67", "SINGLE_UCS2, JOINED_UCS2 = 70, 68", ["ucs2", "property"], "67 units per joined UCS-2 segment"),
    ("segments extension costs one", "segments.py", "return 1 if ch in _BASIC_CODE else 2", "return 1", ["extension", "property"], "a brace costs two septets"),
    ("segments emoji costs one", "segments.py", "return 2 if ord(ch) > 0xFFFF else 1", "return 1", ["emoji", "ucs2", "property"], "an emoji is two UTF-16 units"),
    ("segments single boundary off by one", "segments.py", "if units <= single:", "if units < single:", ["160_gsm", "emoji", "property"], "exactly 160 is one segment"),
    ("segments empty text allowed", "segments.py", 'if not isinstance(text, str) or text == "":', "if not isinstance(text, str):", ["empty_or_non_string"], "a tenant is never billed for no text"),
    # -- smpp codec
    ("smpp length check removed", "smpp.py", "if length < HEADER.size or length > MAX_PDU_BYTES:", "if False:", ["length_outside"], "a bad length must not allocate memory"),
    ("smpp length upper bound off", "smpp.py", "length > MAX_PDU_BYTES:", "length > MAX_PDU_BYTES * 100:", ["length_outside"], "the upper bound"),
    ("smpp sequence range unchecked", "smpp.py", "if not 1 <= sequence <= SEQUENCE_MAX:", "if False:", ["sequence_number_outside"], "a sequence is 1 to 0x7FFFFFFF"),
    ("smpp c-string limit removed", "smpp.py", "if len(raw) + 1 > max_bytes:", "if False:", ["c_string_over"], "the spec fixes each field's size"),
    ("smpp c-string NUL allowed", "smpp.py", 'if b"\\x00" in raw:', "if False:", ["c_string_over"], "a NUL would end the field early"),
    ("smpp short message limit removed", "smpp.py", "if len(short_message) > MAX_SHORT_MESSAGE:", "if False:", ["254_octets"], "sm_length is one byte"),
    ("smpp any address accepted", "smpp.py", "    raise ValueError(\"%s %r is neither an E.164", "    return 0, 0, value\n    raise ValueError(\"%s %r is neither an E.164", ["addresses_are_typed", "malformed_destination"], "a bad number must not reach the SMSC"),
    ("smpp alphanumeric destination allowed", "smpp.py", 'if field_name == "source_addr" and _ALPHA_SENDER', "if _ALPHA_SENDER", ["addresses_are_typed"], "a destination is always a number"),
    ("smpp tlv overrun accepted", "smpp.py", "if i + length > len(data):", "if False:", ["tlv_cut_short"], "a TLV value cannot run past the PDU"),
    ("smpp message ids compared exactly", "smpp.py", "return a.lstrip(\"0\").lower() == b.lstrip(\"0\").lower()", "return a == b", ["message_ids_match", "zero_padded"], "receipts pad ids differently"),
    ("smpp message ids trailing zeros dropped", "smpp.py", "return a.lstrip(\"0\").lower() == b.lstrip(\"0\").lower()", "return a.strip(\"0\").lower() == b.strip(\"0\").lower()", ["message_ids_match"], "only leading padding is dropped"),
    ("smpp receipt not required to be one", "smpp.py", "    if m is None:\n        raise ProtocolError(\"the short_message is not a delivery receipt\")", "    if m is None:\n        return Receipt('', 0, 0, '', '', 'UNKNOWN', '', '')", ["not_one_is_refused", "receipt_parses"], "a chat text must not become a receipt"),
    # -- smpp client
    ("smpp bind status ignored", "smpp.py", "if answer.command_id == GENERIC_NACK or answer.status != ESME_ROK:", "if False:", ["wrong_password", "wrong_system_id"], "a refused bind must not look bound"),
    ("smpp bind failure keeps the socket", "smpp.py", "            self.close()\n            raise BindFailed(answer.status)", "            raise BindFailed(answer.status)", ["wrong_password"], "a failed bind leaves nothing open"),
    ("smpp submit before bind allowed", "smpp.py", 'if not self.bound:\n            raise SmppError("not bound")', "if False:\n            raise SmppError(\"not bound\")", ["before_binding"], "an unbound submit is a bug in the caller"),
    ("smpp throttled raised as failed", "smpp.py", "if refusal in BACK_OFF_STATUSES:", "if False:", ["throttling_raises", "queue_full", "part_refused"], "throttling is not a bad message"),
    ("smpp queue-full not a back off", "smpp.py", "BACK_OFF_STATUSES = frozenset({ESME_RTHROTTLED, ESME_RMSGQFUL})", "BACK_OFF_STATUSES = frozenset({ESME_RTHROTTLED})", ["queue_full"], "queue full means slow down"),
    ("smpp permanent refusal treated as back off", "smpp.py", "BACK_OFF_STATUSES = frozenset({ESME_RTHROTTLED, ESME_RMSGQFUL})", "BACK_OFF_STATUSES = frozenset({ESME_RTHROTTLED, ESME_RMSGQFUL, ESME_RINVMSGLEN})", ["permanent_refusal"], "a bad message must not be retried forever"),
    ("smpp accepted parts not reported", "smpp.py", "                raise Throttled(refusal, accepted)", "                raise Throttled(refusal, [])", ["part_refused"], "the caller must not resend parts the SMSC took"),
    ("smpp resume resends everything", "smpp.py", "        if n in skip_parts:\n            continue", "        if False:\n            continue", ["part_refused", "continued_not_repeated"], "a retry continues the message"),
    ("smpp part numbering by position", "smpp.py", "part = remaining[seq - first]", "part = seq - first + 1", ["part_refused"], "a resumed part keeps its own number"),
    ("smpp sar total wrong", "smpp.py", "tlv(TLV_SAR_TOTAL_SEGMENTS, bytes([total]))", "tlv(TLV_SAR_TOTAL_SEGMENTS, bytes([1]))", ["sar_tlvs"], "the SMSC joins the parts by their totals"),
    ("smpp sar sequence wrong", "smpp.py", "tlv(TLV_SAR_SEGMENT_SEQNUM, bytes([n]))", "tlv(TLV_SAR_SEGMENT_SEQNUM, bytes([1]))", ["sar_tlvs"], "parts must be numbered"),
    ("smpp sar reference reused", "smpp.py", "            self._sar = (self._sar + 1) & 0xFFFF\n            sar_reference = self._sar", "            sar_reference = self._sar", ["different_sar_references"], "two messages must not join"),
    ("smpp sequence not wrapped", "smpp.py", "if self._sequence + to_send > SEQUENCE_MAX:", "if False:", ["sequence_wraps"], "a message must not straddle the top"),
    ("smpp window ignored", "smpp.py", "while len(outstanding) >= self.window:", "while len(outstanding) > 10**9:", ["window_caps"], "an SMSC drops what it cannot hold"),
    ("smpp timeout keeps the session", "smpp.py", "        except TimeoutError:\n            # Half a PDU may have been read, so the framing of the stream is lost. The session is dropped and the caller rebinds.\n            self.close()\n            raise", "        except TimeoutError:\n            raise", ["no_answer_is_submit_unknown"], "a half-read PDU corrupts the stream"),
    ("smpp unknown outcome retried inside the client", "smpp.py", "            raise SubmitUnknown(unanswered, accepted) from exc", "            raise SubmitFailed(smpp_status_unknown(), accepted) from exc", ["no_answer_is_submit_unknown"], "a blind resend texts twice"),
    ("smpp deliver_sm not acknowledged", "smpp.py", "            self._send(encode(DELIVER_SM | RESPONSE_BIT, pdu.sequence, b\"\\x00\", ESME_ROK))", "            pass", ["acknowledged_with_its_own_sequence"], "an unacknowledged deliver_sm is redelivered"),
    ("smpp number marked unknown taken bare", "smpp.py", "    if ton not in (0, 1, 2) or not digits.isdigit()", "    if ton != 1 or not digits.isdigit()",
     ["however_the_smsc_marks_it", "without_its_country_code"], "a STOP from a number marked unknown matches nobody"),
    ("quiet link not pinged", "service.py", "            if client.keepalive_due(KEEPALIVE_SECONDS):", "            if False:",
     ["quiet_link_is_pinged", "gone_dead_while_quiet"], "the next text after a quiet spell is lost and charged"),
    ("smpp enquire_link not answered", "smpp.py", "            self._send(encode(ENQUIRE_LINK | RESPONSE_BIT, pdu.sequence))\n        elif pdu.command_id == UNBIND:", "            pass\n        elif pdu.command_id == UNBIND:", ["enquire_link_is_answered"], "an SMSC drops a silent peer"),
    ("smpp receipt taken for an inbound text", "smpp.py", "if req.esm_class & 0x3C == ESM_CLASS_DELIVERY_RECEIPT:", "if False:", ["receipt_is_parsed", "failed_receipt", "zero_padded"], "receipts are not customer texts"),
    ("smpp password in repr", "smpp.py", 'return "SmppClient(%s:%s system_id=%r bound=%s)" % (self.host, self.port, self.system_id, self.bound)', 'return "SmppClient(%s:%s %r %r)" % (self.host, self.port, self.system_id, self._password)', ["wrong_password"], "a repr lands in tracebacks"),
    ("smpp keepalive ignores idle time", "smpp.py", "return self.bound and self._clock() - self.last_activity >= interval", "return self.bound", ["keepalive_is_due"], "ping only when idle"),
    # -- tendlc
    ("10dlc opt-out ignored", "tendlc.py", "if self.stopped(tenant_id, from_number, to_number):", "if False:", ["stop_reply", "every_number", "property"], "STOP must stop"),
    ("10dlc a stop only on the number it was sent to", "tendlc.py", "return any((tenant_id, n, to_number) in self.opt_outs for n, linked in self.numbers.items() if linked == owner)", "return (tenant_id, from_number, to_number) in self.opt_outs", ["every_number"], "STOP holds for the campaign"),
    ("10dlc opt-in not required", "tendlc.py", "if (tenant_id, campaign.campaign_id, to_number) not in self.opt_ins:", "if False:", ["no_recorded_opt_in", "property"], "consent is recorded or there is no send"),
    ("10dlc quiet hours end inclusive", "tendlc.py", "if not QUIET_START_HOUR <= local.hour < QUIET_END_HOUR:", "if not QUIET_START_HOUR <= local.hour <= QUIET_END_HOUR:", ["recipients_own_clock"], "9 p.m. is already too late"),
    ("10dlc quiet hours start late", "tendlc.py", "if not QUIET_START_HOUR <= local.hour < QUIET_END_HOUR:", "if not QUIET_START_HOUR + 1 <= local.hour < QUIET_END_HOUR:", ["recipients_own_clock"], "8 a.m. is the first allowed hour"),
    ("10dlc quiet hours use the server clock", "tendlc.py", "local = now.astimezone(ZoneInfo(recipient_tz))", "local = now", ["recipients_own_clock"], "the recipient's own time zone"),
    ("10dlc non-marketing under quiet hours", "tendlc.py", "        if campaign.marketing:\n            if recipient_tz is None:", "        if True:\n            if recipient_tz is None:", ["recipients_own_clock"], "only marketing is held to calling hours"),
    ("10dlc number ownership unchecked", "tendlc.py", "        if owner is None or owner[0] != tenant_id:\n            return Decision(False, \"number_not_owned\")", "        if owner is None:\n            return Decision(False, \"number_not_owned\")", ["belongs_to_another_tenant", "property"], "no tenant sends through another's number"),
    ("10dlc registration not required", "tendlc.py", "if us_destination and (campaign.status is not Status.APPROVED or brand.status is not Status.VERIFIED):", "if False:", ["pending_campaign"], "unregistered traffic is filtered and surcharged"),
    ("10dlc registration required outside the US", "tendlc.py", 'us_destination = to_number.startswith("+1")', "us_destination = True", ["other_countries"], "10DLC governs US destinations"),
    ("10dlc daily cap off by one", "tendlc.py", "+ needed > cap:", "+ needed >= cap:", ["sole_proprietor_daily_cap"], "the cap itself is allowed"),
    ("10dlc daily cap never applied", "tendlc.py", "if us_destination and cap is not None:", "if False:", ["sole_proprietor_daily_cap", "standard_brand_has_no_local_cap"], "the vendor's cap"),
    ("10dlc segments not counted", "tendlc.py", "self.used[key] = self.used.get(key, 0) + n_segments", "self.used[key] = self.used.get(key, 0) + 1", ["sole_proprietor_daily_cap"], "the cap is in segments"),
    ("10dlc day not reset", "tendlc.py", 'day = now.astimezone(timezone.utc).date().isoformat()\n            if self.used.get', 'day = "x"\n            if self.used.get', ["sole_proprietor_daily_cap"], "each day starts at zero"),
    ("10dlc keyword matched inside a sentence", "tendlc.py", "word = said(text)", "word = said(text).split(\" \")[0]", ["keyword_is_the_whole_message"], "carriers read the whole message"),
    ("10dlc inbound opt-out across tenants", "tendlc.py", "        owner = self.numbers.get(sending_number)\n        if owner is None or owner[0] != tenant_id:\n            return None", "        owner = self.numbers.get(sending_number)\n        if owner is None:\n            return None", ["for_one_tenant_only", "property"], "another tenant cannot opt anyone out"),
    ("10dlc campaign limit off by one", "tendlc.py", "if have >= limit:", "if have > limit:", ["sole_proprietor_has_one_campaign"], "one campaign for a sole proprietor"),
    ("10dlc tax id limit off by one", "tendlc.py", "if len(same) >= BRANDS_PER_TAX_ID:", "if len(same) > BRANDS_PER_TAX_ID:", ["one_tax_id"], "five brands per tax id"),
    ("10dlc campaign without replies allowed", "tendlc.py", "if not campaign.opt_out_reply.strip() or not campaign.help_reply.strip():", "if False:", ["opt_out_and_help"], "a campaign needs its replies"),
    ("10dlc number linked twice", "tendlc.py", "if e164 in self.numbers:", "if False:", ["links_to_one_campaign"], "one number, one campaign"),
    ("10dlc record_sent for a foreign number", "tendlc.py", "        if owner[0] != tenant_id:\n            raise ComplianceError(\"number not owned by this tenant\")", "        if False:\n            raise ComplianceError(\"number not owned by this tenant\")", ["recording_a_send"], "a send is recorded on its own tenant"),
    # -- dispatch
    ("dispatch key accepted twice", "dispatch.py", "if message.key in self.messages:", "if False:", ["same_key", "property"], "a replayed request sends once"),
    ("dispatch dearest provider first", "dispatch.py", "key=lambda s: (s.provider.cost_per_segment_minor, s.provider.name))", "key=lambda s: (-s.provider.cost_per_segment_minor, s.provider.name))", ["cheapest_provider", "cost_is_per_segment"], "least cost routing"),
    ("dispatch cost not per segment", "dispatch.py", "msg.cost_minor = n * slot.provider.cost_per_segment_minor", "msg.cost_minor = slot.provider.cost_per_segment_minor", ["cost_is_per_segment", "cheapest_provider"], "a joined message costs per part"),
    ("dispatch throttle does not pause", "dispatch.py", "slot.paused_until = now + (result.retry_after or self.default_pause)", "slot.paused_until = 0.0", ["throttled_provider_is_paused"], "honour the SMSC's back off"),
    ("dispatch throttle uses an attempt", "dispatch.py", "            if result.kind == \"throttled\":\n                slot.paused_until = now + (result.retry_after or self.default_pause)\n                continue", "            if result.kind == \"throttled\":\n                slot.paused_until = now + (result.retry_after or self.default_pause)\n                msg.attempts += 1\n                continue", ["throttled_provider_is_paused"], "a throttle is not the message's fault"),
    ("dispatch permanent refusal retried", "dispatch.py", "if result.kind == \"permanent\":", "if False:", ["permanent_refusal"], "never retry a bad message"),
    ("dispatch unknown outcome retried", "dispatch.py", "if result.kind == \"unknown\":", "if False:", ["unknown_outcome"], "never blind-resend"),
    ("dispatch breaker never opens", "dispatch.py", "if slot.failures >= self.breaker_threshold:", "if False:", ["breaker_opens"], "stop hammering a dead provider"),
    ("dispatch backoff flat", "dispatch.py", "self.base_backoff * 2 ** (msg.attempts - 1)", "self.base_backoff", ["backoff_doubles"], "exponential backoff"),
    ("dispatch backoff uncapped", "dispatch.py", "delay = min(self.max_backoff, self.base_backoff * 2 ** (msg.attempts - 1))", "delay = self.base_backoff * 2 ** (msg.attempts - 1)", ["backoff_doubles"], "the delay stops growing"),
    ("dispatch attempts not counted", "dispatch.py", "            msg.attempts += 1\n            msg.detail = result.detail", "            msg.detail = result.detail", ["max_attempts", "temporary_failure_retries", "property"], "retries end"),
    ("dispatch attempt limit off by one", "dispatch.py", "if msg.attempts >= self.max_attempts:", "if msg.attempts > self.max_attempts:", ["max_attempts", "property"], "retries end at the limit"),
    ("dispatch bucket burst uncapped", "dispatch.py", "return self._tokens >= min(n, self.burst)", "return self._tokens >= n", ["more_segments_than_the_burst"], "a big message must still go"),
    ("dispatch bucket refill uncapped", "dispatch.py", "self._tokens = min(float(self.burst), self._tokens + (now - self._stamp) * self.rate)", "self._tokens = self._tokens + (now - self._stamp) * self.rate", ["token_bucket", "property"], "a long idle must not allow a flood"),
    ("dispatch bucket never spent", "dispatch.py", "        self._tokens -= min(n, self.burst)", "        pass", ["token_bucket", "property"], "the rate limit"),
    ("dispatch joined message delivered on first receipt", "dispatch.py", "if len(msg.delivered_ids) == len(msg.part_ids):", "if len(msg.delivered_ids) >= 1:", ["every_segment", "twice_does_not"], "all segments or not delivered"),
    ("dispatch repeated receipt counted", "dispatch.py", "msg.delivered_ids.add(matched)", "msg.delivered_ids.add(receipt.message_id + str(len(msg.delivered_ids)))", ["twice_does_not"], "a repeat changes nothing"),
    ("dispatch failed receipt ignored", "dispatch.py", "elif receipt.stat in smpp.FINAL_STATS:", "elif False:", ["every_segment"], "a failed segment fails the message"),
    ("dispatch zero padding not normalised", "dispatch.py", "return message_id.lstrip(\"0\").lower()", "return message_id", ["zero_padding"], "receipts pad ids"),
    ("dispatch receipt ignores the provider", "dispatch.py", "key = self._by_provider_id.get((provider, _norm(receipt.message_id)))", "key = next((k for (p, i), k in self._by_provider_id.items() if i == _norm(receipt.message_id)), None)", ["across_providers"], "ids repeat across providers"),
    ("dispatch finished message receipt overwritten", "dispatch.py", 'if matched is None or msg.state in ("delivered", "undelivered"):', "if matched is None:", ["receipt_marks_a_one_segment"], "a final state is final"),
    ("dispatch resume forgets accepted parts", "dispatch.py", "skip_parts=frozenset(s.part for s in done))", "skip_parts=frozenset())", ["continued_not_repeated"], "a throttled joined message continues"),
    ("dispatch resume forgets the sar reference", "dispatch.py", "self._progress[key] = (self.client.last_sar_reference, done + new)", "self._progress[key] = (None, done + new)", ["continued_not_repeated"], "one joined message, one reference"),
    ("dispatch partial accept lost on throttle", "dispatch.py", "        except smpp.Throttled as exc:\n            self._remember(message.key, done, exc.accepted)", "        except smpp.Throttled as exc:", ["continued_not_repeated"], "the accepted parts are remembered"),
    ("dispatch unknown reported as temporary", "dispatch.py", '            return Result("unknown", detail=str(exc))', '            return Result("temporary", detail=str(exc))', ["silent_smsc"], "no answer is not a retry"),
]


def run_suite(timeout: int = MUTANT_TIMEOUT_SECONDS):
    """Returns (all_green, failed test names), or (None, []) when the run hung."""
    for stale in PKG.glob("__pycache__/*.pyc"):
        stale.unlink(missing_ok=True)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        r = subprocess.run([str(PY), "-B", "-m", "pytest", *SUITE, "-q", "--tb=no", "-rf", "-p", "no:cacheprovider", "-x"],
                           cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return None, []
    failed = [line.split(" ", 1)[1] for line in r.stdout.splitlines() if line.startswith("FAILED ")]
    return r.returncode == 0, failed


def run_suite_full(timeout: int = BASELINE_TIMEOUT_SECONDS):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    r = subprocess.run([str(PY), "-B", "-m", "pytest", *SUITE, "-q", "--tb=no", "-rf", "-p", "no:cacheprovider"],
                       cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    return r.returncode == 0


def missing_targets() -> list[str]:
    problems = []
    for name, fname, old, new, *_ in MUTATIONS:
        text = (PKG / fname).read_text(encoding="utf-8").replace("\r\n", "\n")
        if text.count(old) != 1:
            problems.append(f"{name}: its target text appears {text.count(old)} times in {fname}, it must appear once")
        elif old == new:
            problems.append(f"{name}: the mutation changes nothing")
    return problems


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--check-targets", action="store_true", help="only check that every guard finds its target text, edit nothing")
    parser.add_argument("--match", help="comma separated words; only guards whose name holds one run")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    problems = missing_targets()
    if problems:
        print("update this file before mutating:\n  " + "\n  ".join(problems))
        return 1
    if args.check_targets:
        print(f"all {len(MUTATIONS)} guards find their target")
        return 0
    match = args.match.split(",") if args.match else None
    originals = {f: (PKG / f).read_bytes() for f in {m[1] for m in MUTATIONS}}

    def _terminate(signum, frame):
        raise SystemExit(128 + signum)

    try:
        signal.signal(signal.SIGTERM, _terminate)
    except ValueError:
        pass

    killed = survived = wrong_test = 0
    try:
        if not run_suite_full():
            print("baseline suite is RED or hung, fix that before mutating")
            return 1
        print("baseline: green")
        ran = 0
        for name, fname, old, new, expected, why in MUTATIONS:
            if match and not any(word in name for word in match):
                continue
            ran += 1
            target = PKG / fname
            original = originals[fname]
            crlf = b"\r\n" in original
            text = original.decode("utf-8").replace("\r\n", "\n")
            mutated = text.replace(old, new, 1)
            assert mutated != text, f"{name}: the mutation changed nothing"
            if crlf:
                mutated = mutated.replace("\n", "\r\n")
            try:
                target.write_bytes(mutated.encode("utf-8"))
                green, failed = run_suite()
            finally:
                target.write_bytes(original)
            if green is None:
                print(f"[ok]   {name}: suite HUNG, so the guard also stops an endless loop")
                killed += 1
            elif green:
                print(f"[FAIL] {name}: suite stayed GREEN, so nothing tests that {why}")
                survived += 1
            else:
                # -x stops at the first failure, so a mutant is also rerun without it when the first failure is not the expected test
                hit = any(frag in test for test in failed for frag in expected)
                if not hit:
                    try:
                        target.write_bytes(mutated.encode("utf-8"))
                        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
                        r = subprocess.run([str(PY), "-B", "-m", "pytest", *SUITE, "-q", "--tb=no", "-rf", "-p", "no:cacheprovider"], cwd=ROOT,
                                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=BASELINE_TIMEOUT_SECONDS, env=env)
                        failed = [line.split(" ", 1)[1] for line in r.stdout.splitlines() if line.startswith("FAILED ")]
                    finally:
                        target.write_bytes(original)
                    hit = any(frag in test for test in failed for frag in expected)
                if hit:
                    print(f"[ok]   {name}: failed, including the expected test")
                    killed += 1
                else:
                    print(f"[FAIL] {name}: the suite went red but not in {expected}; failed: {failed[:4]}")
                    wrong_test += 1
        print()
        if not run_suite_full():
            print("suite is RED or hung after restoring, a mutation leaked")
            return 1
        print("source restored, suite green again")
        print(f"mutants run {ran}: killed {killed}, survived {survived}, killed by the wrong test {wrong_test}")
        bad = survived + wrong_test
        print(f"mutation control: {'PASS' if bad == 0 else str(bad) + ' UNTESTED GUARD(S)'}")
        return 1 if bad else 0
    finally:
        for fname, original in originals.items():
            target = PKG / fname
            if target.read_bytes() != original:
                target.write_bytes(original)


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
