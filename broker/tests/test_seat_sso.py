"""VECTOR's seat signs in with no password (broker/seat_sso.py;
docs/agent-seat-sso.md): what the lab signs, for whom, toward which Google
profile, and how the desk's grant asks for it.

The signed response is checked the way Google checks it: both signatures with
the certificate alone (signxml's verifier, and xmlsec1 when it is installed),
the subject, the audience, the recipient and the times. Nothing is signed
without the profile an owner recorded, and only deskd's seat key asks."""

from __future__ import annotations

import base64
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker  # noqa: E402
import seat_sso as S  # noqa: E402
from credentials import CredentialBook  # noqa: E402

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

NOW = 1_796_800_000.0
SEAT = "ghost@northwind.example"
PROFILE = "https://accounts.google.com/samlrp/metadata?rpid=03abc"
ACS = "https://accounts.google.com/samlrp/acs?rpid=03abc"


def pair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test agent seats sign-in")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(7)
            .not_valid_before(datetime.datetime(2026, 1, 1)).not_valid_after(datetime.datetime(2036, 1, 1)).sign(key, hashes.SHA256()))
    return (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
            cert.public_bytes(serialization.Encoding.PEM))


KEY, CERT = pair()


def authn_request(acs=ACS, issuer=PROFILE, request_id="id_7f3a", when=NOW, subject=""):
    who = f'<saml:Subject><saml:NameID>{subject}</saml:NameID></saml:Subject>' if subject else ""
    instant = datetime.datetime.fromtimestamp(when, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (f'<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" '
            f'ID="{request_id}" Version="2.0" IssueInstant="{instant}" AssertionConsumerServiceURL="{acs}" '
            f'ProtocolBinding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"><saml:Issuer>{issuer}</saml:Issuer>{who}'
            f'<samlp:NameIDPolicy AllowCreate="true" Format="urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified"/></samlp:AuthnRequest>')


def redirect(xml: str, business="northwind", relay="https://accounts.google.com/CheckCookie?continue=x", base=S.SIGN_IN_BASE, **more) -> str:
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    raw = packer.compress(xml.encode()) + packer.flush()
    return f"{base}/{business}/sso?" + urllib.parse.urlencode({"SAMLRequest": base64.b64encode(raw).decode(), "RelayState": relay, **more})


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.put("northwind", KEY, CERT)
        self.record("northwind")
        self.now = NOW
        self.book = CredentialBook(lambda: self.now)
        self.ids = iter(f"id_{n:04d}" for n in range(10000))
        self.sso = S.SeatSso(self.dir, seats={"northwind": SEAT, "bromigos": "agent@bromigos.example"}.get,
                             domains={"northwind": ("northwind.example",), "bromigos": ("bromigos.example",)}.get,
                             clock=lambda: self.now, book=self.book)

    def put(self, business, key, cert):
        os.makedirs(os.path.join(self.dir, business), exist_ok=True)
        for name, value in ((S.KEY_FILE, key), (S.CERT_FILE, cert)):
            with open(os.path.join(self.dir, business, name), "wb") as handle:
                handle.write(value)

    def record(self, business, seat=SEAT, sp_entity_id=PROFILE, acs=ACS, raw=None):
        os.makedirs(os.path.join(self.dir, business), exist_ok=True)
        with open(os.path.join(self.dir, business, S.PROFILE_FILE), "w", encoding="utf-8") as handle:
            handle.write(raw if raw is not None else json.dumps({"seat": seat, "sp_entity_id": sp_entity_id, "acs": acs}))

    def request(self, **more):
        return redirect(authn_request(request_id=next(self.ids), when=self.now, **more))

    def refused(self, url, business="northwind"):
        with self.assertRaises(S.Refused) as caught:
            self.sso.mint(business, url)
        return caught.exception.reason


class Signs(Base):
    def test_the_seat_signed_in_as_google_checks_it(self):
        from lxml import etree
        from signxml import XMLVerifier
        out = self.sso.mint("northwind", redirect(authn_request()))
        self.assertEqual((out["seat"], out["acs"], out["relay_state"]), (SEAT, ACS, "https://accounts.google.com/CheckCookie?continue=x"))
        xml = base64.b64decode(out["saml_response"])
        root = etree.fromstring(xml)
        ns = {"p": S.NS_P, "a": S.NS_A, "ds": S.NS_DS}
        # The Response's signature, by the certificate alone.
        XMLVerifier().verify(xml, x509_cert=CERT.decode(), expect_references=1)
        # And the Assertion's own.
        assertion = root.find("a:Assertion", ns)
        XMLVerifier().verify(etree.tostring(assertion), x509_cert=CERT.decode())
        self.assertEqual((root.get("Destination"), root.get("InResponseTo")), (ACS, "id_7f3a"))
        self.assertEqual(root.find("p:Status/p:StatusCode", ns).get("Value"), S.SUCCESS)
        self.assertEqual(root.findtext("a:Issuer", namespaces=ns), "https://seat-sso.bromigos.org/northwind")
        name = assertion.find("a:Subject/a:NameID", ns)
        self.assertEqual((name.text, name.get("Format")), (SEAT, S.EMAIL_FORMAT))
        data = assertion.find("a:Subject/a:SubjectConfirmation/a:SubjectConfirmationData", ns)
        self.assertEqual((data.get("Recipient"), data.get("InResponseTo")), (ACS, "id_7f3a"))
        self.assertEqual(assertion.findtext("a:Conditions/a:AudienceRestriction/a:Audience", namespaces=ns), PROFILE)
        self.assertIsNotNone(assertion.find("a:Conditions/a:OneTimeUse", ns), "each assertion is used once")
        until = datetime.datetime.fromisoformat(data.get("NotOnOrAfter").replace("Z", "+00:00")).timestamp()
        self.assertEqual(until - NOW, S.ASSERTION_SECONDS)
        # Each signature sits right after its element's Issuer (SAML's schema order).
        self.assertEqual([c.tag for c in root][:3], [f"{{{S.NS_A}}}Issuer", f"{{{S.NS_DS}}}Signature", f"{{{S.NS_P}}}Status"])
        self.assertEqual([c.tag for c in assertion][:3], [f"{{{S.NS_A}}}Issuer", f"{{{S.NS_DS}}}Signature", f"{{{S.NS_A}}}Subject"])
        # Nothing of the key in what goes out.
        self.assertNotIn(b"PRIVATE", xml)
        self.assertIsNotNone(self.book.held("northwind", "seat_sso")["last_ok"])

    @unittest.skipUnless(shutil.which("xmlsec1"), "xmlsec1 not installed")
    def test_xmlsec1_takes_it_too(self):
        out = self.sso.mint("northwind", redirect(authn_request()))
        with open(os.path.join(self.dir, "r.xml"), "wb") as handle:
            handle.write(base64.b64decode(out["saml_response"]))
        with open(os.path.join(self.dir, "c.pem"), "wb") as handle:
            handle.write(CERT)
        done = subprocess.run(["xmlsec1", "--verify", "--trusted-pem", os.path.join(self.dir, "c.pem"),
                               "--id-attr:ID", "urn:oasis:names:tc:SAML:2.0:protocol:Response",
                               "--id-attr:ID", "urn:oasis:names:tc:SAML:2.0:assertion:Assertion", os.path.join(self.dir, "r.xml")],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_google_shows_two_shapes_of_a_profile_and_both_are_taken(self):
        other, entity = "https://accounts.google.com/samlrp/0abc123/acs", "https://accounts.google.com/samlrp/0abc123"
        self.record("northwind", sp_entity_id=entity, acs=other)
        out = self.sso.mint("northwind", self.request(acs=other, issuer=entity))
        self.assertEqual(out["acs"], other)

    def test_a_new_key_counts_at_once(self):
        self.sso.mint("northwind", self.request())
        key, cert = pair()
        self.put("northwind", key, cert)
        from signxml import XMLVerifier
        xml = base64.b64decode(self.sso.mint("northwind", self.request())["saml_response"])
        XMLVerifier().verify(xml, x509_cert=cert.decode(), expect_references=1)

    def test_info_says_whether_and_as_whom_never_the_key(self):
        info = self.sso.info("northwind")
        self.assertEqual((info["seat"], info["sso"], info["sign_in_url"], info["entity_id"]),
                         (SEAT, True, "https://seat-sso.bromigos.org/northwind/sso", "https://seat-sso.bromigos.org/northwind"))
        self.assertEqual(info["certificate_sha256"], x509.load_pem_x509_certificate(CERT).fingerprint(hashes.SHA256()).hex())
        self.assertNotIn("PRIVATE", json.dumps(info))
        self.assertEqual((self.sso.info("bromigos")["sso"], self.sso.info("bromigos")["why"]), (False, "no_key"))
        self.assertEqual(self.sso.info("example")["why"], "no_seat")


class Refuses(Base):
    def test_never_the_legacy_domain_wide_profile(self):
        """Google takes an assertion at the legacy ACS for any user of the
        domain, super admins included: the lab never signs one."""
        for acs, issuer in (("https://accounts.google.com/a/northwind.example/acs", "google.com"),
                            ("https://www.google.com/a/northwind.example/acs", "google.com/a/northwind.example"),
                            (ACS, "google.com"), ("https://accounts.google.com/a/northwind.example/acs", PROFILE),
                            ("https://accounts.google.com/samlrp/../a/northwind.example/acs", PROFILE),
                            ("https://accounts.google.com/samlrp/x/../../a/northwind.example/acs", PROFILE)):
            self.assertEqual(self.refused(self.request(acs=acs, issuer=issuer)), "legacy_profile", (acs, issuer))

    def test_only_googles_exact_profile_shapes(self):
        for acs in ("https://evil.example/acs", "http://accounts.google.com/samlrp/acs?rpid=1", "https://accounts.google.com.evil.example/samlrp/x",
                    "https://accounts.google.com/samlrp/acs?rpid=03abc&next=https://evil.example", "https://accounts.google.com/samlrp/../acs",
                    "https://accounts.google.com/samlrp/./03abc/acs", "https://accounts.google.com/samlrp/03abc/acs?x=1",
                    "https://accounts.google.com/samlrp/x/y/acs"):
            self.assertEqual(self.refused(self.request(acs=acs.replace("&", "&amp;"))), "not_google", acs)
        self.put("bromigos", KEY, CERT)
        self.record("bromigos", seat="agent@bromigos.example")
        self.assertEqual(self.refused(self.request(), business="bromigos"), "not_this_business")
        self.assertEqual(self.refused(redirect(authn_request(), base="https://seat-sso.evil.example")), "not_this_business")

    def test_nothing_without_the_owners_recorded_profile_and_only_it(self):
        os.remove(os.path.join(self.dir, "northwind", S.PROFILE_FILE))
        self.assertEqual(self.refused(self.request()), "no_profile_recorded")
        info = self.sso.info("northwind")
        self.assertEqual((info["sso"], info["why"]), (False, "no_profile_recorded"))
        self.assertEqual(info["certificate_sha256"], x509.load_pem_x509_certificate(CERT).fingerprint(hashes.SHA256()).hex(),
                         "the owner's command checks it before recording the profile")
        other_entity, other_acs = "https://accounts.google.com/samlrp/metadata?rpid=03zzz", "https://accounts.google.com/samlrp/acs?rpid=03zzz"
        self.record("northwind")
        # Another real-looking profile (an outsider's Workspace) is not the recorded one.
        self.assertEqual(self.refused(self.request(acs=other_acs, issuer=other_entity)), "not_the_profile")
        self.assertEqual(self.refused(self.request(acs=other_acs)), "not_the_profile")
        self.assertEqual(self.refused(self.request(issuer=other_entity)), "not_the_profile")
        for bad in ({"seat": SEAT, "sp_entity_id": PROFILE, "acs": other_acs},      # two profiles' ids
                    {"seat": SEAT, "sp_entity_id": PROFILE, "acs": "https://accounts.google.com/a/northwind.example/acs"},
                    {"seat": SEAT, "sp_entity_id": PROFILE}, {"seat": "x", "sp_entity_id": PROFILE, "acs": ACS}):
            self.record("northwind", raw=json.dumps(bad))
            self.assertEqual(self.refused(self.request()), "no_profile_recorded", bad)

    def test_the_seat_must_be_the_recorded_one_on_the_companys_domain(self):
        self.record("northwind", seat="founder@northwind.example")
        self.assertEqual(self.refused(self.request()), "not_the_recorded_seat")
        self.record("northwind")
        self.sso.seats = {"northwind": "ghost@elsewhere.example"}.get
        self.assertEqual(self.refused(self.request()), "not_own_domain")
        self.sso.seats = {"northwind": SEAT}.get
        self.sso.domains = lambda business: ()
        self.assertEqual(self.refused(self.request()), "not_own_domain")

    def test_never_anyone_but_the_seat(self):
        self.assertEqual(self.refused(self.request(subject="founder@northwind.example")), "not_the_seat")
        self.sso.mint("northwind", self.request(subject=SEAT.upper()))

    def test_each_request_once_fresh_and_a_few_an_hour(self):
        url = self.request()
        self.sso.mint("northwind", url)
        self.assertEqual(self.refused(url), "answered_before")
        self.assertEqual(self.refused(redirect(authn_request(request_id="id_old", when=NOW - S.REQUEST_MAX_AGE_SECONDS - 1))), "stale_request")
        for _ in range(S.MAX_A_HOUR - 1):
            self.sso.mint("northwind", self.request())
        self.assertEqual(self.refused(self.request()), "limit")
        self.now += 3601
        self.sso.mint("northwind", self.request())

    def test_the_limit_and_answered_requests_survive_a_restart(self):
        url = self.request()
        self.sso.mint("northwind", url)
        for _ in range(S.MAX_A_HOUR - 1):
            self.sso.mint("northwind", self.request())
        kept = json.loads(json.dumps(self.sso.snapshot(self.now)))
        self.assertNotIn(SEAT, json.dumps(kept), "hashes and times, never who or what")
        again = S.SeatSso(self.dir, seats=self.sso.seats, domains=self.sso.domains, clock=lambda: self.now)
        self.assertGreater(again.restore(kept, self.now), 0)
        self.sso = again
        self.assertEqual(self.refused(url), "answered_before")
        self.assertEqual(self.refused(self.request()), "limit")
        self.now += 3601
        self.sso.mint("northwind", self.request())

    def test_requests_out_of_shape(self):
        self.assertEqual(self.refused("https://seat-sso.bromigos.org/northwind/sso?SAMLRequest=%%%"), "bad_request")
        self.assertEqual(self.refused(self.request() + "&extra=1"), "bad_request")
        self.assertEqual(self.refused(redirect('<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')), "bad_request")
        self.assertEqual(self.refused(redirect("<Response xmlns='urn:oasis:names:tc:SAML:2.0:protocol'/>")), "bad_request")
        self.assertEqual(self.refused(redirect(authn_request(request_id="1bad id"))), "bad_request")
        self.assertEqual(self.refused("https://seat-sso.bromigos.org/northwind/sso?" + "a" * S.MAX_URL_BYTES), "bad_request")

    def test_no_key_a_key_not_its_certificates_or_no_seat(self):
        self.assertEqual(self.refused(self.request(), business="bromigos"), "no_key")
        key, _cert = pair()
        self.put("northwind", key, CERT)
        self.assertEqual(self.refused(self.request()), "certificate_not_the_keys")
        self.assertEqual(self.book.held("northwind", "seat_sso")["reason"], "certificate_not_the_keys", "the shift doctor sees it")
        sso = S.SeatSso(self.dir, seats=lambda b: "", clock=lambda: NOW)
        with self.assertRaises(S.Refused) as caught:
            sso.mint("northwind", self.request())
        self.assertEqual(caught.exception.reason, "no_seat")


class StubSessions:
    """The session desk, as far as the seat's routes need it: a live grant."""

    def __init__(self, grants):
        import types
        self.config = types.SimpleNamespace(transcript=(), wheel=())
        self.grants = grants

    def outside(self, grant, what):
        """No run's words to close here (`SessionDesk.outside`)."""
        return True


class Route(Base):
    """The seat's routes on the desk's session grant: the seat key first, then the sign-in with it."""

    def setUp(self):
        super().setUp()
        self.grants = broker.SessionGrants()
        self.desk = self.grants.issue("northwind", "9001", "1", "call:2026-12-09", NOW + 3600, NOW, purpose=broker.DESK_PURPOSE)
        self.writer = self.grants.issue("northwind", "9002", "1", "ticket:1", NOW + 3600, NOW)
        self.lines, self.reports = [], []
        self.port = broker.SessionPort(desk=StubSessions(self.grants), clock=lambda: self.now, log=lambda **f: self.lines.append(f), seat_sso=self.sso)
        self.port.append = lambda grant, route, body, remote, now: self.reports.append(json.loads(body)) or (200, {})

    def call(self, method, path, grant, body=None, key=None):
        headers = {"authorization": f"Bearer {grant}", **({"x-seat-key": key} if key else {})}
        return self.port.handle(method, path, headers, "192.0.2.10", json.dumps(body).encode() if body is not None else b"")

    def key(self, grant=None):
        status, out = self.call("POST", "/v1/session/desk/seat-key", grant or self.desk, {})
        self.assertEqual(status, 200, out)
        return out["seat_key"]

    def test_the_desk_gets_its_seat_signed_and_it_is_on_the_record(self):
        key = self.key()
        status, info = self.call("GET", "/v1/session/desk/seat", self.desk)
        self.assertEqual((status, info["seat"], info["sso"]), (200, SEAT, True))
        status, out = self.call("POST", "/v1/session/desk/seat-sign-in", self.desk, {"schema": 1, "url": self.request()}, key=key)
        self.assertEqual(status, 200, out)
        self.assertEqual(set(out), {"schema", "seat", "acs", "relay_state", "saml_response", "assertion_id"})
        line = self.lines[-1]
        self.assertEqual((line["route"], line["decision"], line["seat"], line["business"], line["run_id"]), ("seat-sign-in", "signed", SEAT, "northwind", "9001"))
        self.assertNotIn(out["saml_response"][:40], json.dumps(self.lines))
        self.assertNotIn(key, json.dumps(self.lines))
        (report,) = self.reports
        self.assertIn(f"signed VECTOR's seat ({SEAT}) in to Google", report["text"])

    def test_the_grant_alone_signs_nothing(self):
        """The desk's brain can read the grant; only deskd holds the seat key."""
        self.key()
        for key in (None, "x" * 43):
            status, out = self.call("POST", "/v1/session/desk/seat-sign-in", self.desk, {"url": self.request()}, key=key)
            self.assertEqual((status, out["reason"]), (403, "no_seat_key"))

    def test_the_seat_key_once_and_only_before_any_other_use(self):
        self.key()
        status, out = self.call("POST", "/v1/session/desk/seat-key", self.desk, {})
        self.assertEqual((status, out["reason"]), (409, "key_already_handed"))
        self.assertIn("second ask", self.reports[-1]["text"], "on the call's record")
        other = self.grants.issue("northwind", "9003", "1", "call:2026-12-09", NOW + 3600, NOW, purpose=broker.DESK_PURPOSE)
        self.call("GET", "/v1/session/grant", other)
        status, out = self.call("POST", "/v1/session/desk/seat-key", other, {})
        self.assertEqual((status, out["reason"]), (409, "grant_already_used"))
        # A key of one grant does not open another's sign-in.
        third = self.grants.issue("northwind", "9004", "1", "call:2026-12-09", NOW + 3600, NOW, purpose=broker.DESK_PURPOSE)
        key = self.key(third)
        self.assertEqual(self.call("POST", "/v1/session/desk/seat-sign-in", self.desk, {"url": self.request()}, key=key)[1]["reason"], "no_seat_key")

    def test_a_restored_grant_of_unknown_use_counts_as_used(self):
        kept = self.grants.snapshot(NOW)
        for entry in kept.values():
            entry.pop("used", None)
        again = broker.SessionGrants()
        again.restore(kept, NOW)
        self.port.desk = StubSessions(again)
        self.assertEqual(self.call("POST", "/v1/session/desk/seat-key", self.desk, {})[1]["reason"], "grant_already_used")

    def test_only_a_desk_and_refusals_say_why(self):
        key = self.key()
        self.assertEqual(self.call("POST", "/v1/session/desk/seat-sign-in", self.writer, {"url": self.request()}, key=key)[0], 404)
        self.assertEqual(self.call("POST", "/v1/session/desk/seat-key", self.writer, {})[0], 404)
        self.assertEqual(self.call("GET", "/v1/session/desk/seat", self.writer)[0], 404)
        self.assertEqual(self.call("POST", "/v1/session/desk/seat-sign-in", "x" * 43, {"url": self.request()}, key=key)[0], 403)
        self.assertEqual(self.call("POST", "/v1/session/desk/seat-sign-in", self.desk, {"url": 1}, key=key)[0], 400)
        self.assertEqual(self.call("POST", "/v1/session/desk/seat-sign-in", self.desk, {"url": "x", "seat": "founder@northwind.example"}, key=key)[0], 400)
        status, out = self.call("POST", "/v1/session/desk/seat-sign-in", self.desk,
                                {"url": self.request(acs="https://accounts.google.com/a/northwind.example/acs", issuer="google.com")}, key=key)
        self.assertEqual((status, out["reason"]), (403, "legacy_profile"))
        self.assertIn("legacy", self.reports[-1]["text"])
        self.assertEqual(self.lines[-1]["reason"], "legacy_profile")

    def test_a_lab_without_it_says_so(self):
        self.port.seat_sso = None
        self.assertEqual(self.call("GET", "/v1/session/desk/seat", self.desk)[1]["sso"], False)
        self.assertEqual(self.call("POST", "/v1/session/desk/seat-sign-in", self.desk, {"url": self.request()})[1]["reason"], "not_set_up")


if __name__ == "__main__":
    unittest.main()
