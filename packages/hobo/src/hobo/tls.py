"""Encryption for Hobo beyond this machine: the bindles' WebSocket and the dashboard.

Hobo is its own certificate authority. The first time it listens beyond this machine it
makes `hobo-ca.pem`, the certificate a bindle or a browser checks Hobo's by, and
`hobo-signer.pem`, which signs one for this machine at each start, for the names and
addresses it has then. A device that trusts `hobo-ca.pem` cannot be fooled by another
machine passing for Hobo to learn the token or hear what is said, and nobody on the
network can read either on the way.

A certificate authority a phone trusts may vouch for any site to it. This one's key is
thrown away as soon as it has signed the signer, which may vouch for home names alone
(`.local`, `.lan`; name constraints, which every browser holds an authority below the one
it trusts to), and for the addresses of the networks this machine was on when it was
made, so a stolen `hobo-signer.pem` could not pass for a bank, nor for a device on
another private network. One made before December 2026 may vouch for every private
address. Should it be lost, Hobo makes a new pair, and every device must be given the
new `hobo-ca.pem`; so too, to reach Hobo by address, once the home network's addresses
change.
"""

from __future__ import annotations

import datetime
import ipaddress
import logging
import socket
import ssl
import tempfile
from pathlib import Path

import ifaddr
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .config import ConfigError, ServerConfig, write_private

log = logging.getLogger(__name__)

CA_FILE = "hobo-ca.pem"  # the certificate devices trust: no secret in it
SIGNER_FILE = "hobo-signer.pem"  # the signer's certificate and key: private
# The names this machine goes by to itself. Hobo listening on none other needs no
# certificate: nothing it says leaves the machine.
LOCAL = frozenset({"127.0.0.1", "localhost", "::1"})
# What a signer may vouch for at most: names ending in these, which are those a home
# network gives (mDNS, routers) and those set aside for private use, and private
# addresses. A new one is held to the networks of these that this machine is on.
HOME_DOMAINS = ("localhost", "local", "lan", "home", "home.arpa", "internal")
HOME_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
    "100.64.0.0/10",  # carrier-grade NAT, and Tailscale's addresses
    "::1/128", "fc00::/7"))
# The authority's life. A new one must be given to every device.
AUTHORITY_DAYS = 20 * 365
# A server certificate's: Apple's devices refuse one of more than 825 days. It is made
# anew at each start.
SERVER_DAYS = 397
# For a device whose clock is a little behind.
EARLY = datetime.timedelta(hours=1)

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def beyond_this_machine(host: str) -> bool:
    """Whether listening on `host` lets other machines in."""
    return host not in LOCAL


def listened_on(server: ServerConfig) -> list[str]:
    """The hosts Hobo listens on: the bindles', and the dashboard's if it has one. Its
    certificate is for them and this machine's own names (`machine_names`)."""
    return [server.host] + ([server.dashboard_host] if server.dashboard_port else [])


def home_name(name: str) -> bool:
    """Whether a signer may vouch for `name`, a name or an address, at most."""
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        name = name.lower().rstrip(".")
        return any(name == d or name.endswith("." + d) for d in HOME_DOMAINS)
    return any(address in network for network in HOME_NETWORKS)


def local_name() -> str:
    """This machine's name on the home network: "freds-mac.local", known by mDNS."""
    return socket.gethostname().split(".")[0].lower() + ".local"


def machine_names(*hosts: str) -> list[str]:
    """The names and addresses this machine may be asked for by, as far as they are home
    names: the `hosts` it listens on, its name and the addresses it has now."""
    names = ["localhost", "127.0.0.1", "::1", local_name(), socket.gethostname().lower()]
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if isinstance(ip.ip, str):
                names.append(ip.ip)
            elif not ip.ip[2]:  # an IPv6 address that needs no interface named with it
                names.append(ip.ip[0])
    asked = [h for h in hosts if h not in ("", "0.0.0.0", "::")]
    for host in asked:
        if not home_name(host):
            # Left out, it is a name the certificate is not for: a bindle that reaches
            # Hobo by it would be told only that the certificate is wrong.
            log.warning("%s is not a home name or address (%s), which alone Hobo's "
                        "certificate may be for: reach Hobo by its address or %s instead",
                        host, ", ".join(HOME_DOMAINS), local_name())
    return [n for n in dict.fromkeys(names + asked) if home_name(n)]


def server_context(directory: Path, names: list[str]) -> ssl.SSLContext:
    """A context to serve by, with a certificate for `names` signed by Hobo's authority in
    `directory`, which is made there first if it is not."""
    signer, key = _signer(directory, names)
    beyond = [n for n in names if not _vouches_for(signer, n)]
    if beyond:
        # Left out, as the certificate would be refused for them: the authority was made
        # on another network.
        log.warning("Hobo's authority cannot vouch for %s, as it was made for the networks "
                    "this machine was on then: reach Hobo by %s, or make a new authority "
                    "(move %s and %s out of %s) and give it to every device", ", ".join(beyond),
                    local_name(), CA_FILE, SIGNER_FILE, directory)
    names = [n for n in names if n not in beyond]
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf = _issue(signer, key, leaf_key, names)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # The key exists only here: a file it is never left in, made anew at each start.
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "hobo.pem"
        write_private(path, _pem(leaf) + _pem(signer) + _pem_key(leaf_key))
        context.load_cert_chain(path)
    root = x509.load_pem_x509_certificate((directory / CA_FILE).read_bytes())
    log.info("encrypted for %s; other machines trust %s (SHA-256 %s)", ", ".join(names),
             directory / CA_FILE, fingerprint(root))
    return context


def authority(directory: Path) -> bytes:
    """The certificate a device is to trust, as a phone takes it to install (DER)."""
    root = x509.load_pem_x509_certificate((directory / CA_FILE).read_bytes())
    return root.public_bytes(serialization.Encoding.DER)


def fingerprint(certificate: x509.Certificate) -> str:
    """As a phone shows it among a certificate's details: "AB:CD:...", to compare."""
    return certificate.fingerprint(hashes.SHA256()).hex(":").upper()


def described(directory: Path) -> tuple[str, str]:
    """The authority in `directory` by the name a device lists it under ("Hobo on
    freds-mac, 2026-12-01"), and its fingerprint. Raises OSError, or ValueError if it is
    no certificate."""
    root = x509.load_pem_x509_certificate((directory / CA_FILE).read_bytes())
    named = root.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return (str(named[0].value) if named else "Hobo"), fingerprint(root)


def _signer(directory: Path, names: list[str] | tuple[str, ...] = ()
            ) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """The signer, made with a new authority if there is none, or half of one, which may
    vouch for the addresses among `names` too."""
    ca, signer = directory / CA_FILE, directory / SIGNER_FILE
    if signer.exists() and not ca.exists():
        # The authority cannot be made again from the signer: its key was never kept. A
        # new one was made in its place, and every phone and board was to be set up again,
        # for a file moved out to send to a phone.
        raise ConfigError(f"{ca} is missing beside {signer}: put it back (it is no secret, "
                          "and any copy of it will do, one sent to a phone too). To make a "
                          f"new authority instead, which every device must be given, move "
                          f"{signer} out as well.")
    if ca.exists() and signer.exists():
        held = signer.read_bytes()
        key = serialization.load_pem_private_key(held, None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):  # not an assert: -O skips it
            raise ConfigError(f"{signer} holds no key of Hobo's signer: move {signer} and "
                              f"{ca} out to make a new authority, which every device must "
                              "be given.")
        held_signer = x509.load_pem_x509_certificate(held)
        root = x509.load_pem_x509_certificate(ca.read_bytes())
        try:
            held_signer.verify_directly_issued_by(root)
        except (ValueError, TypeError, InvalidSignature):
            raise ConfigError(f"{ca} is not the authority that made {signer}: put back the "
                              "one devices were given, or move both out to make a new "
                              "authority, which every device must be given.") from None
        return held_signer, key
    if ca.exists():
        log.warning("%s is missing: making a new pair, which every device must be given in "
                    "place of the old", signer)
    return _make_authority(directory, names)


def vouches_for(directory: Path, name: str) -> bool | None:
    """Whether Hobo's signer in `directory` may vouch for `name`, a name or an address: a
    certificate for any other is refused by every device that trusts Hobo's authority.
    None while there is no signer there to tell by, or half of one: Hobo makes a new pair
    as it next starts, or refuses to while the signer is there alone (`_signer`)."""
    if not (directory / CA_FILE).exists():
        return None
    try:
        signer = x509.load_pem_x509_certificate((directory / SIGNER_FILE).read_bytes())
    except (OSError, ValueError):
        return None
    return _vouches_for(signer, name)


def _vouches_for(signer: x509.Certificate, name: str) -> bool:
    """Whether `signer` may vouch for `name`, by its own name constraints."""
    try:
        held = signer.extensions.get_extension_for_class(x509.NameConstraints).value
    except x509.ExtensionNotFound:
        return home_name(name)
    permitted = held.permitted_subtrees or []
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        name = name.lower().rstrip(".")
        return any(isinstance(t, x509.DNSName) and (name == t.value or name.endswith(
            "." + t.value)) for t in permitted)
    return any(isinstance(t, x509.IPAddress) and address in t.value for t in permitted)


def _home_networks(names: list[str] | tuple[str, ...]) -> list[IPNetwork]:
    """What a new signer may vouch for by address: this machine itself, the home networks
    it is on now (by each address's prefix), and any home address among `names`, alone.
    Every private address, as it had been, was every other home's too, and any network a
    phone that trusts Hobo is ever on."""
    networks: list[IPNetwork] = [ipaddress.ip_network("127.0.0.0/8"),
                                 ipaddress.ip_network("::1/128")]
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if not isinstance(ip.ip, str) and ip.ip[2]:
                continue  # an IPv6 address that needs its interface named: never asked by
            address = ip.ip if isinstance(ip.ip, str) else ip.ip[0]
            try:
                network = ipaddress.ip_interface(f"{address}/{ip.network_prefix}").network
            except ValueError:
                continue
            if any(network.version == home.version and network.subnet_of(home)
                   for home in HOME_NETWORKS):
                networks.append(network)
    for name in names:
        if _is_address(name) and home_name(name):
            address = ipaddress.ip_address(name)
            if not any(address in network for network in networks):
                networks.append(ipaddress.ip_network(address))
    if len(networks) == 2:
        log.warning("this machine is on no home network: Hobo's new authority vouches for "
                    "its names (%s) and not its addresses", local_name())
    return list(dict.fromkeys(networks))


def _make_authority(directory: Path, names: list[str] | tuple[str, ...] = ()
                    ) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    now = datetime.datetime.now(datetime.UTC)
    machine = socket.gethostname().split(".")[0]
    root_key = ec.generate_private_key(ec.SECP256R1())
    # Dated, to tell it from the one it replaces where a device lists those it trusts.
    root_name = _name(f"Hobo on {machine}, {now:%Y-%m-%d}")
    root = (
        x509.CertificateBuilder()
        .subject_name(root_name)
        .issuer_name(root_name)
        .public_key(root_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - EARLY)
        .not_valid_after(now + datetime.timedelta(days=AUTHORITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .add_extension(_usage(signs=True), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()),
                       critical=False)
        .sign(root_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    signer = (
        x509.CertificateBuilder()
        .subject_name(_name(f"Hobo's signer on {machine}"))
        .issuer_name(root_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - EARLY)
        .not_valid_after(now + datetime.timedelta(days=AUTHORITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_usage(signs=True), critical=True)
        # Not marked critical, as the standard would have it: Mbed TLS, which a bindle
        # on a microcontroller (ESP-IDF) checks Hobo by, refuses any certificate with a
        # critical extension it does not know, and it does not know this one. Browsers,
        # phones and OpenSSL hold the signer to it all the same.
        .add_extension(x509.NameConstraints(
            permitted_subtrees=[x509.DNSName(d) for d in HOME_DOMAINS]
            + [x509.IPAddress(n) for n in _home_networks(names)],
            excluded_subtrees=None), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                       critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                       critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
            root_key.public_key()), critical=False)
        .sign(root_key, hashes.SHA256())
    )
    # The authority's key is not kept: nothing but this signer will ever be signed by it.
    del root_key
    write_private(directory / SIGNER_FILE, _pem(signer) + _pem_key(key))
    (directory / CA_FILE).write_text(_pem(root), encoding="ascii")
    log.warning("made a new certificate authority, %s: give it to each device that is to "
                "reach Hobo (see the README)", directory / CA_FILE)
    return signer, key


def _issue(signer: x509.Certificate, key: ec.EllipticCurvePrivateKey,
           leaf_key: ec.EllipticCurvePrivateKey, names: list[str]) -> x509.Certificate:
    """A server certificate for `names`, signed by the signer."""
    now = datetime.datetime.now(datetime.UTC)
    alternatives: list[x509.GeneralName] = []
    for name in names:
        try:
            alternatives.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            alternatives.append(x509.DNSName(name))
    # Shown as the certificate's name: the machine's, rather than "localhost".
    called = next((n for n in names if n != "localhost" and not _is_address(n)), "localhost")
    return (
        x509.CertificateBuilder()
        .subject_name(_name(called))
        .issuer_name(signer.subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - EARLY)
        .not_valid_after(now + datetime.timedelta(days=SERVER_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_usage(signs=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                       critical=False)
        .add_extension(x509.SubjectAlternativeName(alternatives), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()),
                       critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
            key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )


def _name(common: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Hobo"),
                      x509.NameAttribute(NameOID.COMMON_NAME, common)])


def _usage(signs: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=not signs, content_commitment=False, key_encipherment=False,
        data_encipherment=False, key_agreement=False, key_cert_sign=signs, crl_sign=signs,
        encipher_only=False, decipher_only=False)


def _is_address(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def _pem(certificate: x509.Certificate) -> str:
    return certificate.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _pem_key(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode("ascii")
