"""Tests for how main() in the getmail script turns the command line and the
configuration files into the arguments of go().

go() is replaced, so nothing is retrieved. The tests do not depend on how main()
is organized internally.
"""

import contextlib
import io
import os
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from types import SimpleNamespace

import pytest

from getmailcore import retrievers
from getmailcore.exceptions import getmailOperationError
from getmailcore.logging import Logger

SCRIPT = os.path.join(os.path.dirname(__file__), os.pardir, 'getmail')
PASSWORD = 'secret-password'


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Load the script, run main() and return what it did."""
    def run(*args, getmaildir=tmp_path, go=lambda: True, keyring=None):
        out, err = io.StringIO(), io.StringIO()
        result = SimpleNamespace(accounts=None, idle=None, only=None, code=0)

        def fake_go(configs, idle_mailbox, only_account=None):
            result.accounts = [
                SimpleNamespace(name=name, retriever=retriever, filters=filters,
                                destination=destination, options=options)
                for name, retriever, filters, destination, options in configs]
            result.idle = idle_mailbox
            result.only = only_account
            return go()

        if getmaildir is not None:
            args = ('--getmaildir', str(getmaildir), *args)
        monkeypatch.setattr(sys, 'argv', ['getmail', *args])
        Logger.clearhandlers()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            spec = spec_from_loader('getmail', SourceFileLoader('getmail', SCRIPT))
            getmail = module_from_spec(spec)
            spec.loader.exec_module(getmail)
            getmail.go = fake_go
            getmail.keyring = keyring
            try:
                getmail.main()
            except SystemExit as o:
                result.code = o.code or 0
        Logger.clearhandlers()
        result.out, result.err = out.getvalue(), err.getvalue()
        result.defaults = getmail.options_defaults
        return result
    return run


def rc(options='', retriever='', type='SimpleIMAPRetriever', username='user',
       rest=''):
    """Return the content of a configuration file."""
    return (f'[retriever]\ntype = {type}\nserver = mail.example.org\n'
            f'username = {username}\npassword = {PASSWORD}\n{retriever}\n'
            f'[destination]\ntype = MDA_external\npath = /bin/true\n'
            f'[options]\n{options}\n{rest}')


@pytest.fixture
def configure(tmp_path):
    def configure(content=None, name='getmailrc', **kwargs):
        (tmp_path / name).write_text(rc(**kwargs) if content is None else content)
    return configure


def names(result):
    return [account.name for account in result.accounts]


# Options: default < configuration file < command line

def test_defaults(run, configure):
    configure()
    result = run()
    [account] = result.accounts
    assert {'rcfile': 'getmailrc', **account.options} == result.defaults
    assert (result.code, result.idle, result.only) == (0, None, None)


def test_dangerous_defaults(run, configure):
    configure()
    options = run().accounts[0].options
    assert options['delete'] is False
    assert options['delete_after'] == options['delete_bigger_than'] == 0


@pytest.mark.parametrize(('name', 'text', 'value'), [
    *((name, text, value)
      for name in ('read_all', 'delete', 'delivered_to', 'received',
                   'message_log_verbose', 'message_log_syslog', 'fingerprint',
                   'to_oldmail_on_each_mail', 'only_oldmail_file',
                   'skip_imap_fetch_size', 'mark_read')
      for text, value in (('true', True), ('no', False))),
    *((name, '7', 7)
      for name in ('delete_after', 'delete_bigger_than', 'max_message_size',
                   'max_messages_per_session', 'max_bytes_per_session')),
    ('verbose', '0', 0),
    ('verbose', '2', 2),
    ('verbose', '9', 2),
])
def test_option_from_file(run, configure, name, text, value):
    configure(options=f'{name} = {text}')
    assert run().accounts[0].options[name] == value


@pytest.mark.parametrize(('args', 'name', 'value'), [
    (['-d'], 'delete', True),
    (['--delete'], 'delete', True),
    (['-l'], 'delete', False),
    (['--dont-delete'], 'delete', False),
    (['-a'], 'read_all', True),
    (['--all'], 'read_all', True),
    (['-n'], 'read_all', False),
    (['--new'], 'read_all', False),
    (['-q'], 'verbose', 0),
    (['--quiet'], 'verbose', 0),
    (['-v'], 'verbose', 1),
    (['-vv'], 'verbose', 2),
    (['-vvv'], 'verbose', 2),
    (['--fingerprint'], 'fingerprint', True),
    (['--to-oldmail-on-each-mail'], 'to_oldmail_on_each_mail', True),
    (['--only-oldmail-file'], 'only_oldmail_file', True),
    (['--mark-read'], 'mark_read', True),
])
def test_command_line_overrides_file(run, configure, args, name, value):
    if name == 'verbose':
        in_file = 0 if value else 2
    else:
        in_file = not value
    configure(options=f'{name} = {in_file}')
    assert run().accounts[0].options[name] == in_file
    assert run(*args).accounts[0].options[name] == value


@pytest.mark.parametrize(('args', 'delete'), [(['-d', '-l'], False),
                                              (['-l', '-d'], True)])
def test_last_argument_wins(run, configure, args, delete):
    configure()
    assert run(*args).accounts[0].options['delete'] is delete


def test_options_of_one_file_do_not_affect_another(run, configure):
    configure(name='a', options='delete = true\ndelete_after = 3\nverbose = 2')
    configure(name='b')
    first, second = run('-r', 'a', '-r', 'b').accounts
    assert (first.options['delete'], first.options['delete_after'],
            first.options['verbose']) == (True, 3, 2)
    assert (second.options['delete'], second.options['delete_after'],
            second.options['verbose']) == (False, 0, 1)


def test_command_line_applies_to_all_files(run, configure):
    configure(name='a', options='delete = true')
    configure(name='b', options='delete = false')
    accounts = run('-r', 'a', '-r', 'b', '--dont-delete').accounts
    assert [account.options['delete'] for account in accounts] == [False, False]


@pytest.mark.parametrize('args', [[], ['--quiet']])
def test_unknown_option_is_reported_but_ignored(run, configure, args):
    configure(options='deleted = true\ndelete_after = 3\nserver = x')
    result = run(*args)
    assert result.code == 0
    assert result.accounts[0].options['delete'] is False
    assert result.accounts[0].options['delete_after'] == 3
    assert 'unknown option "deleted"' in result.err
    assert 'unknown option "server"' in result.err
    assert 'delete_after' not in result.err


def test_known_options_are_not_reported(run, configure, tmp_path):
    # also not what is inherited from [DEFAULT]
    configure(name='rc', options=(
        'Delete = true\nverbose = 1\nmark_read = false\nmessage_log = '
        f'{tmp_path}/log'), rest='[DEFAULT]\nsomething = 1\n')
    assert run('-r', 'rc').err == ''


# IMAP search and flags. What they mean for POP3 is not tested here.

@pytest.mark.parametrize(('options', 'args', 'search', 'flags'), [
    ('', [], 'ALL', None),
    ('', ['-m'], '(UNSEEN)', r'(\SEEN)'),
    ('mark_read = true', [], '(UNSEEN)', r'(\SEEN)'),
    ('', ['-s,'], '(UNSEEN)', r'(\Seen)'),
    ('', ['-s', 'FLAGGED'], '(FLAGGED)', None),
    ('', ['-s', 'FLAGGED', '-s', ',Answered'], '(FLAGGED)', r'(\Answered)'),
    ('', ['-m', '-s,Answered'], '(UNSEEN)', r'(\Answered \SEEN)'),
])
def test_imap_search_and_flags(run, configure, options, args, search, flags):
    configure(options=options)
    [account] = run(*args).accounts
    conf = account.retriever.conf
    assert (conf['imap_search'] or 'ALL') == search
    assert (conf['imap_on_delete'] or None) == flags
    # required, so that go() sets the flags
    assert account.options['delete'] is (flags is not None)


def test_search_overrides_file(run, configure):
    configure(retriever='imap_search = ANSWERED\nimap_on_delete = (\\Flagged)')
    conf = run().accounts[0].retriever.conf
    assert (conf['imap_search'], conf['imap_on_delete']) == ('ANSWERED', r'(\Flagged)')
    conf = run('-s', 'UNSEEN', '-s,Seen').accounts[0].retriever.conf
    assert (conf['imap_search'], conf['imap_on_delete']) == ('(UNSEEN)', r'(\Seen)')


# Retriever, destination and filters

def test_sections(run, configure):
    configure(type='SimplePOP3Retriever', retriever='port = 1234', rest=(
        '[filter-2]\ntype = Filter_classifier\npath = /bin/echo\n'
        '[filter-1]\ntype = Filter_external\npath = /bin/cat\n'))
    [account] = run().accounts
    assert type(account.retriever).__name__ == 'SimplePOP3Retriever'
    assert account.retriever.conf['server'] == 'mail.example.org'
    assert account.retriever.conf['port'] == 1234
    assert account.retriever.conf['password'] == PASSWORD
    assert type(account.destination).__name__ == 'MDA_external'
    assert account.destination.conf['path'] == '/bin/true'
    # sorted by name, not by the position in the file
    assert [f.conf['path'] for f in account.filters] == ['/bin/cat', '/bin/echo']


def test_netrc(run, configure, tmp_path):
    netrc = tmp_path / 'netrc'
    netrc.write_text('machine mail.example.org login netrc-user password netrc-pw\n')
    netrc.chmod(0o600)
    configure(name='rc', options=f'use_netrc = true\nnetrc_file = {netrc}')
    conf = run('-r', 'rc').accounts[0].retriever.conf
    assert (conf['username'], conf['password']) == ('netrc-user', 'netrc-pw')


def test_message_log(run, configure, tmp_path):
    configure(name='rc', options=f'message_log = {tmp_path}/log')
    run('-r', 'rc').accounts[0].options['logfile'].write('entry')
    assert 'entry' in (tmp_path / 'log').read_text()


def test_failed_retriever_is_skipped(run, configure, monkeypatch):
    configure(name='bad', username='bad')
    configure(name='good')
    original = retrievers.SimpleIMAPRetriever.checkconf

    def checkconf(self):
        if self.conf['username'] == 'bad':
            raise getmailOperationError('no such host')
        original(self)
    monkeypatch.setattr(retrievers.SimpleIMAPRetriever, 'checkconf', checkconf)
    result = run('-r', 'bad', '-r', 'good')
    assert names(result) == ['good']
    assert 'no such host' in result.err


# Finding the configuration

def test_only_getmailrc_by_default(run, configure):
    configure()
    configure(name='other')
    assert names(run()) == ['getmailrc']


def test_rcfiles_in_given_order(run, configure):
    for name in ('getmailrc', 'a', 'b'):
        configure(name=name)
    assert names(run('-r', 'b', '--rcfile', 'a')) == ['b', 'a']


def test_all_files_without_getmailrc(run, configure, tmp_path):
    for name in ('a', 'b'):
        configure(name=name)
    for name in ('oldmail-x', '.hidden', 'a~', 'a#', 'a.bak', 'a.swp', 'a.json'):
        configure('not a configuration', name=name)
    (tmp_path / 'directory').mkdir()
    assert sorted(names(run())) == ['a', 'b']


def test_absolute_rcfile(run, tmp_path):
    (tmp_path / 'data').mkdir()
    (tmp_path / 'rc').write_text(rc())
    result = run('-r', str(tmp_path / 'rc'), getmaildir=tmp_path / 'data')
    assert names(result) == ['rc']
    assert result.accounts[0].retriever.conf['getmaildir'] == str(tmp_path / 'data')


@pytest.mark.parametrize(('existing', 'xdg', 'expected'), [
    (['.getmail'], None, '.getmail'),
    (['.config/getmail'], None, '.config/getmail'),
    (['.getmail', '.config/getmail'], None, '.config/getmail'),
    (['.getmail', '.config/getmail', 'xdg/getmail'], 'xdg', 'xdg/getmail'),
    (['.getmail', '.config/getmail'], 'xdg', '.getmail'),
])
def test_default_getmaildir(run, tmp_path, monkeypatch, existing, xdg, expected):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('XDG_CONFIG_HOME', raising=False)
    if xdg:
        monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / xdg))
    for name in existing:
        (tmp_path / name).mkdir(parents=True)
        (tmp_path / name / 'getmailrc').write_text(rc())
    [account] = run(getmaildir=None).accounts
    assert account.retriever.conf['getmaildir'] == str(tmp_path / expected)


def test_getmaildir_with_variable(run, configure, tmp_path, monkeypatch):
    configure()
    monkeypatch.setenv('MAILCONF', str(tmp_path))
    assert names(run(getmaildir='$MAILCONF')) == ['getmailrc']


# Other arguments of go()

@pytest.mark.parametrize(('args', 'idle'), [
    ([], None), (['--idle', 'INBOX'], 'INBOX'), (['--idle='], '')])
def test_idle(run, configure, args, idle):
    configure()
    assert run(*args).idle == idle


def test_only_account(run, configure):
    configure()
    assert run('-o', 'a', '--only-account', 'b').only == ['a', 'b']


# Errors and exit codes

# logfile.__del__() complains if the file could not be opened
@pytest.mark.filterwarnings('ignore::pytest.PytestUnraisableExceptionWarning')
@pytest.mark.parametrize(('content', 'message'), [
    (rc(options='delete = maybe'), 'delete must be boolean'),
    (rc(options='delete_after = soon'), 'delete_after must be integer'),
    (rc(options='message_log = /nonexistent/log'), '/nonexistent/log'),
    (rc().replace('server', 'sever'), 'server'),
    (rc(retriever='use_xoauth2 = maybe'), 'maybe'),
    (rc().replace('type = MDA_external', ''), 'missing option'),
    (rc().replace('[destination]', '[target]'), 'missing section'),
    (rc() + '[options]\n', 'incorrect'),
    ('no section', 'incorrect'),
    ('', 'missing section'),
], ids=['bool', 'int', 'message_log', 'server', 'retriever bool', 'type', 'destination',
        'duplicate section', 'no section', 'empty'])
def test_configuration_error(run, configure, content, message):
    configure(name='good')
    configure(content, name='broken')
    result = run('-r', 'good', '-r', 'broken')
    # The accounts before the broken one are not processed either
    assert (result.code, result.accounts) == (2, None)
    assert 'Configuration error' in result.err
    assert 'broken' in result.err
    assert message in result.err


@pytest.mark.parametrize('args', [
    ['unknown'], ['-r', 'missing'], ['-r', 'directory']])
def test_wrong_arguments(run, configure, tmp_path, args):
    configure()
    (tmp_path / 'directory').mkdir()
    result = run(*args)
    assert (result.code, result.accounts) == (3, None)
    assert args[-1] in result.err


@pytest.mark.parametrize('getmaildir', ['missing', 'file'])
def test_unusable_getmaildir(run, tmp_path, getmaildir):
    (tmp_path / 'file').write_text('')
    result = run(getmaildir=tmp_path / getmaildir)
    assert (result.code, result.accounts) == (3, None)
    assert getmaildir in result.err


def test_no_default_getmaildir(run, tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('XDG_CONFIG_HOME', raising=False)
    result = run(getmaildir=None)
    assert (result.code, result.accounts) == (3, None)


def raises(error):
    def go():
        raise error
    return go


@pytest.mark.parametrize(('go', 'code'), [
    (lambda: True, 0),
    (lambda: False, 127),
    (raises(KeyboardInterrupt()), 0),
    (raises(getmailOperationError('failed')), 3),
    (raises(RuntimeError('bug')), 4),
])
def test_exit_code(run, configure, go, code):
    configure()
    assert run(go=go).code == code


# Output

def test_dump(run, configure):
    configure(name='a', options='delete = true\nverbose = 0', rest=(
        '[filter]\ntype = Filter_external\npath = /bin/cat\n'))
    configure(name='b', username='other')
    result = run('--dump', '-r', 'a', '-r', 'b')
    # nothing is retrieved
    assert (result.code, result.accounts) == (0, None)
    first, second = result.out.split('getmail configuration:')[1:]
    for text in ('SimpleIMAPRetriever', 'username="user"', 'Filter_external',
                 'MDA_external', 'delete : True', 'verbose : 0'):
        assert text in first
    for text in ('username="other"', 'delete : False', 'verbose : 1'):
        assert text in second
    assert 'Filter_external' not in second


@pytest.mark.parametrize('args', [['--dump'], ['--trace'], ['--dump', '--trace']])
def test_password_is_not_shown(run, configure, args):
    configure()
    result = run(*args)
    assert result.code == 0
    assert 'user' in result.out
    assert PASSWORD not in result.out + result.err


def test_trace_shows_debug_output(run, configure):
    configure()
    assert 'parsed options' not in run().out
    assert 'parsed options' in run('--trace').out


def test_quiet_shows_only_warnings(run, configure):
    configure()

    def go():
        Logger.info('some information\n')
        Logger.warning('some warning\n')
        return True
    result = run('-q', go=go)
    assert result.out == ''
    assert result.err == 'some warning\n'


@pytest.mark.parametrize('retriever', ['', 'password_command = ("echo", "from-command")'])
def test_store_password_in_keyring(run, configure, retriever):
    stored = []
    keyring = SimpleNamespace(set_password=lambda *args: stored.append(args))
    content = rc(retriever=retriever)
    if retriever:
        content = content.replace(f'password = {PASSWORD}\n', '')
    configure(content)
    result = run('--store-password-in-keyring', keyring=keyring)
    assert (result.code, result.accounts) == (0, None)
    assert stored == [('mail.example.org', 'user',
                       'from-command' if retriever else PASSWORD)]
