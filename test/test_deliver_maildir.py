import os

import pytest

from getmailcore.exceptions import getmailDeliveryError
from getmailcore.utilities import deliver_maildir


def _maildir(tmp_path):
    for d in ('tmp', 'new', 'cur'):
        os.makedirs(tmp_path / d)
    return str(tmp_path)


def _delivered(maildir):
    return os.listdir(os.path.join(maildir, 'new')), os.listdir(os.path.join(maildir, 'tmp'))


def test_deliver_maildir_uses_hard_link(tmp_path):
    maildir = _maildir(tmp_path)
    deliver_maildir(maildir, b'hello\n', 'host')
    new, tmp = _delivered(maildir)
    assert len(new) == 1
    assert tmp == []


@pytest.mark.parametrize('exc', [OSError, NotImplementedError, AttributeError])
def test_deliver_maildir_falls_back_to_rename_without_hard_links(tmp_path, monkeypatch, exc):
    # e.g. Android/Termux, where os.link is not available
    def no_link(src, dst):
        raise exc('hard links not supported')

    monkeypatch.setattr(os, 'link', no_link)
    maildir = _maildir(tmp_path)
    deliver_maildir(maildir, b'hello\n', 'host')
    new, tmp = _delivered(maildir)
    assert len(new) == 1
    assert tmp == []
    with open(os.path.join(maildir, 'new', new[0]), 'rb') as f:
        assert f.read() == b'hello\n'


def test_deliver_maildir_reports_failure_when_rename_fails_too(tmp_path, monkeypatch):
    def no_link(src, dst):
        raise OSError('hard links not supported')

    def no_rename(src, dst):
        raise OSError('rename failed')

    monkeypatch.setattr(os, 'link', no_link)
    monkeypatch.setattr(os, 'rename', no_rename)
    maildir = _maildir(tmp_path)
    with pytest.raises(getmailDeliveryError):
        deliver_maildir(maildir, b'hello\n', 'host')
    new, tmp = _delivered(maildir)
    assert new == []
    assert tmp == []
