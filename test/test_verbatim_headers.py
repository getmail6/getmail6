import io

import pytest

from getmailcore.message import Message

# Amazon SES writes nested parts like this: the folded Content-Type line ends in a space.
# It is inside the outer message's body, so it is covered by the DKIM body hash.
NESTED = (
    b'From: a@example.com\r\n'
    b'To: b@example.com\r\n'
    b'Subject:no space after the colon\r\n'
    b'X-Long: ' + b'word ' * 30 + b'end\r\n'
    b'MIME-Version: 1.0\r\n'
    b'Content-Type: multipart/mixed; \r\n'
    b'\tboundary="outer"\r\n'
    b'\r\n'
    b'--outer\r\n'
    b'Content-Type: multipart/alternative; \r\n'
    b'\tboundary="inner"\r\n'
    b'\r\n'
    b'--inner\r\n'
    b'Content-Type: text/html; charset=UTF-8\r\n'
    b'\r\n'
    b'<p>Hello</p>\r\n'
    b'--inner--\r\n'
    b'\r\n'
    b'--outer--\r\n'
)
RETURN_PATH = b'Return-Path: <a@example.com>\n'


@pytest.mark.parametrize('passes', [1, 2])
def test_message_is_not_rewritten(passes):
    """One pass is a delivery, two are a filter followed by a delivery."""
    expected = NESTED.replace(b'\r\n', b'\n')
    out = NESTED
    for _ in range(passes):
        msg = Message(fromstring=out) if out is NESTED else Message(fromfile=io.BytesIO(out))
        msg.sender = 'a@example.com'
        out = msg.flatten(False, False)
    assert out == RETURN_PATH + expected


def test_headers_read_and_added_as_before():
    msg = Message(fromstring=NESTED)
    assert msg.content()['Subject'] == 'no space after the colon'
    assert msg.content()['From'] == 'a@example.com'
    assert msg.content().get_content_type() == 'multipart/mixed'
    msg.add_header('X-getmail-retrieved-from-mailbox', 'INBOX')
    assert b'\nX-getmail-retrieved-from-mailbox: INBOX\n' in msg.flatten(False, False)
