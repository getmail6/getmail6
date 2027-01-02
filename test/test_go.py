"""Tests for the decisions of go() in the getmail script.

They call go() with a fake retriever and a fake destination, and check only
what happens to the messages: retrieved, delivered, remembered as seen, deleted.
They do not depend on how go() is organized internally.
"""

import imaplib
import os
import poplib
import socket
import time
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from types import SimpleNamespace

import pytest

from getmailcore.exceptions import (
    getmailConfigurationError,
    getmailCredentialError,
    getmailDeliveryError,
    getmailFilterError,
    getmailLoginRefusedError,
    getmailMailboxSelectError,
    getmailOperationError,
    getmailRetrievalError,
)

SCRIPT = os.path.join(os.path.dirname(__file__), os.pardir, 'getmail')
DAY = 86400


@pytest.fixture
def getmail():
    spec = spec_from_loader('getmail', SourceFileLoader('getmail', SCRIPT))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    module.log.clearhandlers()
    return module


class FakeRetriever:
    """A mailbox on a server.

    messages: {msgid: size}
    seen: {msgid: days since the message was first seen}
    errors: {method name or msgid: exception to raise}
    """

    supports_idle = False

    def __init__(self, messages, seen=None, errors=None, mailboxes=(None,)):
        self.messages = messages
        self.oldmail = {msgid: int(time.time()) - days * DAY
                        for msgid, days in (seen or {}).items()}
        self.errors = errors or {}
        self.mailboxes = mailboxes
        self.conf = {'username': 'user'}
        self.retrieved = []
        self.remembered = []
        self.deleted = []
        self.calls = []

    def _call(self, name):
        self.calls.append(name)
        if name in self.errors:
            raise self.errors[name]

    def initialize(self, options):
        self._call('initialize')

    def select_mailbox(self, mailbox):
        self._call('select_mailbox')
        if mailbox in self.errors:
            raise self.errors[mailbox]

    def abort(self):
        self._call('abort')

    def quit(self):
        self._call('quit')

    def __len__(self):
        return len(self.messages)

    def __iter__(self):
        return iter(self.messages)

    def getmsgsize(self, msgid):
        return self.messages[msgid]

    def getmsg(self, msgid):
        if msgid in self.errors:
            raise self.errors[msgid]
        self.retrieved.append(msgid)
        return SimpleNamespace(msgid=msgid, sender='from@example.com',
                               recipient=None)

    def delivered(self, msgid):
        self.remembered.append(msgid)

    def delmsg(self, msgid):
        self.deleted.append(msgid)
        return True


class FakeDestination:
    def __init__(self, errors=None):
        self.errors = errors or {}
        self.delivered = []

    def retriever_info(self, retriever):
        pass

    def deliver_message(self, msg, delivered_to, received):
        if msg.msgid in self.errors:
            raise self.errors[msg.msgid]
        self.delivered.append(msg.msgid)
        return 'fake destination'


class FakeFilter:
    """Drops the given messages, or raises an error for them."""

    def __init__(self, drop=(), errors=None):
        self.drop = drop
        self.errors = errors or {}
        self.passed = []

    def filter_message(self, msg, retriever):
        if msg.msgid in self.errors:
            raise self.errors[msg.msgid]
        if msg.msgid in self.drop:
            return None
        self.passed.append(msg.msgid)
        return msg


@pytest.fixture
def run(getmail):
    """Run go() for one account and return (success, destination)."""
    def run(retriever, destination=None, filters=(), **options):
        destination = destination or FakeDestination()
        account = make_account(getmail, retriever, destination, filters, **options)
        return getmail.go([account], None), destination
    return run


def make_account(getmail, retriever, destination, filters=(), **options):
    assert set(options) <= set(getmail.options_defaults)
    # like most configurations, but unlike the default, retrieve only new messages
    options = {**getmail.options_defaults, 'read_all': False, **options}
    return ('getmailrc', retriever, list(filters), destination, options)


# One message of 100 bytes. "days" is how long ago it was first seen, None if new.
@pytest.mark.parametrize(('days', 'options', 'retrieved', 'deleted'), [
    # retrieve?
    (None, {}, True, False),
    (0, {}, False, False),
    (0, {'read_all': True}, True, False),
    (None, {'max_message_size': 100}, True, False),
    (None, {'max_message_size': 99}, False, False),
    (0, {'max_message_size': 99, 'read_all': True}, False, False),
    (None, {'max_bytes_per_session': 100}, True, False),
    (None, {'max_bytes_per_session': 99}, False, False),
    # delete
    (None, {'delete': True}, True, True),
    (0, {'delete': True}, False, True),
    (0, {'delete': True, 'read_all': True}, True, True),
    # delete_after counts from the day the message was first seen
    (None, {'delete_after': 3}, True, False),
    (2, {'delete_after': 3}, False, False),
    (3, {'delete_after': 3}, False, True),
    (4, {'delete_after': 3}, False, True),
    (2, {'delete_after': 3, 'delete': True}, False, True),
    # delete_bigger_than
    (None, {'delete_bigger_than': 99}, True, True),
    (None, {'delete_bigger_than': 100}, True, False),
    (0, {'delete_bigger_than': 99}, False, True),
    (0, {'delete_bigger_than': 100}, False, False),
    (2, {'delete_bigger_than': 100, 'delete_after': 3}, False, False),
    # never delete a message that was not retrieved, now or earlier
    (None, {'max_message_size': 99, 'delete': True}, False, False),
    (None, {'max_message_size': 99, 'delete_bigger_than': 50}, False, False),
    (None, {'max_bytes_per_session': 99, 'delete': True}, False, False),
    (0, {'max_message_size': 99, 'delete': True}, False, True),
])
def test_retrieve_and_delete(run, days, options, retrieved, deleted):
    retriever = FakeRetriever({'a': 100}, {} if days is None else {'a': days})
    success, destination = run(retriever, **options)
    assert success
    assert retriever.retrieved == (['a'] if retrieved else [])
    assert destination.delivered == retriever.retrieved
    assert retriever.remembered == retriever.retrieved
    assert retriever.deleted == (['a'] if deleted else [])
    assert retriever.calls[-1] == 'quit'
    assert 'abort' not in retriever.calls


@pytest.mark.parametrize('days', [None, 0, 9])
def test_only_oldmail_file_only_remembers(run, days):
    retriever = FakeRetriever({'a': 100}, {} if days is None else {'a': days})
    success, destination = run(retriever, only_oldmail_file=True, read_all=True,
                               delete=True, delete_after=3, delete_bigger_than=1)
    assert success
    assert retriever.remembered == ['a']
    assert retriever.retrieved == destination.delivered == retriever.deleted == []


def test_max_messages_per_session(run):
    retriever = FakeRetriever({'old': 1, 'a': 1, 'b': 1, 'c': 1}, {'old': 0})
    success, destination = run(retriever, max_messages_per_session=2, delete=True)
    assert success
    # a message that is only skipped does not count
    assert destination.delivered == retriever.remembered == ['a', 'b']
    assert retriever.deleted == ['old', 'a', 'b']
    assert retriever.calls[-1] == 'quit'


def test_max_bytes_per_session(run):
    retriever = FakeRetriever({'a': 60, 'too big': 50, 'fits': 40, 'c': 1})
    success, destination = run(retriever, max_bytes_per_session=100, delete=True)
    assert success
    assert destination.delivered == ['a', 'fits']
    assert retriever.remembered == retriever.deleted == ['a', 'fits']


# Everything that could delete a message
DELETE_ALL = {'read_all': True, 'delete': True, 'delete_after': 1,
              'delete_bigger_than': 1}


@pytest.mark.parametrize('days', [None, 9])
@pytest.mark.parametrize('error', [getmailDeliveryError, getmailFilterError,
                                   getmailRetrievalError,
                                   getmailConfigurationError])
def test_failed_message_is_kept(run, error, days):
    """It is neither deleted nor remembered, and the next one is processed."""
    errors = {'bad': error('failed')}
    retriever = FakeRetriever({'bad': 100, 'good': 100},
                              {} if days is None else {'bad': days})
    destination = FakeDestination()
    filters = []
    if error is getmailDeliveryError:
        destination.errors = errors
    elif error is getmailFilterError:
        filters = [FakeFilter(errors=errors)]
    else:
        retriever.errors = errors
    success, _ = run(retriever, destination, filters, **DELETE_ALL)
    assert not success
    assert destination.delivered == ['good']
    assert retriever.remembered == retriever.deleted == ['good']
    assert retriever.calls[-1] == 'quit'
    assert 'abort' not in retriever.calls


def test_expired_access_token_ends_the_mailbox(run):
    retriever = FakeRetriever(
        {'a': 1, 'b': 1, 'c': 1},
        errors={'b': getmailRetrievalError('AccessTokenExpired')})
    success, destination = run(retriever, delete=True)
    assert success
    assert destination.delivered == retriever.deleted == ['a']


def test_dropped_message_counts_as_delivered(run):
    retriever = FakeRetriever({'spam': 1, 'ham': 1})
    second = FakeFilter()
    success, destination = run(retriever, delete=True,
                               filters=[FakeFilter(drop=['spam']), second])
    assert success
    assert second.passed == destination.delivered == ['ham']
    assert retriever.remembered == retriever.deleted == ['spam', 'ham']


def test_dropped_message_is_kept_without_delete(run):
    retriever = FakeRetriever({'spam': 1})
    success, _ = run(retriever, filters=[FakeFilter(drop=['spam'])])
    assert success
    assert retriever.remembered == ['spam']
    assert retriever.deleted == []


def test_unselectable_mailbox_is_skipped(run):
    retriever = FakeRetriever({'a': 1}, mailboxes=('missing', 'INBOX'),
                              errors={'missing': getmailMailboxSelectError('no')})
    success, destination = run(retriever)
    assert not success
    assert destination.delivered == ['a']


@pytest.mark.parametrize(('error', 'expected_success'), [
    (socket.timeout('timed out'), False),
    (socket.gaierror(-2, 'Name or service not known'), False),
    (ConnectionResetError(104, 'Connection reset by peer'), False),
    (poplib.error_proto('-ERR'), False),
    (imaplib.IMAP4.abort('BYE'), False),
    (getmailCredentialError('bad password'), False),
    (getmailOperationError('failed'), False),
    # the server may only be busy
    (getmailLoginRefusedError('too busy'), True),
])
def test_failed_account_does_not_stop_the_next(getmail, error, expected_success):
    first = FakeRetriever({'a': 1}, errors={'initialize': error})
    second = FakeRetriever({'b': 1})
    destination = FakeDestination()
    success = getmail.go([make_account(getmail, first, destination),
                          make_account(getmail, second, destination)], None)
    assert success is expected_success
    assert 'abort' in first.calls
    assert destination.delivered == ['b']


def test_connection_lost_between_messages(run):
    retriever = FakeRetriever({'a': 1, 'b': 1, 'c': 1},
                              errors={'b': socket.timeout('timed out')})
    success, destination = run(retriever, delete=True)
    assert not success
    assert destination.delivered == retriever.deleted == ['a']
    assert 'abort' in retriever.calls


def test_ctrl_c_ends_only_the_current_account(getmail):
    first = FakeRetriever({'a': 1, 'b': 1}, errors={'b': KeyboardInterrupt()})
    second = FakeRetriever({'c': 1})
    destination = FakeDestination()
    assert getmail.go([make_account(getmail, first, destination),
                       make_account(getmail, second, destination)], None)
    # not aborted, so that quit() saves what was already delivered
    assert first.calls[-1] == 'quit'
    assert 'abort' not in first.calls
    assert destination.delivered == ['a', 'c']


def test_ctrl_c_during_retrieval_ends_idle_mode(getmail):
    # also SIGTERM, which getmail converts to KeyboardInterrupt
    retriever = FakeRetriever({'a': 1, 'b': 1}, errors={'b': KeyboardInterrupt()})
    retriever.supports_idle = True
    retriever.close_mailbox = lambda: pytest.fail('goes back to IDLE')
    assert getmail.go([make_account(getmail, retriever, FakeDestination())], 'INBOX')
    assert retriever.remembered == ['a']
    assert retriever.calls[-1] == 'quit'


def test_unexpected_error_is_not_hidden(run):
    retriever = FakeRetriever({'a': 1})
    destination = FakeDestination(errors={'a': RuntimeError('bug')})
    with pytest.raises(RuntimeError):
        run(retriever, destination, delete=True)
    assert retriever.remembered == retriever.deleted == []


def test_error_during_quit(run):
    retriever = FakeRetriever({'a': 1}, errors={'quit': getmailOperationError('no')})
    success, destination = run(retriever)
    assert not success
    assert destination.delivered == ['a']


@pytest.mark.parametrize('option', ['max_message_size', 'max_bytes_per_session',
                                    'delete_bigger_than'])
def test_size_options_need_the_size(run, option):
    retriever = FakeRetriever({'a': 1})
    _, destination = run(retriever, skip_imap_fetch_size=True, **{option: 100})
    assert retriever.calls == destination.delivered == []


def test_only_account(getmail):
    first, second = FakeRetriever({'a': 1}), FakeRetriever({'b': 1})
    second.conf = {'username': 'other'}
    destination = FakeDestination()
    assert getmail.go([make_account(getmail, first, destination),
                       make_account(getmail, second, destination)], None, ['other'])
    assert first.calls == []
    assert destination.delivered == ['b']


def test_idle_needs_delete_or_only_new_messages(getmail):
    retriever = FakeRetriever({'a': 1})
    account = make_account(getmail, retriever, FakeDestination(), read_all=True)
    getmail.go([account], 'INBOX')
    assert retriever.calls == []


# The decision functions. The tests above cover the same decisions through go().

OLD = 1_000_000_000
NOW = OLD + 3 * DAY


def options_with(getmail, options):
    return {**getmail.options_defaults, 'read_all': False, **options}


@pytest.mark.parametrize(('timestamp', 'bytes_retrieved', 'options', 'reason'), [
    (None, 0, {}, None),
    (OLD, 0, {}, 'seen'),
    (OLD, 0, {'read_all': True}, None),
    (None, 0, {'only_oldmail_file': True}, 'only oldmail file option'),
    (None, 0, {'max_message_size': 100}, None),
    (None, 0, {'max_message_size': 99}, 'oversized'),
    (None, 50, {'max_bytes_per_session': 150}, None),
    (None, 51, {'max_bytes_per_session': 150}, 'would surpass max_bytes_per_session'),
])
def test_decide_retrieve(getmail, timestamp, bytes_retrieved, options, reason):
    retrieve, actual_reason = getmail.decide_retrieve(
        options_with(getmail, options), 100, timestamp, bytes_retrieved)
    assert retrieve is (reason is None)
    if not retrieve:
        assert actual_reason == reason


@pytest.mark.parametrize('read_all', [False, True])
@pytest.mark.parametrize('delete', [False, True])
@pytest.mark.parametrize('delete_after', [0, 1])
@pytest.mark.parametrize('delete_bigger_than', [0, 1])
def test_decide_delete_keeps_what_was_not_retrieved(
        getmail, read_all, delete, delete_after, delete_bigger_than):
    """No combination of options may delete a message that is only on the server."""
    options = options_with(getmail, {
        'read_all': read_all, 'delete': delete, 'delete_after': delete_after,
        'delete_bigger_than': delete_bigger_than})
    assert not getmail.decide_delete(options, 100, None, False, NOW)


@pytest.mark.parametrize(('timestamp', 'retrieved', 'options', 'delete'), [
    (None, True, {}, False),
    (None, True, {'delete': True}, True),
    (OLD, False, {'delete': True}, True),
    (OLD, False, {'delete_after': 3}, True),
    (OLD + 1, False, {'delete_after': 3}, False),
    (None, True, {'delete_after': 3}, False),
    (None, True, {'delete_bigger_than': 99}, True),
    (None, True, {'delete_bigger_than': 100}, False),
    (OLD, True, {'delete': True, 'only_oldmail_file': True}, False),
])
def test_decide_delete(getmail, timestamp, retrieved, options, delete):
    assert bool(getmail.decide_delete(options_with(getmail, options), 100,
                                      timestamp, retrieved, NOW)) is delete
