"""
pytest -s -k test_pop3
pytest -s -k test_malformed_msglist_pop3
pytest -s -k test_broken_uidl_pop3
pytest -s -k test_multidrop_pop3
pytest -s -k test_imap
pytest -s -k test_full_imap
pytest -s -k test_idle_expunge_abort_imap
pytest -s -k test_idle_session_ended_by_server_imap
"""

import multiprocessing
from importlib.util import spec_from_loader, module_from_spec
from importlib.machinery import SourceFileLoader
import sys
import tempfile
import textwrap
import glob
import socket
import os
import re
from typing import NamedTuple
import pytest
import email.message
import logging
logger = logging.getLogger(__name__)
#logger.setLevel(logging.INFO)
logger.setLevel(logging.ERROR)
handler = logging.StreamHandler()
logger.addHandler(handler)
info = logger.info

class FetchSize(NamedTuple):
    uid: int
    size: int

def pop3_uidl(uidls):
    return "\n".join(
        ("+OK Unique-IDs follow...",)
        + tuple(f"{index + 1} {uidl}" for index, uidl in enumerate(uidls))
        + (".", "")
    )

def pop3_list(sizes):
    return "\n".join(
        ("+OK {len(sizes)} messages ({sum(sizes)} octets)",)
        + tuple(f"{index + 1} {size}" for index, size in enumerate(sizes))
        + (".", "")
    )

def pop3_retr(message):
    return "\n".join((f"+OK {len(message)} octets", message, ".", ""))


def imap_reply_capability(tag):
    return f"* CAPABILITY IMAP4\r\n{tag} OK hello\r\n"


def imap_reply_login(tag):
    return f"{tag} OK [] Logged in\r\n"


def imap_reply_examine_inbox(tag, exists=1, uidvalidity=1):
    return textwrap.dedent(
        f"""\
        * {exists} EXISTS\r
        * OK [UIDVALIDITY {uidvalidity}] UIDs valid\r
        {tag} OK [READ-ONLY]\r
        """
    )


def imap_reply_fetch_s(tag, start, fetch_sizes):
    return "\r\n".join(
        tuple(
            f"* {index+start} FETCH (UID {fetch_size.uid} RFC822.SIZE {fetch_size.size})"
            for index, fetch_size in enumerate(fetch_sizes)
        )
        + (f"{tag} OK Fetch completed", "")
    )


def imap_reply_fetch_body(tag, index, uid, size=3, body="a"):
    return textwrap.dedent(
        f"""\
        * {index} FETCH (UID {uid} BODY[] {{{size}}}\r
        {body}\r
        )\r
        {tag} OK Fetch completed\r
        """
    )


def imap_reply_logout(tag):
    return textwrap.dedent(
        f"""\
        * BYE Logging out\r
        {tag} OK Logout completed.\r
        """
    )


def imap_close(tag):
    return f"{tag} OK Close completed\r\n"


class MockTCP:
    def __init__(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)

    def accept(self):
        self.socket, _ = self.server.accept()

    def send(self, buf):
        self.socket.send(buf.encode("utf8"))

    def expect(self, expr):
        buf = self.socket.recv(1024).decode("utf8")
        info(buf)
        m = re.match(expr, buf)
        assert m, f"{expr} != {buf}"
        return m

    def close(self):
        self.socket.close()


def get_getmail():
    # This is a hack because ../getmail doesn't have a .py extension and
    # cannot be normally imported
    spec = spec_from_loader("getmail", SourceFileLoader("getmail", "getmail"))
    getmail = module_from_spec(spec)
    spec.loader.exec_module(getmail)
    getmail.main()


def mbox_init(tmpdir):
    destination_path = f"{tmpdir}/inbox"
    with open(destination_path, "w") as f:
        pass
    return f"path = {destination_path}"


def maildir_init(tmpdir):
    destination_path = f"{tmpdir}/Maildir/"
    for d in ("cur", "new", "tmp"):
        os.makedirs(f"{destination_path}{d}")
    return f"path = {destination_path}"

def qmail_init(tmpdir):
    return "qmaillocal = /bin/true"

def generate_email():
    m = email.message.EmailMessage()
    m.set_content("Hello World!")
    m["Subject"] = "Hello World"
    m["From"] = "from@example.com"
    m["To"] = "to@example.com"
    m["Delivered-To"] = "to@example.com"
    return m.as_string()


def mda_external_init(tmpdir):
    return "path = /bin/true"

@pytest.mark.parametrize("destination_type,destination_init".split(','),
                         [("Mboxrd", mbox_init),
                          ("Maildir", maildir_init),
                          ("MDA_external", mda_external_init)])
def test_pop3(destination_type, destination_init):
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        sys.argv = ["getmail", "--getmaildir", tmpdir]
        with open(f"{tmpdir}/getmailrc", "w") as f:
            f.write(
                textwrap.dedent(
                    f"""
                    [retriever]
                    type = SimplePOP3Retriever
                    server = 127.0.0.1
                    port = {mock_tcp.server.getsockname()[1]}
                    username = account_name
                    password = my_mail_password

                    [destination]
                    type = {destination_type}
                    {destination_init(tmpdir)}
                    """
                )
            )
        p = multiprocessing.Process(target=get_getmail, args=())
        p.start()
        mock_tcp.accept()
        mock_tcp.send("+OK:\n")
        mock_tcp.expect("USER account_name")
        mock_tcp.send("+OK:\n")
        mock_tcp.expect("PASS my_mail_password")
        mock_tcp.send("+OK:\n")
        mock_tcp.expect("UIDL")
        uidls = (
            "293c295a-1295-4783-9340-13f5b2b02fb6",
            "528df16f-9e10-4fa1-ac4a-6f79c4773bc1",
        )
        mock_tcp.send(pop3_uidl(uidls))
        mock_tcp.expect("LIST")
        mock_tcp.send(pop3_list((1, 1)))
        mock_tcp.expect("UIDL")
        mock_tcp.send(pop3_uidl(uidls))
        mock_tcp.expect("LIST")
        mock_tcp.send(pop3_list((1, 1)))
        mock_tcp.expect("RETR 1")
        mock_tcp.send(pop3_retr(generate_email()))
        mock_tcp.expect("RETR 2")
        mock_tcp.send(pop3_retr(generate_email()))
        mock_tcp.expect("QUIT")
        mock_tcp.send("+OK:")
        mock_tcp.close()
        p.join()


def pop3_rcfile(tmpdir, name, retriever_type, mock_tcp):
    maildir = f"{tmpdir}/{name}/"
    for d in ("cur", "new", "tmp"):
        os.makedirs(f"{maildir}{d}")
    with open(f"{tmpdir}/{name}rc", "w") as f:
        f.write(
            textwrap.dedent(
                f"""
                [retriever]
                type = {retriever_type}
                server = 127.0.0.1
                port = {mock_tcp.server.getsockname()[1]}
                username = account_name
                password = my_mail_password

                [destination]
                type = Maildir
                path = {maildir}
                """
            )
        )
    return maildir


def pop3_login(mock_tcp):
    mock_tcp.accept()
    mock_tcp.send("+OK:\n")
    mock_tcp.expect("USER account_name")
    mock_tcp.send("+OK:\n")
    mock_tcp.expect("PASS my_mail_password")
    mock_tcp.send("+OK:\n")


@pytest.mark.parametrize("retriever_type,replies".split(','), [
    # UIDL line with a message number that is not a number
    ("SimplePOP3Retriever", (("UIDL", "+OK\nabc def\n.\n"),)),
    # LIST line with a size that is not a number
    ("SimplePOP3Retriever", (("UIDL", pop3_uidl(("uid-1",))),
                             ("LIST", "+OK\n1 abc\n.\n"))),
    # LIST line without a size
    ("SimplePOP3Retriever", (("UIDL", pop3_uidl(("uid-1",))),
                             ("LIST", "+OK\n1\n.\n"))),
    ("BrokenUIDLPOP3Retriever", (("LIST", "+OK\n1 abc\n.\n"),)),
    ("BrokenUIDLPOP3Retriever", (("LIST", "+OK\n1\n.\n"),)),
])
def test_malformed_msglist_pop3(retriever_type, replies):
    """A malformed UIDL/LIST response must not stop the other accounts."""
    bad_tcp = MockTCP()
    good_tcp = MockTCP()
    for mock_tcp in (bad_tcp, good_tcp):
        mock_tcp.server.settimeout(10)
    with tempfile.TemporaryDirectory() as tmpdir:
        pop3_rcfile(tmpdir, "bad", retriever_type, bad_tcp)
        good_maildir = pop3_rcfile(tmpdir, "good", "SimplePOP3Retriever", good_tcp)
        sys.argv = ["getmail", "--getmaildir", tmpdir,
                    "--rcfile", "badrc", "--rcfile", "goodrc"]
        p = multiprocessing.Process(target=get_getmail, args=())
        p.start()

        pop3_login(bad_tcp)
        for command, reply in replies:
            bad_tcp.expect(command)
            bad_tcp.send(reply)
        bad_tcp.expect("RSET")
        bad_tcp.send("+OK:\n")
        bad_tcp.expect("QUIT")
        bad_tcp.send("+OK:")
        bad_tcp.close()

        pop3_login(good_tcp)
        uidls = ("293c295a-1295-4783-9340-13f5b2b02fb6",)
        for _ in range(2):
            good_tcp.expect("UIDL")
            good_tcp.send(pop3_uidl(uidls))
            good_tcp.expect("LIST")
            good_tcp.send(pop3_list((1,)))
        good_tcp.expect("RETR 1")
        good_tcp.send(pop3_retr(generate_email()))
        good_tcp.expect("QUIT")
        good_tcp.send("+OK:")
        good_tcp.close()
        p.join()

        assert len(os.listdir(f"{good_maildir}new")) == 1
        # the failed account is reported, but not as an unhandled exception
        assert p.exitcode == 127


@pytest.mark.parametrize("destination_type,destination_init".split(','),
                         [("Mboxrd", mbox_init),
                          ("Maildir", maildir_init),
                          ("MDA_external", mda_external_init)])
def test_broken_uidl_pop3(destination_type, destination_init):
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        sys.argv = ["getmail", "--getmaildir", tmpdir]
        with open(f"{tmpdir}/getmailrc", "w") as f:
            f.write(
                textwrap.dedent(
                    f"""
                    [retriever]
                    type = BrokenUIDLPOP3Retriever
                    server = 127.0.0.1
                    port = {mock_tcp.server.getsockname()[1]}
                    username = account_name
                    password = my_mail_password

                    [destination]
                    type = {destination_type}
                    {destination_init(tmpdir)}
                    """
                )
            )
        p = multiprocessing.Process(target=get_getmail, args=())
        p.start()
        mock_tcp.accept()
        mock_tcp.send("+OK:\n")
        mock_tcp.expect("USER account_name")
        mock_tcp.send("+OK:\n")
        mock_tcp.expect("PASS my_mail_password")
        mock_tcp.send("+OK:\n")
        mock_tcp.expect("LIST")
        mock_tcp.send(pop3_list((1, 1)))
        mock_tcp.expect("LIST")
        mock_tcp.send(pop3_list((1, 1)))
        mock_tcp.expect("RETR 1")
        mock_tcp.send(pop3_retr(generate_email()))
        mock_tcp.expect("RETR 2")
        mock_tcp.send(pop3_retr(generate_email()))
        mock_tcp.expect("QUIT")
        mock_tcp.send("+OK:")
        mock_tcp.close()
        p.join()


def multidest_init(tmpdir):
    destination_paths = (f"{tmpdir}/Maildir1/", f"{tmpdir}/Maildir2/")

    for destination_path in destination_paths:
        for d in ("cur", "new", "tmp"):
            os.makedirs(f"{destination_path}{d}")

    tpl = '\', \''.join(destination_paths)
    return f"destinations = ('{tpl}')"

def multisort_init(tmpdir):
    destination_paths = (f"{tmpdir}/Maildir1/", f"{tmpdir}/Maildir2/")

    for destination_path in destination_paths:
        for d in ("cur", "new", "tmp"):
            os.makedirs(f"{destination_path}{d}")

    return textwrap.dedent(
        """\
        default = [maildir1]
        [maildir1]
        type = MDA_external
        path = /bin/true

        [maildir2]
        type = MDA_external
        path = /bin/true
        """
    )

@pytest.mark.parametrize("destination_type,destination_init".split(','),
                         [("MDA_qmaillocal", qmail_init),
                          ("MultiDestination", multidest_init),
                          ("MultiSorter", multisort_init)])
def test_multidrop_pop3(destination_type, destination_init):
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        sys.argv = ["getmail", "--getmaildir", tmpdir]
        with open(f"{tmpdir}/getmailrc", "w") as f:
            f.write(
                textwrap.dedent(
                    f"""
                    [retriever]
                    type = MultidropPOP3Retriever
                    server = 127.0.0.1
                    port = {mock_tcp.server.getsockname()[1]}
                    username = account_name
                    password = my_mail_password
                    envelope_recipient = delivered-to:1

                    [destination]
                    type = {destination_type}
                    {destination_init(tmpdir)}
                    """
                )
            )
        p = multiprocessing.Process(target=get_getmail, args=())
        p.start()
        mock_tcp.accept()
        mock_tcp.send("+OK:\n")
        mock_tcp.expect("USER account_name")
        mock_tcp.send("+OK:\n")
        mock_tcp.expect("PASS my_mail_password")
        mock_tcp.send("+OK:\n")
        mock_tcp.expect("UIDL")
        uidls = (
            "293c295a-1295-4783-9340-13f5b2b02fb6",
            "528df16f-9e10-4fa1-ac4a-6f79c4773bc1",
        )
        mock_tcp.send(pop3_uidl(uidls))
        mock_tcp.expect("LIST")
        mock_tcp.send(pop3_list((1, 1)))
        mock_tcp.expect("UIDL")
        mock_tcp.send(pop3_uidl(uidls))
        mock_tcp.expect("LIST")
        mock_tcp.send(pop3_list((1, 1)))
        mock_tcp.expect("RETR 1")
        mock_tcp.send(pop3_retr(generate_email()))
        mock_tcp.expect("RETR 2")
        mock_tcp.send(pop3_retr(generate_email()))
        mock_tcp.expect("QUIT")
        mock_tcp.send("+OK:")
        mock_tcp.close()
        p.join()


@pytest.mark.parametrize("destination_type,destination_init".split(','),
                         [("Mboxrd", mbox_init),
                          ("Maildir", maildir_init),
                          ("MDA_external", mda_external_init)])
def test_imap(destination_type, destination_init):
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        sys.argv = ["getmail", "--getmaildir", tmpdir]
        with open(f"{tmpdir}/getmailrc", "w") as f:
            f.write(
                textwrap.dedent(
                    f"""
                    [retriever]
                    type = SimpleIMAPRetriever
                    server = 127.0.0.1
                    port = {mock_tcp.server.getsockname()[1]}
                    username = account_name
                    password = my_mail_password

                    [destination]
                    type = {destination_type}
                    {destination_init(tmpdir)}
                    """
                )
            )
        p = multiprocessing.Process(target=get_getmail, args=())
        p.start()
        tag = imap_login(mock_tcp, "EXAMINE INBOX")
        mock_tcp.send(imap_reply_examine_inbox(tag, exists=2, uidvalidity=1))
        tag = mock_tcp.expect(r"([^ ]*) FETCH 1:2 \(UID RFC822.SIZE\)").group(1)
        mock_tcp.send(imap_reply_fetch_s(tag, 1, (FetchSize(1, 3), (FetchSize(2, 3)))))
        tag = mock_tcp.expect(r"([^ ]*) UID FETCH 1 \(BODY.PEEK\[]\)").group(1)
        mock_tcp.send(imap_reply_fetch_body(tag, 1, 1))
        tag = mock_tcp.expect(r"([^ ]*) UID FETCH 2 \(BODY.PEEK\[]\)").group(1)
        mock_tcp.send(imap_reply_fetch_body(tag, 2, 2))
        tag = mock_tcp.expect("([^ ]*) CLOSE").group(1)
        mock_tcp.send(imap_close(tag))
        tag = mock_tcp.expect("([^ ]*) LOGOUT").group(1)
        mock_tcp.send(imap_reply_logout(tag))
        mock_tcp.close()
        p.join()


def test_full_imap():
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        sys.argv = ["getmail", "--getmaildir", tmpdir]
        with open(f"{tmpdir}/oldmail-127.0.0.1-{mock_tcp.server.getsockname()[1]}-account_name-INBOX", "w") as f:
            f.write('1/1\x001745765433\n1/2\x001745765433\n')
        with open(f"{tmpdir}/getmailrc", "w") as f:
            f.write(
                textwrap.dedent(
                    f"""
                    [options]
                    delete = true

                    [retriever]
                    type = SimpleIMAPRetriever
                    server = 127.0.0.1
                    port = {mock_tcp.server.getsockname()[1]}
                    username = account_name
                    mailboxes = ALL
                    password_command = ("/usr/bin/echo", "my_mail_password")

                    [destination]
                    type = MDA_external
                    path = /bin/true

                    [filter]
                    type = Filter_external
                    path = /bin/cat
                    """
                )
            )
        p = multiprocessing.Process(target=get_getmail, args=())
        p.start()
        tag = imap_login(mock_tcp, "LIST  *")
        mock_tcp.send(f'* LIST (\\HasNoChildren) "/" INBOX\r\n{tag} OK List completed\r\n')
        tag = mock_tcp.expect("([^ ]*) SELECT INBOX").group(1)
        mock_tcp.send(textwrap.dedent(
            f"""\
            * 2 EXISTS\r
            * OK [UIDVALIDITY 1] UIDs valid\r
            {tag} OK [READ-WRITE] Select completed\r
            """
        ))
        tag = mock_tcp.expect(r"([^ ]*) FETCH 1:2 \(UID RFC822.SIZE\)").group(1)
        mock_tcp.send(imap_reply_fetch_s(tag, 1, (FetchSize(1, 3), (FetchSize(2, 3)))))
        tag = mock_tcp.expect(r"([^ ]*) UID FETCH 1 \(BODY.PEEK\[]\)").group(1)
        mock_tcp.send(imap_reply_fetch_body(tag, 1, 1))
        tag = mock_tcp.expect(r"([^ ]*) UID STORE 1 FLAGS \(\\Deleted \\Seen\)").group(1)
        mock_tcp.send(f"{tag} OK completed\r\n")
        tag = mock_tcp.expect(r"([^ ]*) UID FETCH 2 \(BODY.PEEK\[]\)").group(1)
        mock_tcp.send(imap_reply_fetch_body(tag, 2, 2))
        tag = mock_tcp.expect(r"([^ ]*) UID STORE 2 FLAGS \(\\Deleted \\Seen\)").group(1)
        mock_tcp.send(f"{tag} OK completed\r\n")
        tag = mock_tcp.expect(r"([^ ]*) EXPUNGE").group(1)
        mock_tcp.send(f"{tag} OK completed\r\n")
        tag = mock_tcp.expect("([^ ]*) CLOSE").group(1)
        mock_tcp.send(imap_close(tag))
        tag = mock_tcp.expect("([^ ]*) LOGOUT").group(1)
        mock_tcp.send(imap_reply_logout(tag))
        mock_tcp.close()
        p.join()


def imap_login(mock_tcp, next_command):
    """Accept a connection, answer CAPABILITY and LOGIN (how many CAPABILITY
    commands are sent depends on the Python version) and return the tag
    of the next_command that follows."""
    mock_tcp.accept()
    mock_tcp.send("* OK\r\n")
    while True:
        m = mock_tcp.expect(
            f'([^ ]*) (CAPABILITY|LOGIN account_name "my_mail_password"|{next_command})')
        tag, command = m.group(1), m.group(2)
        if command == "CAPABILITY":
            mock_tcp.send(imap_reply_capability(tag))
        elif command.startswith("LOGIN"):
            mock_tcp.send(imap_reply_login(tag))
        else:
            return tag


def test_imap_uid_cache_mailbox_with_space():
    """A space in a mailbox name must not break the second run with uid_cache."""
    with tempfile.TemporaryDirectory() as tmpdir:
        sys.argv = ["getmail", "--getmaildir", tmpdir]
        destination = maildir_init(tmpdir)
        for start, uid in (("1:1", 7), ("8:\\*", 8)):
            mock_tcp = MockTCP()
            mock_tcp.server.settimeout(10)
            with open(f"{tmpdir}/getmailrc", "w") as f:
                f.write(
                    textwrap.dedent(
                        f"""
                        [retriever]
                        type = SimpleIMAPRetriever
                        server = 127.0.0.1
                        port = {mock_tcp.server.getsockname()[1]}
                        username = account_name
                        password = my_mail_password
                        mailboxes = ("Sent Items",)
                        uid_cache = uid.txt

                        [destination]
                        type = Maildir
                        {destination}
                        """
                    )
                )
            p = multiprocessing.Process(target=get_getmail, args=())
            p.start()
            tag = imap_login(mock_tcp, 'EXAMINE "Sent Items"')
            mock_tcp.send(imap_reply_examine_inbox(tag, exists=1, uidvalidity=1))
            tag = mock_tcp.expect(
                rf"([^ ]*) (?:UID )?FETCH {start} \(UID RFC822.SIZE\)").group(1)
            mock_tcp.send(imap_reply_fetch_s(tag, 1, (FetchSize(uid, 3),)))
            tag = mock_tcp.expect(
                rf"([^ ]*) UID FETCH {uid} \(BODY.PEEK\[]\)").group(1)
            mock_tcp.send(imap_reply_fetch_body(tag, 1, uid))
            tag = mock_tcp.expect("([^ ]*) CLOSE").group(1)
            mock_tcp.send(imap_close(tag))
            tag = mock_tcp.expect("([^ ]*) LOGOUT").group(1)
            mock_tcp.send(imap_reply_logout(tag))
            mock_tcp.close()
            p.join()
            assert p.exitcode == 0
            with open(f"{tmpdir}/uid.txt") as f:
                assert f.read() == f"Sent Items 1 {uid}\n"
        assert len(os.listdir(f"{tmpdir}/Maildir/new")) == 2


def imap_idle_login_select(mock_tcp):
    """Accept a connection, answer CAPABILITY and LOGIN (how many CAPABILITY
    commands are sent depends on the Python version) and return the tag
    of the SELECT INBOX command that follows."""
    mock_tcp.accept()
    mock_tcp.send("* OK\r\n")
    while True:
        m = mock_tcp.expect(r"([^ ]*) (CAPABILITY|LOGIN|SELECT INBOX)")
        tag, command = m.group(1), m.group(2)
        if command == "CAPABILITY":
            mock_tcp.send(f"* CAPABILITY IMAP4 IDLE\r\n{tag} OK hello\r\n")
        elif command == "LOGIN":
            mock_tcp.send(imap_reply_login(tag))
        else:
            return tag


def test_idle_expunge_abort_imap():
    # #281: the connection drops during EXPUNGE in --idle mode.  getmail
    # reconnects, and must then select the mailbox again instead of
    # trying to expunge the mailbox of the dropped session.
    mock_tcp = MockTCP()
    with tempfile.TemporaryDirectory() as tmpdir:
        sys.argv = ["getmail", "--getmaildir", tmpdir, "--idle", "INBOX"]
        with open(f"{tmpdir}/getmailrc", "w") as f:
            f.write(
                textwrap.dedent(
                    f"""
                    [options]
                    delete = true

                    [retriever]
                    type = SimpleIMAPRetriever
                    server = 127.0.0.1
                    port = {mock_tcp.server.getsockname()[1]}
                    username = account_name
                    password = my_mail_password

                    [destination]
                    type = MDA_external
                    path = /usr/bin/true
                    """
                )
            )
        p = multiprocessing.Process(target=get_getmail, args=())
        p.start()
        try:
            tag = imap_idle_login_select(mock_tcp)
            mock_tcp.send(textwrap.dedent(
                f"""\
                * 1 EXISTS\r
                * OK [UIDVALIDITY 1] UIDs valid\r
                {tag} OK [READ-WRITE] Select completed\r
                """
            ))
            tag = mock_tcp.expect(r"([^ ]*) FETCH 1(:1)? \(UID RFC822.SIZE\)").group(1)
            mock_tcp.send(imap_reply_fetch_s(tag, 1, (FetchSize(1, 3),)))
            tag = mock_tcp.expect(r"([^ ]*) UID FETCH 1 \(BODY.PEEK\[]\)").group(1)
            mock_tcp.send(imap_reply_fetch_body(tag, 1, 1))
            tag = mock_tcp.expect(r"([^ ]*) UID STORE 1 FLAGS \(\\Deleted \\Seen\)").group(1)
            mock_tcp.send(f"{tag} OK completed\r\n")
            mock_tcp.expect(r"([^ ]*) EXPUNGE")
            # drop the connection instead of answering EXPUNGE
            mock_tcp.close()
            imap_idle_login_select(mock_tcp)
            mock_tcp.close()
        finally:
            p.terminate()
            p.join()


@pytest.mark.parametrize(
    ("reply", "reconnects"),
    [
        ("* BYE timeout\r\n", True),
        ("* 0 EXISTS\r\n{tag} OK [READ-ONLY] Select completed\r\n", False),
    ],
)
def test_idle_session_ended_by_server_imap(reply, reconnects):
    # Some servers end every session after a fixed time: they answer the
    # next command with BYE.  getmail must reconnect if this happens after
    # IDLE, but still fail if it happens in a new session.  It must not
    # reconnect if the mailbox has become read-only.
    mock_tcp = MockTCP()
    mock_tcp.server.settimeout(10)  # do not hang if getmail does not reconnect
    with tempfile.TemporaryDirectory() as tmpdir:
        sys.argv = ["getmail", "--getmaildir", tmpdir, "--idle", "INBOX"]
        with open(f"{tmpdir}/getmailrc", "w") as f:
            f.write(
                textwrap.dedent(
                    f"""
                    [options]
                    delete = true

                    [retriever]
                    type = SimpleIMAPRetriever
                    server = 127.0.0.1
                    port = {mock_tcp.server.getsockname()[1]}
                    username = account_name
                    password = my_mail_password

                    [destination]
                    type = MDA_external
                    path = /usr/bin/true
                    """
                )
            )
        p = multiprocessing.Process(target=get_getmail, args=())
        p.start()
        try:
            tag = imap_idle_login_select(mock_tcp)
            mock_tcp.send(f"* 0 EXISTS\r\n{tag} OK [READ-WRITE] Select completed\r\n")
            tag = mock_tcp.expect(r"([^ ]*) CLOSE").group(1)
            mock_tcp.send(imap_close(tag))
            tag = mock_tcp.expect(r"([^ ]*) SELECT INBOX").group(1)
            mock_tcp.send(f"* 0 EXISTS\r\n{tag} OK [READ-WRITE] Select completed\r\n")
            tag = mock_tcp.expect(r"([^ ]*) IDLE").group(1)
            mock_tcp.send("+ idling\r\n")
            mock_tcp.send("* 0 EXISTS\r\n")
            mock_tcp.expect("DONE")
            mock_tcp.send(f"{tag} OK IDLE completed\r\n")
            tag = mock_tcp.expect(r"([^ ]*) SELECT INBOX").group(1)
            mock_tcp.send(reply.format(tag=tag))
            mock_tcp.close()
            if reconnects:
                # end the new session at once
                imap_idle_login_select(mock_tcp)
                mock_tcp.send(reply)
                mock_tcp.close()
            p.join(10)
            assert p.exitcode == 127
        finally:
            p.terminate()
            p.join()
