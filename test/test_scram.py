"""
pytest -s test/test_scram.py
"""

import base64
import hashlib
import hmac
import multiprocessing
import re
import socket
import sys
import tempfile

import pytest
from getmailcore.scram import ScramClient, ScramError, choose_mechanism, saslprep
from test_mock_servers import (
    MockTCP, get_getmail, imap_close, imap_reply_examine_inbox,
    imap_reply_logout, pop3_list, pop3_uidl)

USER, PASSWORD = 'account_name', 'my_mail_password'

# mechanism, client nonce, server-first, client-final, server-final
RFC_EXAMPLES = [
    # RFC 5802, section 5
    ('SCRAM-SHA-1', 'fyko+d2lbbFgONRv9qkxdawL',
     'r=fyko+d2lbbFgONRv9qkxdawL3rfcNHYJY1ZVvWVs7j,s=QSXCR+Q6sek8bf92,i=4096',
     ('c=biws,r=fyko+d2lbbFgONRv9qkxdawL3rfcNHYJY1ZVvWVs7j,'
      'p=v0X8v3Bz2T0CJGbJQyF0X+HI4Ts='),
     'v=rmF9pqV8S7suAoZWja4dJRkFsKQ='),
    # RFC 7677, section 3
    ('SCRAM-SHA-256', 'rOprNGfwEbeRWgbNEkqO',
     ('r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,'
      's=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096'),
     ('c=biws,r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,'
      'p=dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ='),
     'v=6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4='),
]


@pytest.mark.parametrize(('mech', 'nonce', 'server_first', 'client_final', 'server_final'),
                         RFC_EXAMPLES)
def test_rfc_examples(mech, nonce, server_first, client_final, server_final):
    client = ScramClient(mech, 'user', 'pencil', nonce=nonce)
    assert client(b'') == f'n,,n=user,r={nonce}'.encode()
    assert client(server_first.encode()) == client_final.encode()
    with pytest.raises(ScramError):     # the server has proved nothing so far
        client.check()
    assert client(server_final.encode()) == b''
    client.check()
    assert client(b'more') is None      # nothing may follow
    with pytest.raises(ScramError):
        client.check()


@pytest.mark.parametrize('server_first', [
    b'',
    b'\xff',
    b'r=cnonce,s=QSXCR+Q6sek8bf92,i=4096',              # nothing added to nonce
    b'r=other,s=QSXCR+Q6sek8bf92,i=4096',               # not our nonce
    b'r=cnonceX,s=QSXCR+Q6sek8bf92,i=1',                # too few iterations
    b'r=cnonceX,s=QSXCR+Q6sek8bf92,i=99999999999',      # denial of service
    b'r=cnonceX,s=QSXCR+Q6sek8bf92,i=x',
    b'r=cnonceX,s=!,i=4096',
    b'r=cnonceX,i=4096',
    b'm=ext,r=cnonceX,s=QSXCR+Q6sek8bf92,i=4096',       # mandatory extension
])
def test_bad_server_first(server_first):
    client = ScramClient('SCRAM-SHA-256', 'user', 'pencil', nonce='cnonce')
    client(b'')
    assert client(server_first) is None
    with pytest.raises(ScramError):
        client.check()


@pytest.mark.parametrize('server_final', [
    b'', b'v=AAAA', b'v=!', b'e=invalid-proof'])
def test_bad_server_final(server_final):
    mech, nonce, server_first = RFC_EXAMPLES[1][:3]
    client = ScramClient(mech, 'user', 'pencil', nonce=nonce)
    client(b'')
    client(server_first.encode())
    assert client(server_final) is None
    with pytest.raises(ScramError):
        client.check()


def test_username_escaping():
    client = ScramClient('SCRAM-SHA-256', 'a=b,c', 'x', nonce='n')
    assert client(b'') == b'n,,n=a=3Db=2Cc,r=n'


def test_saslprep():
    # RFC 4013, section 3
    assert saslprep('I\u00adX') == 'IX'
    assert saslprep('user') == 'user'
    assert saslprep('USER') == 'USER'
    assert saslprep('\u00aa') == 'a'
    assert saslprep('\u2168') == 'IX'
    assert saslprep('a\u00a0b') == 'a b'
    assert saslprep('u\u0308') == '\u00fc'
    for bad in ('\u0007', '\u06271'):
        with pytest.raises(ScramError):
            saslprep(bad)


def test_choose_mechanism():
    assert choose_mechanism(['PLAIN', 'scram-sha-1', 'SCRAM-SHA-256']) == 'SCRAM-SHA-256'
    for offered in ([], ['PLAIN', 'SCRAM-SHA-256-PLUS']):
        with pytest.raises(ScramError):
            choose_mechanism(offered)


def b64(s):
    return base64.b64encode(s.encode()).decode()


def scram_server(client_first, password=PASSWORD):
    """Return server-first and a function that checks client-final and returns
    server-final (SCRAM-SHA-256)."""
    def mac(key, msg):
        return hmac.new(key, msg.encode(), 'sha256').digest()
    bare = client_first[len('n,,'):]
    assert client_first == 'n,,' + bare
    nonce = re.match(f'n={USER},r=(.+)$', bare).group(1) + 'server'
    server_first = f"r={nonce},s={b64('salt')},i=4096"
    salted = hashlib.pbkdf2_hmac('sha256', password.encode(), b'salt', 4096)

    def finish(client_final):
        without_proof, proof = client_final.rsplit(',p=', 1)
        assert without_proof == f'c=biws,r={nonce}'
        auth_message = f'{bare},{server_first},{without_proof}'
        client_key = mac(salted, 'Client Key')
        signature = mac(hashlib.sha256(client_key).digest(), auth_message)
        if password == PASSWORD:
            assert base64.b64decode(proof) == bytes(
                a ^ b for a, b in zip(client_key, signature))
        return 'v=' + base64.b64encode(
            mac(mac(salted, 'Server Key'), auth_message)).decode()
    return server_first, finish


def start_getmail(tmpdir, retriever_type, mock_tcp, extra='use_scram = True'):
    mock_tcp.server.settimeout(10)
    with open(f'{tmpdir}/getmailrc', 'w') as f:
        f.write(f"""[retriever]
type = {retriever_type}
server = 127.0.0.1
port = {mock_tcp.server.getsockname()[1]}
username = {USER}
password = {PASSWORD}
{extra}

[destination]
type = MDA_external
path = /bin/true
""")
    sys.argv = ['getmail', '--getmaildir', tmpdir]
    p = multiprocessing.Process(target=get_getmail, args=())
    p.start()
    return p


def read_line(mock_tcp):
    """imaplib sends a line and its CRLF separately"""
    buf = b''
    while not buf.endswith(b'\r\n'):
        data = mock_tcp.socket.recv(1024)
        assert data, f'connection closed after {buf}'
        buf += data
    return buf[:-2].decode()


def expect_b64(mock_tcp):
    return base64.b64decode(read_line(mock_tcp), validate=True).decode()


# An impostor does not know the password.  It accepts any proof, but it cannot
# calculate the server signature.
@pytest.mark.parametrize('impostor', [False, True])
def test_scram_pop3(impostor):
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        p = start_getmail(tmpdir, 'SimplePOP3Retriever', mock_tcp)
        mock_tcp.accept()
        mock_tcp.send('+OK\r\n')
        mock_tcp.expect('CAPA')
        mock_tcp.send('+OK\r\nSASL PLAIN SCRAM-SHA-1 SCRAM-SHA-256\r\n.\r\n')
        mock_tcp.expect('AUTH SCRAM-SHA-256\r\n')
        mock_tcp.send('+ \r\n')
        server_first, finish = scram_server(
            expect_b64(mock_tcp), 'guess' if impostor else PASSWORD)
        mock_tcp.send(f'+ {b64(server_first)}\r\n')
        mock_tcp.send(f'+ {b64(finish(expect_b64(mock_tcp)))}\r\n')
        if impostor:
            assert read_line(mock_tcp) == '*'
            mock_tcp.send('-ERR aborted\r\n')
        else:
            assert read_line(mock_tcp) == ''
            mock_tcp.send('+OK\r\n')
            for _ in range(2):
                mock_tcp.expect('UIDL')
                mock_tcp.send(pop3_uidl(()))
                mock_tcp.expect('LIST')
                mock_tcp.send(pop3_list(()))
            mock_tcp.expect('QUIT')
            mock_tcp.send('+OK\r\n')
        mock_tcp.close()
        p.join(20)
        assert (p.exitcode == 0) is not impostor


def imap_expect(mock_tcp, command):
    """Answer CAPABILITY until command arrives; return its tag"""
    while True:
        m = mock_tcp.expect(f'([^ ]*) (CAPABILITY|{command})')
        if m.group(2) != 'CAPABILITY':
            return m.group(1)
        mock_tcp.send('* CAPABILITY IMAP4 AUTH=PLAIN AUTH=SCRAM-SHA-1 '
                      f'AUTH=SCRAM-SHA-256\r\n{m.group(1)} OK done\r\n')


@pytest.mark.parametrize('impostor', [False, True])
def test_scram_imap(impostor):
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        p = start_getmail(tmpdir, 'SimpleIMAPRetriever', mock_tcp)
        mock_tcp.accept()
        mock_tcp.send('* OK\r\n')
        tag = imap_expect(mock_tcp, 'AUTHENTICATE SCRAM-SHA-256\r\n')
        mock_tcp.send('+ \r\n')
        server_first, finish = scram_server(
            expect_b64(mock_tcp), 'guess' if impostor else PASSWORD)
        mock_tcp.send(f'+ {b64(server_first)}\r\n')
        mock_tcp.send(f'+ {b64(finish(expect_b64(mock_tcp)))}\r\n')
        if impostor:
            assert read_line(mock_tcp) == '*'
            mock_tcp.send(f'{tag} BAD aborted\r\n')
        else:
            assert read_line(mock_tcp) == ''
            mock_tcp.send(f'{tag} OK done\r\n')
            tag = imap_expect(mock_tcp, 'EXAMINE INBOX')
            mock_tcp.send(imap_reply_examine_inbox(tag, exists=0))
            tag = mock_tcp.expect('([^ ]*) CLOSE').group(1)
            mock_tcp.send(imap_close(tag))
        tag = mock_tcp.expect('([^ ]*) LOGOUT').group(1)
        mock_tcp.send(imap_reply_logout(tag))
        mock_tcp.close()
        p.join(20)
        assert (p.exitcode == 0) is not impostor


def test_no_fallback_pop3():
    """The password must not be sent when the server does not offer SCRAM."""
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        p = start_getmail(tmpdir, 'SimplePOP3Retriever', mock_tcp)
        mock_tcp.accept()
        mock_tcp.send('+OK\r\n')
        mock_tcp.expect('CAPA')
        mock_tcp.send('+OK\r\nUSER\r\nSASL PLAIN\r\n.\r\n')
        mock_tcp.expect('RSET')
        mock_tcp.send('+OK\r\n')
        mock_tcp.expect('QUIT')
        mock_tcp.send('+OK\r\n')
        mock_tcp.close()
        p.join(20)
        assert p.exitcode == 127    # an error of this account only


@pytest.mark.parametrize(('retriever_type', 'other'), [
    ('SimplePOP3Retriever', 'use_apop'),
    ('SimplePOP3Retriever', 'use_xoauth2'),
    ('SimpleIMAPRetriever', 'use_xoauth2'),
])
def test_exclusive_options(retriever_type, other):
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        p = start_getmail(tmpdir, retriever_type, mock_tcp,
                          f'use_scram = True\n{other} = True')
        p.join(20)
        assert p.exitcode not in (0, None)
        mock_tcp.server.settimeout(0.1)
        with pytest.raises(socket.timeout):    # getmail has not even connected
            mock_tcp.accept()
