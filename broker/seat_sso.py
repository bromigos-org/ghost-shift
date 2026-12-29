"""VECTOR's seat signs in to Google with no password: the lab is the SAML
sign-in provider for the company's agent seats (docs/agent-seat-sso.md).

Google Workspace sends a seat in the agents' organisational unit to the
sign-in page of the company's SSO profile, with a SAML AuthnRequest (the
HTTP-Redirect binding: `SAMLRequest`, `RelayState`). That page,
`https://seat-sso.bromigos.org/<business>/sso`, is not served by anything on
the network: only VECTOR's desk answers it, inside its own Chrome
(desk/seatsso.py), by asking this broker on its session grant:

    POST /v1/session/desk/seat-key      {}   (once per grant, before its first other use)
         -> {"schema": 1, "seat_key"}
    POST /v1/session/desk/seat-sign-in  {"schema": 1, "url": "<the sign-in page's whole address>"}
         with the header X-Seat-Key: <seat_key>
         -> {"schema": 1, "seat", "acs", "saml_response", "relay_state", "assertion_id"}
    GET  /v1/session/desk/seat
         -> {"schema": 1, "seat", "sso": bool, "sign_in_url", "why"?}

What is signed, and for whom, is decided here and nowhere else:

  * **a desk's grant and its seat key only**, for its own business (the
    business comes from the grant, and the address's path must name that
    business). The seat key is handed once per grant, and only before the
    grant's first other use: deskd takes it first thing, before the desk's
    brain starts, and keeps it in its own memory (desk/deskd.py `SeatAuto`);
  * **the owner's profile only**: an owner records the profile Google made
    (`bromigos desk sso`: its SP entity ID, its ACS and the seat) through the
    connections receiver into a create-only entry, copied here as
    `seat_sso_profile`. Nothing is signed without it; the request's issuer
    and ACS must be exactly the recorded ones, and the response names the
    recorded ones, never the request's;
  * **the seat only**: the subject is the business's configured seat
    (`meet.seat`, google_desk.py), which must also be the seat the owner
    recorded and on the business's own domain; never a name the request
    carries;
  * **Google's per-profile ACS only**: exactly `https://accounts.google.com/
    samlrp/acs?rpid=<id>` or `.../samlrp/<id>/acs` (no `..`, no other query).
    The legacy domain-wide profile's ACS (`/a/<domain>/acs`) is refused: Google
    takes an assertion sent there for any user of the domain, super admins
    included, so this broker never signs one;
  * **once, fresh and few**: each request ID is answered once; a request older
    than REQUEST_MAX_AGE_SECONDS is refused; at most MAX_A_HOUR are signed
    for a business in an hour. The answered IDs, the hour's signings and the
    keys handed survive a restart (state.py: `snapshot`, `restore`).

The key: `<BROKER_SEAT_SSO_DIR>/<business>/seat_sso_key` (RSA, PEM) and the
certificate Google holds, `seat_sso_certificate`, both copied by the lab's
secret store from the business's generated entry
`fleet/generated/<business>/seat-sso` (made once by the connections
receiver, sessions/connect.py `saml-key`). Read on every use, so a new key
counts at once. The key is never logged, answered or sent anywhere.

The response is SAML 2.0, NameID format emailAddress, the Assertion and the
Response each signed (RSA-SHA256, exclusive canonicalisation) with signxml.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone

SIGN_IN_BASE = "https://seat-sso.bromigos.org"
MAX_A_HOUR = 6
REQUEST_MAX_AGE_SECONDS = 600
ASSERTION_SECONDS = 300
SKEW_SECONDS = 60
MAX_URL_BYTES = 16384
MAX_REQUEST_XML_BYTES = 16384
KEY_FILE = "seat_sso_key"
CERT_FILE = "seat_sso_certificate"
PROFILE_FILE = "seat_sso_profile"
MAX_ANSWERED = 4096

NS_P = "urn:oasis:names:tc:SAML:2.0:protocol"
NS_A = "urn:oasis:names:tc:SAML:2.0:assertion"
NS_DS = "http://www.w3.org/2000/09/xmldsig#"
EMAIL_FORMAT = "urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress"
BEARER = "urn:oasis:names:tc:SAML:2.0:cm:bearer"
SUCCESS = "urn:oasis:names:tc:SAML:2.0:status:Success"
AUTHN_CONTEXT = "urn:oasis:names:tc:SAML:2.0:ac:classes:unspecified"

_BUSINESS_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_SEAT_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}@[a-z0-9.-]{1,200}\.[a-z]{2,63}")
_NCNAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,255}")
# Google's per-profile service provider (an SSO profile's SP details): its
# ACS and its entity ID are on accounts.google.com under /samlrp/, in exactly
# these shapes: one profile id, letters, digits, `_` and `-` only (so no `.`,
# no `..`, no `/` inside it), and no query but that id's `rpid`.
_RPID = r"[A-Za-z0-9_-]{1,100}"
_GOOGLE_ACS_RE = re.compile(rf"https://accounts\.google\.com/samlrp/(?:acs\?rpid=(?P<q>{_RPID})|(?P<p>{_RPID})/acs)")
_GOOGLE_ENTITY_RE = re.compile(rf"https://accounts\.google\.com/samlrp/(?:metadata\?rpid=(?P<q>{_RPID})|(?P<p>{_RPID}))")
_LEGACY_RE = re.compile(r"https://(accounts|www)\.google\.com/.*/a/.*|https://(accounts|www)\.google\.com/a/.*|google\.com(/a/.*)?")


def profile_id(url: str, pattern) -> str:
    """The profile id in one of Google's exact SP shapes, or ""."""
    match = pattern.fullmatch(url or "") if isinstance(url, str) else None
    return (match.group("q") or match.group("p")) if match else ""


def read_profile(text: str, business: str) -> dict | None:
    """The owner's recorded profile ({seat, sp_entity_id, acs}), or None when
    it is not exactly that, in Google's shapes, of one profile."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or set(data) != {"seat", "sp_entity_id", "acs"} or not all(isinstance(v, str) for v in data.values()):
        return None
    seat = data["seat"].strip().lower()
    entity, acs = profile_id(data["sp_entity_id"], _GOOGLE_ENTITY_RE), profile_id(data["acs"], _GOOGLE_ACS_RE)
    if not _SEAT_RE.fullmatch(seat) or not entity or entity != acs:
        return None
    return {"seat": seat, "sp_entity_id": data["sp_entity_id"], "acs": data["acs"]}


class Refused(Exception):
    """A sign-in this broker will not sign: `reason` is one word for the log
    and the desk, `words` a sentence for the desk's screen."""

    def __init__(self, reason: str, words: str):
        super().__init__(reason)
        self.reason, self.words = reason, words


def sign_in_url(business: str, base: str = SIGN_IN_BASE) -> str:
    return f"{base}/{business}/sso"


def entity_id(business: str, base: str = SIGN_IN_BASE) -> str:
    return f"{base}/{business}"


def _utc(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(text: str) -> float | None:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def _xml(raw: bytes):
    """A small XML document parsed with no DTD, no entities and no network."""
    from lxml import etree
    if len(raw) > MAX_REQUEST_XML_BYTES or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise Refused("bad_request", "The sign-in request is not one Google sends.")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, remove_comments=True)
    try:
        return etree.fromstring(raw, parser)
    except etree.XMLSyntaxError:
        raise Refused("bad_request", "The sign-in request is not XML.") from None


def read_request(url: str, business: str, base: str = SIGN_IN_BASE) -> dict:
    """{id, issuer, acs, relay_state, issue_instant, subject} of the
    AuthnRequest in the sign-in page's address, or Refused."""
    if not isinstance(url, str) or len(url.encode("utf-8", "replace")) > MAX_URL_BYTES:
        raise Refused("bad_request", "The sign-in page's address is missing or too long.")
    parts = urllib.parse.urlsplit(url)
    if f"{parts.scheme}://{parts.netloc}{parts.path}" != sign_in_url(business, base):
        raise Refused("not_this_business", "That sign-in page is not this company's.")
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    if set(query) - {"SAMLRequest", "RelayState", "SigAlg", "Signature"} or len(query.get("SAMLRequest", [])) != 1 or len(query.get("RelayState", [""])) != 1:
        raise Refused("bad_request", "The sign-in page's address is not Google's redirect.")
    try:
        deflated = base64.b64decode(query["SAMLRequest"][0], validate=True)
        raw = zlib.decompressobj(-15).decompress(deflated, MAX_REQUEST_XML_BYTES + 1)
    except (binascii.Error, ValueError, zlib.error):
        raise Refused("bad_request", "The sign-in request could not be read.") from None
    root = _xml(raw)
    if root.tag != f"{{{NS_P}}}AuthnRequest":
        raise Refused("bad_request", "The sign-in request is not an AuthnRequest.")
    request_id = root.get("ID") or ""
    acs = root.get("AssertionConsumerServiceURL") or ""
    issuer_el = root.find(f"{{{NS_A}}}Issuer")
    issuer = (issuer_el.text or "").strip() if issuer_el is not None else ""
    if not _NCNAME_RE.fullmatch(request_id):
        raise Refused("bad_request", "The sign-in request has no ID.")
    if _LEGACY_RE.fullmatch(acs) or _LEGACY_RE.fullmatch(issuer):
        raise Refused("legacy_profile", "Google sent the legacy, domain-wide SSO profile: the lab signs only for a profile assigned "
                                         "to the agents' organisational unit. Assign the seat's profile in Google Admin.")
    if not profile_id(acs, _GOOGLE_ACS_RE) or not profile_id(issuer, _GOOGLE_ENTITY_RE):
        raise Refused("not_google", "The sign-in request is not from a Google Workspace SSO profile.")
    subject = root.find(f"{{{NS_A}}}Subject/{{{NS_A}}}NameID")
    relay = query.get("RelayState", [""])[0]
    if len(relay) > 1024:
        raise Refused("bad_request", "The sign-in request's RelayState is too long.")
    return {"id": request_id, "issuer": issuer, "acs": acs, "relay_state": relay,
            "issue_instant": _parse_time(root.get("IssueInstant") or ""),
            "subject": (subject.text or "").strip().lower() if subject is not None else ""}


def load_pair(folder: str):
    """(key, certificate PEM bytes) of a business, or (None, why)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    try:
        with open(os.path.join(folder, KEY_FILE), "rb") as handle:
            key_pem = handle.read(16384)
        with open(os.path.join(folder, CERT_FILE), "rb") as handle:
            cert_pem = handle.read(16384)
    except OSError:
        return None, "no_key"
    try:
        key = serialization.load_pem_private_key(key_pem, password=None)
        cert = x509.load_pem_x509_certificate(cert_pem)
    except (ValueError, TypeError):
        return None, "key_unreadable"
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        return None, "key_not_rsa_2048"
    public = serialization.PublicFormat.SubjectPublicKeyInfo
    if key.public_key().public_bytes(serialization.Encoding.DER, public) != cert.public_key().public_bytes(serialization.Encoding.DER, public):
        return None, "certificate_not_the_keys"
    return (key, cert.public_bytes(serialization.Encoding.PEM)), ""


def fingerprint(cert_pem: bytes) -> str:
    """The certificate's SHA-256, as Google Admin and `openssl x509 -fingerprint -sha256` show it (hex)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    return x509.load_pem_x509_certificate(cert_pem).fingerprint(hashes.SHA256()).hex()


def build_response(request: dict, seat: str, issuer: str, now: float) -> tuple:
    """(the unsigned Response element, its ID, the assertion's ID)."""
    from lxml import etree
    E = etree.Element
    sub = etree.SubElement
    response_id, assertion_id = "_" + secrets.token_hex(20), "_" + secrets.token_hex(20)
    instant, until, before = _utc(now), _utc(now + ASSERTION_SECONDS), _utc(now - SKEW_SECONDS)
    nsmap = {"samlp": NS_P, "saml": NS_A}
    response = E(f"{{{NS_P}}}Response", nsmap=nsmap,
                 attrib={"ID": response_id, "Version": "2.0", "IssueInstant": instant, "Destination": request["acs"], "InResponseTo": request["id"]})
    sub(response, f"{{{NS_A}}}Issuer").text = issuer
    status = sub(response, f"{{{NS_P}}}Status")
    sub(status, f"{{{NS_P}}}StatusCode", Value=SUCCESS)
    assertion = sub(response, f"{{{NS_A}}}Assertion", attrib={"ID": assertion_id, "Version": "2.0", "IssueInstant": instant})
    sub(assertion, f"{{{NS_A}}}Issuer").text = issuer
    subject = sub(assertion, f"{{{NS_A}}}Subject")
    sub(subject, f"{{{NS_A}}}NameID", Format=EMAIL_FORMAT).text = seat
    confirmation = sub(subject, f"{{{NS_A}}}SubjectConfirmation", Method=BEARER)
    sub(confirmation, f"{{{NS_A}}}SubjectConfirmationData", NotOnOrAfter=until, Recipient=request["acs"], InResponseTo=request["id"])
    conditions = sub(assertion, f"{{{NS_A}}}Conditions", NotBefore=before, NotOnOrAfter=until)
    audience = sub(conditions, f"{{{NS_A}}}AudienceRestriction")
    sub(audience, f"{{{NS_A}}}Audience").text = request["issuer"]
    sub(conditions, f"{{{NS_A}}}OneTimeUse")
    statement = sub(assertion, f"{{{NS_A}}}AuthnStatement", AuthnInstant=instant, SessionIndex=assertion_id, SessionNotOnOrAfter=until)
    context = sub(statement, f"{{{NS_A}}}AuthnContext")
    sub(context, f"{{{NS_A}}}AuthnContextClassRef").text = AUTHN_CONTEXT
    return response, response_id, assertion_id


def sign(response, response_id: str, assertion_id: str, key, cert_pem: bytes) -> bytes:
    """The Response with its Assertion signed, then itself signed: each
    signature right after the element's Issuer, as SAML's schema puts it."""
    from lxml import etree
    from signxml import XMLSigner, methods
    from signxml.algorithms import CanonicalizationMethod, DigestAlgorithm, SignatureMethod

    def signer():
        return XMLSigner(method=methods.enveloped, signature_algorithm=SignatureMethod.RSA_SHA256, digest_algorithm=DigestAlgorithm.SHA256,
                         c14n_algorithm=CanonicalizationMethod.EXCLUSIVE_XML_CANONICALIZATION_1_0)

    def placeholder(element):
        mark = etree.Element(f"{{{NS_DS}}}Signature", Id="placeholder", nsmap={"ds": NS_DS})
        element.insert(1, mark)            # after the Issuer

    assertion = response.find(f"{{{NS_A}}}Assertion")
    placeholder(assertion)
    signed_assertion = signer().sign(assertion, key=key, cert=cert_pem.decode("ascii"), reference_uri=assertion_id)
    response.replace(assertion, signed_assertion)
    placeholder(response)
    signed = signer().sign(response, key=key, cert=cert_pem.decode("ascii"), reference_uri=response_id)
    return etree.tostring(signed, xml_declaration=False, encoding="UTF-8")


@dataclass
class SeatSso:
    """The lab's SAML sign-in for each business's agent seat."""
    key_dir: str
    seats: object                      # business -> its seat's address, or ""
    domains: object = lambda business: ()   # business -> its own Google domains
    base: str = SIGN_IN_BASE
    clock: object = time.time
    # The broker's credential book (credentials.py): `seat_sso`, its last good
    # signing and the last key problem, for the shift doctor and the connections list.
    book: object = None
    signed: dict = field(default_factory=dict)          # business -> [when]
    answered: dict = field(default_factory=dict)        # sha256(business, request ID) -> until when it is kept
    keys: dict = field(default_factory=dict)            # grant hash -> {"key": sha256 of the seat key, "business", "expires_at"}
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def seat(self, business: str) -> str:
        seat = (self.seats(business) or "").strip().lower() if _BUSINESS_RE.fullmatch(business or "") else ""
        return seat if _SEAT_RE.fullmatch(seat) else ""

    def profile(self, business: str) -> dict | None:
        try:
            with open(os.path.join(self.key_dir, business, PROFILE_FILE), encoding="utf-8") as handle:
                return read_profile(handle.read(4096), business)
        except (OSError, UnicodeDecodeError):
            return None

    def _ready(self, business: str):
        """(seat, profile, pair) when the business's seat can be signed in, or Refused."""
        seat = self.seat(business)
        if not seat:
            raise Refused("no_seat", "This company has no agent seat in the lab's settings (meet.seat).")
        if seat.rsplit("@", 1)[1] not in tuple(self.domains(business) or ()):
            raise Refused("not_own_domain", "The agent seat is not on the company's own Google domain; the lab signs only its own seat.")
        pair, why = load_pair(os.path.join(self.key_dir, business)) if self.key_dir else (None, "no_key")
        if pair is None:
            if self.book is not None and why != "no_key":
                self.book.refused(business, "seat_sso", "saml_key", why)
            raise Refused(why, "The lab has no usable sign-in key for this company's seat yet (fleet/generated/"
                               f"{business}/seat-sso): `bromigos company setup {business}` makes it.")
        profile = self.profile(business)
        if profile is None:
            raise Refused("no_profile_recorded", "No owner has recorded the company's SSO profile yet: `bromigos desk sso --company "
                                                 f"{business}` records it after Google Admin shows it.")
        if profile["seat"] != seat:
            raise Refused("not_the_recorded_seat", "The lab's agent seat is not the one the owner recorded for the SSO profile.")
        return seat, profile, pair

    def info(self, business: str) -> dict:
        """Whether the business's seat can be signed in here, and as whom: no key material."""
        out = {"schema": 1, "seat": self.seat(business), "sso": False, "sign_in_url": sign_in_url(business, self.base),
               "entity_id": entity_id(business, self.base)}
        try:
            _seat, _profile, pair = self._ready(business)
        except Refused as refused:
            pair, _why = load_pair(os.path.join(self.key_dir, business)) if self.key_dir and out["seat"] else (None, "")
            # The certificate's SHA-256 still, once the key is there: `bromigos desk sso` checks it before the profile is recorded.
            return {**out, "why": refused.reason, **({"certificate_sha256": fingerprint(pair[1])} if pair else {})}
        return {**out, "sso": True, "certificate_sha256": fingerprint(pair[1])}

    # ---- the seat key: once per grant, held by deskd alone
    def hand_key(self, grant_hash: str, business: str, expires_at: float, unused: bool) -> str:
        """A new seat key for this grant, once, and only while the grant has
        not been used for anything else; else Refused."""
        now = self.clock()
        with self._lock:
            self.keys = {k: v for k, v in self.keys.items() if v["expires_at"] > now}
            if grant_hash in self.keys:
                raise Refused("key_already_handed", "This desk's seat key was already handed out: once per desk.")
            if not unused:
                raise Refused("grant_already_used", "The seat key is handed only before the desk's grant is used for anything else.")
            value = secrets.token_urlsafe(32)
            self.keys[grant_hash] = {"key": hashlib.sha256(value.encode()).hexdigest(), "business": business, "expires_at": expires_at}
            return value

    def check_key(self, grant_hash: str, value: str) -> bool:
        now = self.clock()
        with self._lock:
            held = self.keys.get(grant_hash)
        if not held or held["expires_at"] <= now or not isinstance(value, str) or not value:
            return False
        return secrets.compare_digest(held["key"], hashlib.sha256(value.encode()).hexdigest())

    def mint(self, business: str, url: str) -> dict:
        """The signed sign-in for the business's seat, answering the
        AuthnRequest in `url`, or Refused."""
        now = self.clock()
        seat, profile, pair = self._ready(business)
        request = read_request(url, business, self.base)
        if request["subject"] and request["subject"] != seat:
            raise Refused("not_the_seat", "Google asked for an account that is not this company's agent seat; the lab signs only the seat.")
        if request["issuer"] != profile["sp_entity_id"] or request["acs"] != profile["acs"]:
            raise Refused("not_the_profile", "Google sent another SSO profile than the one the owner recorded for this company.")
        issued = request["issue_instant"]
        if issued is None or abs(now - issued) > REQUEST_MAX_AGE_SECONDS:
            raise Refused("stale_request", "Google's sign-in request is too old or has no time: start the sign-in again.")
        seen = hashlib.sha256(f"{business}\n{request['id']}".encode()).hexdigest()
        with self._lock:
            self.answered = {k: until for k, until in self.answered.items() if until > now}
            if seen in self.answered:
                raise Refused("answered_before", "That sign-in request was answered already; each is answered once.")
            if len(self.answered) >= MAX_ANSWERED:
                raise Refused("limit", "Too many sign-in requests are being remembered: the lab waits before another.")
            recent = [t for t in self.signed.get(business, []) if now - t < 3600]
            if len(recent) >= MAX_A_HOUR:
                self.signed[business] = recent
                raise Refused("limit", f"The seat was signed in {MAX_A_HOUR} times in the last hour: the lab waits before another.")
            recent.append(now)
            self.signed[business] = recent
            self.answered[seen] = now + REQUEST_MAX_AGE_SECONDS * 2 + SKEW_SECONDS
        # What is signed names the owner's recorded profile, never the request's.
        pinned = {**request, "acs": profile["acs"], "issuer": profile["sp_entity_id"]}
        response, response_id, assertion_id = build_response(pinned, seat, entity_id(business, self.base), now)
        xml = sign(response, response_id, assertion_id, pair[0], pair[1])
        if self.book is not None:
            self.book.ok(business, "seat_sso", "saml_key")
        return {"schema": 1, "seat": seat, "acs": profile["acs"], "relay_state": request["relay_state"],
                "saml_response": base64.b64encode(xml).decode("ascii"), "assertion_id": assertion_id,
                "request_sha256": hashlib.sha256(request["id"].encode()).hexdigest()[:16]}

    # ---- what survives a restart (state.py): hashes, times, never a key
    def snapshot(self, now: float) -> dict:
        with self._lock:
            return {"signed": {b: [t for t in ts if now - t < 3600] for b, ts in self.signed.items()},
                    "answered": {k: v for k, v in self.answered.items() if v > now},
                    "keys": {k: dict(v) for k, v in self.keys.items() if v["expires_at"] > now}}

    def restore(self, data: dict, now: float) -> int:
        hexes = re.compile(r"[0-9a-f]{64}")
        signed = {b: [float(t) for t in ts if now - float(t) < 3600][-MAX_A_HOUR:]
                  for b, ts in (data.get("signed") or {}).items() if _BUSINESS_RE.fullmatch(b) and isinstance(ts, list)}
        answered = {k: float(v) for k, v in (data.get("answered") or {}).items() if hexes.fullmatch(k) and float(v) > now}
        keys = {}
        for k, v in (data.get("keys") or {}).items():
            if (hexes.fullmatch(k) and isinstance(v, dict) and hexes.fullmatch(str(v.get("key", "")))
                    and _BUSINESS_RE.fullmatch(str(v.get("business", ""))) and float(v.get("expires_at", 0)) > now):
                keys[k] = {"key": v["key"], "business": v["business"], "expires_at": float(v["expires_at"])}
        with self._lock:
            self.signed, self.answered, self.keys = signed, dict(list(answered.items())[:MAX_ANSWERED]), keys
        return len(answered) + len(keys) + sum(len(ts) for ts in signed.values())
