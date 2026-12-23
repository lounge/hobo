"""Hobo's certificate authority, checked by OpenSSL as a bindle checks it, over real
connections."""

import asyncio
import logging
import ssl
import stat

import ifaddr
import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from hobo import tls


async def _handshake(server: ssl.SSLContext, trusts, name: str) -> None:
    """Connects to a server with `server`'s certificate as a client that trusts the
    certificate in the file `trusts`, asking for it by `name`."""
    async def answer(reader, writer):
        writer.write(b"hello")
        await writer.drain()
        writer.close()

    listening = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=server)
    port = listening.sockets[0].getsockname()[1]
    client = ssl.create_default_context(cafile=str(trusts))
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client,
                                                       server_hostname=name)
        assert await reader.read() == b"hello"
        writer.close()
    finally:
        listening.close()
        await listening.wait_closed()


async def test_a_device_that_trusts_hobos_authority_trusts_hobo(tmp_path):
    server = tls.server_context(tmp_path, ["localhost", "127.0.0.1", "hobo.local"])
    for name in ("localhost", "127.0.0.1", "hobo.local"):
        await _handshake(server, tmp_path / tls.CA_FILE, name)


async def test_a_name_hobo_was_not_given_is_refused(tmp_path):
    server = tls.server_context(tmp_path, ["localhost"])
    with pytest.raises(ssl.SSLCertVerificationError, match="mismatch"):
        await _handshake(server, tmp_path / tls.CA_FILE, "kitchen.local")


async def test_another_hobos_authority_is_not_trusted(tmp_path):
    server = tls.server_context(tmp_path / "this", ["localhost"])
    tls.server_context(tmp_path / "other", ["localhost"])
    with pytest.raises(ssl.SSLCertVerificationError):
        await _handshake(server, tmp_path / "other" / tls.CA_FILE, "localhost")


async def test_the_signer_cannot_vouch_for_a_site_beyond_the_home(tmp_path):
    # As a thief of hobo-signer.pem would use it, to pass for a bank to a phone that
    # trusts hobo-ca.pem.
    tls.server_context(tmp_path, ["localhost"])
    signer, key = tls._signer(tmp_path)
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    for name in ("bank.example", "8.8.8.8"):
        leaf = tls._issue(signer, key, leaf_key, [name])
        (tmp_path / "stolen.pem").write_text(
            tls._pem(leaf) + tls._pem(signer) + tls._pem_key(leaf_key))
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(tmp_path / "stolen.pem")
        with pytest.raises(ssl.SSLCertVerificationError, match="subtree violation"):
            await _handshake(server, tmp_path / tls.CA_FILE, name)


def _on_networks(monkeypatch, *addresses):
    """This machine, as having `addresses` ("192.168.1.20/24", "fd12::5/64")."""
    ips = []
    for address in addresses:
        ip, prefix = address.split("/")
        ips.append(ifaddr.IP(ip if "." in ip else (ip, 0, 0), int(prefix), "en0"))
    adapters = [ifaddr.Adapter("lo0", "lo0", [ifaddr.IP("127.0.0.1", 8, "lo0")]),
                ifaddr.Adapter("en0", "en0", ips)]
    monkeypatch.setattr(tls.ifaddr, "get_adapters", lambda: adapters)


async def _vouched(directory, name) -> None:
    """A certificate for `name`, as the signer in `directory` may sign it, put to a device
    that trusts the authority there."""
    signer, key = tls._signer(directory)
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    (directory / "leaf.pem").write_text(tls._pem(tls._issue(signer, key, leaf_key, [name]))
                                        + tls._pem(signer) + tls._pem_key(leaf_key))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(directory / "leaf.pem")
    await _handshake(server, directory / tls.CA_FILE, name)


async def test_a_new_signer_vouches_only_for_the_networks_this_machine_is_on(
        tmp_path, monkeypatch):
    # Every private address, as it had been, was any other home's too, and any network a
    # phone that trusts Hobo is ever on: a stolen signer could pass for a router there.
    _on_networks(monkeypatch, "192.168.1.20/24", "203.0.113.9/24", "fd12:3456::5/64")
    tls.server_context(tmp_path, ["localhost", "192.168.1.20"])
    for name in ("127.0.0.1", "192.168.1.20", "192.168.1.77", "hobo.local", "mac.lan"):
        await _vouched(tmp_path, name)  # another address the router may give it, too
    for name in ("192.168.0.1", "10.0.0.1", "172.16.0.1", "203.0.113.10", "fd99::1"):
        with pytest.raises(ssl.SSLCertVerificationError, match="subtree violation"):
            await _vouched(tmp_path, name)


async def test_an_address_hobo_is_asked_by_counts_though_no_network_has_it(
        tmp_path, monkeypatch):
    _on_networks(monkeypatch, "192.168.1.20/24")
    tls.server_context(tmp_path, ["localhost", "10.8.0.1"])  # a VPN's, say
    await _vouched(tmp_path, "10.8.0.1")
    with pytest.raises(ssl.SSLCertVerificationError, match="subtree violation"):
        await _vouched(tmp_path, "10.8.0.2")  # that address alone


async def test_an_authority_made_on_another_network_leaves_out_what_it_cannot_vouch_for(
        tmp_path, monkeypatch, caplog):
    _on_networks(monkeypatch, "192.168.1.20/24")
    tls.server_context(tmp_path, ["localhost", "192.168.1.20"])
    made = (tmp_path / tls.CA_FILE).read_bytes()
    _on_networks(monkeypatch, "10.0.0.20/24")  # a new router
    with caplog.at_level(logging.WARNING):
        server = tls.server_context(tmp_path, ["localhost", "hobo.local", "10.0.0.20"])
    assert (tmp_path / tls.CA_FILE).read_bytes() == made  # kept: every device has it
    assert "cannot vouch for 10.0.0.20" in caplog.text
    await _handshake(server, tmp_path / tls.CA_FILE, "hobo.local")
    with pytest.raises(ssl.SSLCertVerificationError, match="mismatch"):
        await _handshake(server, tmp_path / tls.CA_FILE, "10.0.0.20")


async def test_an_authority_made_before_still_vouches_for_every_private_address(
        tmp_path, monkeypatch):
    # As made before December 2026: kept, as every device has it, until its owner makes
    # a new one.
    monkeypatch.setattr(tls, "_home_networks", lambda names: tls.HOME_NETWORKS)
    tls.server_context(tmp_path, ["localhost"])
    monkeypatch.undo()
    _on_networks(monkeypatch, "192.168.1.20/24")
    tls.server_context(tmp_path, ["localhost", "10.0.0.20"])
    await _vouched(tmp_path, "10.0.0.20")


# The extensions Mbed TLS reads (`mbedtls_oid_get_x509_ext_type`). It refuses a
# certificate with any other marked critical: a bindle on a microcontroller could not
# check Hobo's at all.
MBED_TLS_READS = {
    x509.BasicConstraints, x509.KeyUsage, x509.ExtendedKeyUsage, x509.SubjectAlternativeName,
    x509.CertificatePolicies, x509.SubjectKeyIdentifier, x509.AuthorityKeyIdentifier}


def test_a_bindle_on_a_microcontroller_can_read_every_certificate_hobo_sends(tmp_path):
    tls.server_context(tmp_path, ["localhost"])
    signer, key = tls._signer(tmp_path)
    leaf = tls._issue(signer, key, ec.generate_private_key(ec.SECP256R1()), ["localhost"])
    root = x509.load_pem_x509_certificate((tmp_path / tls.CA_FILE).read_bytes())
    for certificate in (root, signer, leaf):
        for extension in certificate.extensions:
            assert not extension.critical or type(extension.value) in MBED_TLS_READS, (
                certificate.subject, extension.oid)
    assert signer.extensions.get_extension_for_class(x509.NameConstraints)  # still there


def test_the_authority_is_made_once_and_its_key_is_not_kept(tmp_path):
    tls.server_context(tmp_path, ["localhost"])
    made = (tmp_path / tls.CA_FILE).read_bytes()
    tls.server_context(tmp_path, ["localhost"])
    assert (tmp_path / tls.CA_FILE).read_bytes() == made  # devices need not be given it again
    assert b"PRIVATE KEY" not in made
    assert stat.S_IMODE((tmp_path / tls.SIGNER_FILE).stat().st_mode) == 0o600
    # The only key kept is the signer's: nothing but the signer is signed by the authority.
    root = x509.load_pem_x509_certificate(made)
    signer, key = tls._signer(tmp_path)
    assert key.public_key() != root.public_key()
    assert signer.issuer == root.subject
    assert sorted(p.name for p in tmp_path.iterdir()) == [tls.CA_FILE, tls.SIGNER_FILE]


def test_half_an_authority_is_made_anew(tmp_path, caplog):
    tls.server_context(tmp_path, ["localhost"])
    old = (tmp_path / tls.CA_FILE).read_bytes()
    (tmp_path / tls.SIGNER_FILE).unlink()
    tls.server_context(tmp_path, ["localhost"])
    assert (tmp_path / tls.CA_FILE).read_bytes() != old
    assert "every device must be given" in caplog.text


def test_a_signer_left_alone_is_not_replaced(tmp_path):
    # hobo-ca.pem moved out to send to a phone: a new authority was made, and every phone
    # and board was to be set up again.
    tls.server_context(tmp_path, ["localhost"])
    signer = (tmp_path / tls.SIGNER_FILE).read_bytes()
    made = (tmp_path / tls.CA_FILE).read_bytes()
    (tmp_path / tls.CA_FILE).unlink()
    with pytest.raises(SystemExit, match="put it back"):
        tls.server_context(tmp_path, ["localhost"])
    assert (tmp_path / tls.SIGNER_FILE).read_bytes() == signer
    (tmp_path / tls.CA_FILE).write_bytes(made)
    tls.server_context(tmp_path, ["localhost"])  # and put back, it is the one


def test_an_authority_put_back_that_is_not_the_signers_is_refused(tmp_path):
    tls.server_context(tmp_path, ["localhost"])
    other = tmp_path / "other"
    other.mkdir()
    tls.server_context(other, ["localhost"])
    (tmp_path / tls.CA_FILE).write_bytes((other / tls.CA_FILE).read_bytes())
    with pytest.raises(SystemExit, match="is not the authority that made"):
        tls.server_context(tmp_path, ["localhost"])


def test_only_names_of_the_home_go_in_the_certificate(caplog):
    for name in ("localhost", "kitchen.local", "mac.lan", "nas.home.arpa", "192.168.0.20",
                 "10.1.2.3", "100.101.102.103", "fd00::1", "::1", "MAC.LOCAL."):
        assert tls.home_name(name), name
    for name in ("example.com", "evil.local.example.com", "8.8.8.8", "2001:db8::1", "mac"):
        assert not tls.home_name(name), name
    with caplog.at_level(logging.WARNING):
        names = tls.machine_names("0.0.0.0", "hobo.example.com", "192.168.0.20")
    assert {"localhost", "127.0.0.1", tls.local_name(), "192.168.0.20"} <= set(names)
    assert "0.0.0.0" not in names and "hobo.example.com" not in names
    # Said, not left out unsaid: a bindle reaching Hobo by it would hear only that the
    # certificate is wrong.
    assert "hobo.example.com is not a home name" in caplog.text


def test_the_authority_is_given_to_phones_as_they_take_it(tmp_path):
    tls.server_context(tmp_path, ["localhost"])
    root = x509.load_der_x509_certificate(tls.authority(tmp_path))
    assert root == x509.load_pem_x509_certificate((tmp_path / tls.CA_FILE).read_bytes())
    assert len(tls.fingerprint(root).split(":")) == 32


def test_its_fingerprint_is_printed_on_hobos_machine_to_compare(tmp_path, monkeypatch, capsys):
    # A device is to show the same among the certificate's details before it trusts it.
    # The log has it once, as Hobo starts; a page a device fetched before it trusted Hobo
    # could be another machine's, with that one's own.
    from hobo.cli import certificate_main
    monkeypatch.setenv("HOBO_CONFIG_DIR", str(tmp_path))
    with pytest.raises(SystemExit, match=f"There is no {tmp_path / tls.CA_FILE} yet"):
        certificate_main([])
    tls.server_context(tmp_path, ["localhost"])
    certificate_main([])
    root = x509.load_der_x509_certificate(tls.authority(tmp_path))
    printed = capsys.readouterr().out
    assert printed.startswith("Hobo on ") and str(tmp_path / tls.CA_FILE) in printed
    assert f"\nSHA-256 {tls.fingerprint(root)}\n" in printed
