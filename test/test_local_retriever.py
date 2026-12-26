import os
import subprocess
import sys
from pathlib import Path

import pytest

from getmailcore.exceptions import getmailOperationError
from getmailcore.retrievers import SimpleLocalRetriever


def test_local_retrieval_skips_delivered_messages(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    message = source / "first.eml"
    message.write_bytes(b"From: sender@example.org\nSubject: migration test\n\nbody\n")
    target = tmp_path / "maildir"
    for subdir in ("tmp", "new", "cur"):
        (target / subdir).mkdir(parents=True)
    config = tmp_path / "getmailrc"
    config.write_text(
        f"[retriever]\ntype = SimpleLocalRetriever\npath = {source}\n"
        f"[destination]\ntype = Maildir\npath = {target}/\n"
        "[options]\nread_all = false\ndelete = false\n"
    )
    root = Path(__file__).resolve().parents[1]
    for _ in range(2):
        result = subprocess.run(
            [sys.executable, str(root / "getmail"), "--getmaildir", str(tmp_path)],
            env=dict(os.environ, PYTHONPATH=str(root)), capture_output=True,
            text=True, timeout=20,
            check=False,
        )
        assert result.returncode == 0, result.stderr + result.stdout
    delivered = list((target / "new").iterdir())
    assert len(delivered) == 1
    assert b"Subject: migration test" in delivered[0].read_bytes()
    assert message.exists()


def test_local_source_disappears_before_scan(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    retriever = SimpleLocalRetriever(path=str(source), getmaildir=str(tmp_path))
    retriever.initialize({})
    source.rmdir()

    with pytest.raises(getmailOperationError, match="source"):
        retriever.select_mailbox(None)


@pytest.mark.parametrize("operation", ["getmsgsize", "getheader", "getmsg", "delmsg"])
def test_local_rescan_drops_removed_files(tmp_path, operation):
    source = tmp_path / "source"
    source.mkdir()
    message = source / "old.eml"
    message.write_bytes(b"Subject: old\n\nold\n")
    retriever = SimpleLocalRetriever(path=str(source), getmaildir=str(tmp_path))
    retriever.initialize({})
    retriever.select_mailbox(None)
    old_id = retriever[0]
    retriever.getheader(old_id)

    message.unlink()
    replacement = source / "new.eml"
    replacement.write_bytes(b"Subject: replacement\n\nnew\n")
    retriever.select_mailbox(None)

    assert len(retriever) == 1
    assert retriever[0] != old_id
    assert retriever.getmsgsize(retriever[0]) == replacement.stat().st_size
    with pytest.raises(getmailOperationError, match="no such message"):
        getattr(retriever, operation)(old_id)
    assert replacement.exists()


def test_local_retry_after_failed_scan_with_delivery_history(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    retriever = SimpleLocalRetriever(path=str(source), getmaildir=str(tmp_path))
    retriever.initialize({})
    Path(retriever._oldmail_filename(None)).write_bytes(b"delivered\x001700000000\n")
    source.rmdir()

    with pytest.raises(getmailOperationError):
        retriever.select_mailbox(None)

    source.mkdir()
    retriever.select_mailbox(None)
    assert retriever.oldmail["delivered"] == 1700000000


def test_local_rescan_distinguishes_changed_message_from_delivered_version(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    retriever = SimpleLocalRetriever(path=str(source), getmaildir=str(tmp_path))
    retriever.initialize({})
    message = source / "message.eml"
    message.write_bytes(b"Subject: first\n\nbody\n")
    retriever.select_mailbox(None)
    original = retriever[0]
    retriever.delivered(original)
    retriever.write_oldmailfile(None)

    message.write_bytes(b"Subject: replacement\n\nlonger body\n")
    retriever.select_mailbox(None)

    assert len(retriever) == 1
    assert original in retriever.oldmail
    assert retriever[0] not in retriever.oldmail
    assert retriever.getmsgsize(retriever[0]) == message.stat().st_size


def test_local_rescan_refreshes_history_and_keeps_pending_delivery(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "pending.eml").write_bytes(b"Subject: pending\n\nbody\n")
    retriever = SimpleLocalRetriever(path=str(source), getmaildir=str(tmp_path))
    retriever.initialize({})
    history = Path(retriever._oldmail_filename(None))
    history.write_bytes(b"previous\x001700000000\n")
    retriever.select_mailbox(None)
    pending = retriever[0]
    retriever.delivered(pending)

    history.write_bytes(b"updated\x001700000001\n")
    retriever.select_mailbox(None)
    assert retriever.oldmail == {"updated": 1700000001}
    retriever.quit()

    fresh = SimpleLocalRetriever(path=str(source), getmaildir=str(tmp_path))
    fresh.initialize({})
    fresh.select_mailbox(None)
    assert set(fresh.oldmail) == {"updated", pending}
