"""Tests for the --idle loop of go() in the getmail script.

Like test_go.py, they call go() with a fake retriever. They check what go() does
with the connection, and that every message is delivered once.
"""

import errno
import imaplib
import socket

import pytest
from test_go import FakeDestination, FakeRetriever, getmail, make_account

from getmailcore.exceptions import (
    getmailCredentialError,
    getmailDeliveryError,
    getmailLoginRefusedError,
    getmailOperationError,
    getmailRetrievalError,
    getmailSessionAbortError,
)

CTRL_C = KeyboardInterrupt()
START = ['initialize', 'select_mailbox']
IDLE = ['close_mailbox', 'go_idle']
AGAIN = ['set_new_timestamp', 'select_mailbox']
RECONNECT = ['set_new_timestamp', 'initialize', 'select_mailbox']


class IdleRetriever(FakeRetriever):
    """A server that supports IDLE.

    idle: what go_idle() does, one entry for every call. An entry is True (the
          connection still works), False (it does not), or an exception.
    arriving: {msgid: size} of the messages that arrive during every IDLE
    script: {method name: list of errors or None, one entry for every call}
    """

    def __init__(self, messages=(), idle=(CTRL_C,), arriving=(), script=None,
                 **kwargs):
        super().__init__(dict(messages), **kwargs)
        self.supports_idle = True
        self.idle = list(idle)
        self.arriving = list(arriving)
        self.script = script or {}
        self.idle_mailboxes = []

    def _call(self, name):
        assert len(self.calls) < 100, 'endless loop'
        super()._call(name)
        error = self.script[name].pop(0) if self.script.get(name) else None
        if error is not None:
            raise error

    def delivered(self, msgid):
        super().delivered(msgid)
        self.oldmail[msgid] = 1

    def close_mailbox(self):
        self._call('close_mailbox')
        self.messages = {msgid: size for msgid, size in self.messages.items()
                         if msgid not in self.deleted}

    def set_new_timestamp(self):
        self._call('set_new_timestamp')

    def go_idle(self, mailbox):
        self._call('go_idle')
        self.idle_mailboxes.append(mailbox)
        if self.arriving:
            self.messages.update(self.arriving.pop(0))
        result = self.idle.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


@pytest.fixture
def run(getmail):  # noqa: F811
    """Run go() with --idle for one account and return (success, destination)."""
    def run(retriever, idle_mailbox='INBOX', destination=None, **options):
        destination = destination or FakeDestination()
        account = make_account(getmail, retriever, destination, **options)
        return getmail.go([account], idle_mailbox), destination
    return run


def test_ctrl_c_in_idle_ends_getmail(run):
    retriever = IdleRetriever({'a': 1})
    success, destination = run(retriever)
    assert success
    assert destination.delivered == ['a']
    assert retriever.calls == [*START, *IDLE, 'quit']


def test_session_is_reused(run):
    retriever = IdleRetriever({'a': 1}, idle=[True, True, CTRL_C],
                              arriving=[{'b': 1}, {'c': 1}])
    success, destination = run(retriever)
    assert success
    assert destination.delivered == ['a', 'b', 'c']
    # only one login
    assert retriever.calls == [*START, *IDLE, *AGAIN, *IDLE, *AGAIN, *IDLE, 'quit']


def test_lost_connection_is_reopened(run):
    retriever = IdleRetriever({'a': 1}, idle=[False, True, CTRL_C],
                              arriving=[{'b': 1}, {'c': 1}])
    success, destination = run(retriever)
    assert success
    assert destination.delivered == ['a', 'b', 'c']
    assert retriever.calls == [*START, *IDLE, *RECONNECT, *IDLE, *AGAIN, *IDLE, 'quit']


def test_deleted_messages_are_removed_before_idle(run):
    retriever = IdleRetriever({'a': 1}, idle=[True, CTRL_C], arriving=[{'b': 1}])
    success, destination = run(retriever, delete=True, read_all=True)
    assert success
    # "a" would be delivered again if it still was on the server
    assert destination.delivered == retriever.deleted == ['a', 'b']


def test_limits_apply_to_every_round(run):
    retriever = IdleRetriever({'a': 1, 'b': 1, 'c': 1}, idle=[True, CTRL_C])
    success, destination = run(retriever, max_messages_per_session=2)
    assert success
    assert destination.delivered == ['a', 'b', 'c']


@pytest.mark.parametrize(('idle_mailbox', 'conf', 'expected'), [
    ('Lists', {'mailboxes': ('INBOX', 'Lists')}, 'Lists'),
    # --idle=
    ('', {}, 'INBOX'),
    ('', {'mailboxes': ()}, 'INBOX'),
    ('', {'mailboxes': ('ALL',)}, 'INBOX'),
    ('', {'mailboxes': ('Work', 'INBOX')}, 'Work'),
])
def test_idle_mailbox(run, idle_mailbox, conf, expected):
    retriever = IdleRetriever(idle=[True, CTRL_C])
    retriever.conf.update(conf)
    assert run(retriever, idle_mailbox)[0]
    assert retriever.idle_mailboxes == [expected, expected]


def test_without_idle_support_runs_once(run):
    retriever = IdleRetriever({'a': 1})
    retriever.supports_idle = False
    success, destination = run(retriever)
    assert success
    assert destination.delivered == ['a']
    assert retriever.calls == [*START, 'quit']


def test_idle_is_ignored_with_several_accounts(getmail):  # noqa: F811
    first, second = IdleRetriever({'a': 1}), IdleRetriever({'b': 1})
    destination = FakeDestination()
    assert getmail.go([make_account(getmail, first, destination),
                       make_account(getmail, second, destination)], 'INBOX')
    assert destination.delivered == ['a', 'b']
    assert first.calls == second.calls == [*START, 'quit']


def test_idle_with_delete_and_read_all(run):
    retriever = IdleRetriever({'a': 1})
    assert run(retriever, read_all=True, delete=True)[0]
    assert 'go_idle' in retriever.calls


# The server ends the session

def test_session_ended_while_it_is_reused(run):
    """Some servers end every session after some time. This is no error."""
    retriever = IdleRetriever(
        {'a': 1}, idle=[True, True, CTRL_C], arriving=[{'b': 1}, {'c': 1}],
        script={'select_mailbox': [None, getmailSessionAbortError('BYE')]})
    success, destination = run(retriever)
    assert success
    assert destination.delivered == ['a', 'b', 'c']
    assert retriever.calls == [*START, *IDLE, *AGAIN, 'abort', *START,
                               *IDLE, *AGAIN, *IDLE, 'quit']


def test_session_ended_right_after_login(run):
    """This is an error. Trying again and again would not help."""
    retriever = IdleRetriever(
        {'a': 1}, script={'select_mailbox': [getmailSessionAbortError('BYE')]})
    success, destination = run(retriever)
    assert not success
    assert destination.delivered == []
    assert retriever.calls == [*START, 'abort', 'quit']


def test_session_ended_again_after_reconnect(run):
    retriever = IdleRetriever(
        {'a': 1}, idle=[True],
        script={'select_mailbox': [None, getmailSessionAbortError('BYE'),
                                   getmailSessionAbortError('BYE')]})
    assert not run(retriever)[0]
    assert retriever.calls == [*START, *IDLE, *AGAIN, 'abort', *START, 'abort', 'quit']


def test_other_error_while_session_is_reused(run):
    retriever = IdleRetriever(
        {'a': 1}, idle=[True],
        script={'select_mailbox': [None, getmailOperationError('failed')]})
    assert not run(retriever)[0]
    assert retriever.calls == [*START, *IDLE, *AGAIN, 'abort', 'quit']


def test_session_ended_while_closing_the_mailbox(run):
    retriever = IdleRetriever(
        {'a': 1},
        script={'close_mailbox': [imaplib.IMAP4.abort('EOF')]})
    success, destination = run(retriever)
    assert success
    assert destination.delivered == ['a']
    assert retriever.calls == [*START, 'close_mailbox', *RECONNECT, *IDLE, 'quit']


def test_expired_access_token_reconnects(run):
    """initialize() gets a new token."""
    retriever = IdleRetriever({'a': 1, 'b': 1})
    getmsg = retriever.getmsg
    expired = [getmailRetrievalError('AccessTokenExpired')]

    def getmsg_once_expired(msgid):
        if msgid == 'b' and expired:
            raise expired.pop()
        return getmsg(msgid)
    retriever.getmsg = getmsg_once_expired
    success, destination = run(retriever)
    assert success
    assert destination.delivered == ['a', 'b']
    assert retriever.calls == [*START, 'close_mailbox', *RECONNECT, *IDLE, 'quit']


# Errors end the loop

@pytest.mark.parametrize('error', [
    socket.timeout('timed out'), imaplib.IMAP4.abort('BYE'),
    ConnectionResetError(errno.ECONNRESET, 'reset'),
    getmailCredentialError('bad password'), getmailOperationError('failed'),
    getmailLoginRefusedError('[UNAVAILABLE]')])
def test_error_after_reconnect_ends_getmail(run, error):
    retriever = IdleRetriever({'a': 1}, idle=[False],
                              script={'initialize': [None, error]})
    success, destination = run(retriever)
    assert not success
    assert destination.delivered == ['a']
    assert retriever.calls == [*START, *IDLE, 'set_new_timestamp',
                               'initialize', 'abort', 'quit']


def test_login_refused_at_start_ends_getmail(run):
    retriever = IdleRetriever(
        {'a': 1}, script={'initialize': [getmailLoginRefusedError('[UNAVAILABLE]')]})
    assert not run(retriever)[0]
    assert retriever.calls == ['initialize', 'abort', 'quit']


def test_failed_delivery_ends_getmail(run):
    retriever = IdleRetriever({'bad': 1, 'good': 1})
    destination = FakeDestination(errors={'bad': getmailDeliveryError('failed')})
    success, _ = run(retriever, destination=destination)
    assert not success
    assert destination.delivered == retriever.remembered == ['good']
    assert retriever.calls == [*START, 'quit']


def test_refused_idle_ends_getmail(run):
    retriever = IdleRetriever({'a': 1}, idle=[getmailOperationError('no IDLE')])
    success, destination = run(retriever)
    assert not success
    assert destination.delivered == ['a']
    assert retriever.calls == [*START, *IDLE]


def test_connection_reset_during_idle_ends_getmail(run):
    retriever = IdleRetriever({'a': 1}, idle=[
        ConnectionResetError(errno.ECONNRESET, 'reset')])
    assert run(retriever)[0]
    assert retriever.calls == [*START, *IDLE, 'quit']


def test_other_socket_error_during_idle_is_not_hidden(run):
    retriever = IdleRetriever({'a': 1}, idle=[OSError(errno.ENETDOWN, 'down')])
    with pytest.raises(OSError, match='down'):
        run(retriever)
