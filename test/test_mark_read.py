import os
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), os.pardir, 'getmail')


def configured_delete(tmp_path, monkeypatch, retriever, options, args):
    """Return the value of "delete" with which main() calls go()."""
    (tmp_path / 'getmailrc').write_text(
        f'[retriever]\ntype = {retriever}\nserver = localhost\n'
        'username = user\npassword = password\n'
        '[destination]\ntype = MDA_external\npath = /bin/true\n'
        f'[options]\n{options}\n')
    spec = spec_from_loader('getmail', SourceFileLoader('getmail', SCRIPT))
    getmail = module_from_spec(spec)
    spec.loader.exec_module(getmail)
    getmail.log.clearhandlers()
    seen = []

    def go(configs, *unused):
        seen.extend(configs)
        return True
    monkeypatch.setattr(getmail, 'go', go)
    monkeypatch.setattr(sys, 'argv',
                        ['getmail', '--getmaildir', str(tmp_path), *args])
    getmail.main()
    [(_, _, _, _, configured)] = seen
    return configured['delete']


MARK_READ = [('', ['--mark-read']), ('mark_read = true', []),
             ('', ['-s,']), ('delete = false', ['--mark-read']),
             ('', ['--mark-read', '--dont-delete'])]


@pytest.mark.parametrize(('options', 'args'), MARK_READ)
@pytest.mark.parametrize('retriever', ['SimplePOP3Retriever',
                                       'SimplePOP3SSLRetriever',
                                       'BrokenUIDLPOP3Retriever'])
def test_mark_read_does_not_delete_from_pop3(tmp_path, monkeypatch, retriever,
                                             options, args):
    # POP3 has no flags: "delete" would remove the message from the server
    assert not configured_delete(tmp_path, monkeypatch, retriever, options, args)


@pytest.mark.parametrize(('options', 'args'), MARK_READ)
def test_mark_read_sets_imap_flag(tmp_path, monkeypatch, options, args):
    assert configured_delete(tmp_path, monkeypatch, 'SimpleIMAPRetriever',
                             options, args)


def test_explicit_delete_still_deletes_from_pop3(tmp_path, monkeypatch):
    assert configured_delete(tmp_path, monkeypatch, 'SimplePOP3Retriever',
                             'delete = true', ['--mark-read'])
