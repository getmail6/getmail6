import email
import smtplib
import typing

import pytest

from getmailcore.destinations import MDA_lmtp, MDA_smtp
from getmailcore.destinations import send_message_unmangled
from getmailcore.message import Message

RAW = (
    b'From: a@example.com\r\n'
    b'To: b@example.com\r\n'
    b'Subject: test\r\n'
    b'\r\n'
    b'Hello\r\n'
    b'From here on, nothing is quoted.\r\n'
    b'>From already quoted stays as is.\r\n'
)


class FakeServer(smtplib.SMTP):
    """Real send_message(), but the bytes are captured instead of sent."""
    sent:typing.ClassVar = []

    def __init__(self, *args, **kwargs):
        pass

    def ehlo_or_helo_if_needed(self):
        pass

    def has_extn(self, opt):
        return False

    def sendmail(self, from_addr, to_addrs, msg, mail_options=(),
                 rcpt_options=()):
        FakeServer.sent.append(msg)
        return {}


class FakeMessage:
    sender = 'a@example.com'
    recipient = 'b@example.com'

    def __init__(self, raw):
        self._msg = email.message_from_bytes(raw)

    def content(self):
        return self._msg


@pytest.mark.parametrize('cls attr'.split(), [(MDA_lmtp, 'LMTP'), (MDA_smtp, 'SMTP')])
def test_from_lines_are_not_mangled(monkeypatch, cls, attr):
    FakeServer.sent = []
    monkeypatch.setattr(smtplib, attr, FakeServer)
    dest = cls(host='localhost', port=1)
    dest._deliver_message(FakeMessage(RAW), None, None)
    assert len(FakeServer.sent) == 1
    body = FakeServer.sent[0]
    assert b'\r\nFrom here on, nothing is quoted.\r\n' in body
    assert b'\r\n>From already quoted stays as is.\r\n' in body
    assert b'>From here' not in body


HEADERS = b'From: a@example.com\r\nTo: b@example.com\r\nMIME-Version: 1.0\r\n'


@pytest.mark.parametrize('raw', [
    HEADERS + b'Content-Type: multipart/mixed\r\n\r\ncaf\xc3\xa9\r\nFrom here\r\n',
    HEADERS + b'Content-Type: multipart/mixed; boundary="x"\r\n\r\ncaf\xe9\r\n',
    HEADERS + b'Content-Type: multipart/mixed; charset=utf-8\r\n\r\ncaf\xc3\xa9\r\n',
    HEADERS + (b'Content-Type: multipart/mixed; boundary="x"\r\n\r\n--x\r\n'
    b'Content-Type: multipart/alternative; boundary="y"\r\n\r\n'
    b'caf\xc3\xa9\r\n--x--\r\n'),
], ids=['no boundary', 'boundary not found', 'charset', 'nested'])
@pytest.mark.parametrize('cls attr'.split(), [(MDA_lmtp, 'LMTP'), (MDA_smtp, 'SMTP')])
def test_multipart_without_parts(monkeypatch, cls, attr, raw):
    """#315: the body is a string, with non-ASCII bytes in it"""
    FakeServer.sent = []
    monkeypatch.setattr(smtplib, attr, FakeServer)
    msg = Message(fromstring=raw)
    msg.recipient = 'b@example.com'
    cls(host='localhost', port=1)._deliver_message(msg, None, None)
    # the email package adds an empty line to the nested part, also for ASCII
    assert FakeServer.sent == [raw.replace(b'\r\n--x--', b'\r\n\r\n--x--')]


class EnvelopeServer(FakeServer):
    """Captures the envelope and bytes of every sendmail() call."""
    calls:typing.ClassVar = []

    def sendmail(self, from_addr, to_addrs, msg, mail_options=(),
                 rcpt_options=()):
        EnvelopeServer.calls.append((from_addr, list(to_addrs),
                                     tuple(mail_options), msg))
        return {}


@pytest.mark.parametrize('raw', [
    (b'From: a@example.com\r\nTo: b@example.com\r\nCc: c@example.com\r\n'
    b'Bcc: d@example.com\r\n\r\nbody\r\n'),
    (b'From: a@example.com\r\nTo: b@example.com\r\n'
    b'Resent-Date: Mon, 1 Jan 2024 00:00:00 +0000\r\n'
    b'Resent-To: r@example.com\r\nResent-Bcc: s@example.com\r\n\r\nbody\r\n'),
])
def test_same_envelope_as_send_message(raw):
    server = EnvelopeServer()
    EnvelopeServer.calls = []
    server.send_message(email.message_from_bytes(raw), 'a@example.com', None)
    send_message_unmangled(server, email.message_from_bytes(raw),
                           'a@example.com', None)
    (f1, to1, opt1, msg1), (f2, to2, opt2, msg2) = EnvelopeServer.calls
    assert (f1, to1, opt1) == (f2, to2, opt2)
    assert msg1 == msg2  # no "From " lines here, so the bytes match too
    assert b'Bcc' not in msg2
