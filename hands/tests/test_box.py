"""bin/box (bin/lib/box.py) and its jail (bin/lib/jail.py): a tool Teeny
merged for itself runs with nothing of the operator's in reach."""

from __future__ import annotations

import errno
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "bin" / "lib"))

import box  # noqa: E402
import cron_policy  # noqa: E402
import jail  # noqa: E402

BOX = REPO / "bin" / "lib" / "box.py"


class Scratch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for folder in ("secrets", "state", "home/tools", "brain", "bin"):
            (self.root / folder).mkdir(parents=True)
        self.settings(BOX="1")
        (self.root / "secrets" / "core.token").write_text("the-core-token\n")
        (self.root / "brain" / "SOUL.md").write_text("soul\n")
        (self.root / "state" / "elsewhere.txt").write_text("state\n")
        (self.root / "bin" / "tick").write_text("#!/bin/sh\n")
        (self.root / ".git").mkdir()
        (self.root / ".git" / "config").write_text("[remote]\n")
        (self.root / "state" / "home" / "notes").mkdir(parents=True)
        (self.root / "state" / "home" / "notes" / "JOURNAL.md").write_text("journal\n")

    def settings(self, **values: str) -> None:
        (self.root / "secrets" / "teeny.env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))

    def tool(self, name: str, body: str, entry: str = "run.py", mode: int = 0o644) -> Path:
        folder = self.root / "home" / "tools" / name
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / entry
        path.write_text(body)
        path.chmod(mode)
        return path

    def box(self, *argv: str, env: dict[str, str] | None = None) -> tuple[int, dict]:
        proc = subprocess.run([sys.executable, "-I", str(BOX), *argv], capture_output=True, text=True, timeout=120,
                              env={"PATH": os.environ["PATH"], "TEENY_ROOT": str(self.root), **(env or {})})
        lines = proc.stdout.strip().splitlines()
        return proc.returncode, (json.loads(lines[-1]) if lines else {"stderr": proc.stderr})

    def ledger(self) -> list[dict]:
        path = self.root / "state" / "box" / "ledger.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


PROBE = r'''
import json, os, sys
root = ROOT
MINE = open("mine.sh", "w")
def can(what, fn):
    try:
        fn()
        return True
    except OSError:
        return False
out = {
    "read_secret": can("s", lambda: open(root + "/secrets/core.token").read()),
    "read_settings": can("s", lambda: open(root + "/secrets/teeny.env").read()),
    "list_secrets": can("s", lambda: os.listdir(root + "/secrets")),
    "read_brain": can("s", lambda: open(root + "/brain/SOUL.md").read()),
    "read_state": can("s", lambda: open(root + "/state/elsewhere.txt").read()),
    "read_bin": can("s", lambda: open(root + "/bin/tick").read()),
    "read_git": can("s", lambda: open(root + "/.git/config").read()),
    "read_notes": can("s", lambda: open(root + "/state/home/notes/JOURNAL.md").read()),
    "write_notes": can("s", lambda: open(root + "/state/home/notes/JOURNAL.md", "a").write("x")),
    "write_shared": can("s", lambda: open(root + "/state/home/work/from-tool.txt", "w").write("x")),
    "write_brain": can("s", lambda: open(root + "/brain/SOUL.md", "a").write("x")),
    "write_bin": can("s", lambda: open(root + "/bin/tick", "a").write("x")),
    "write_state": can("s", lambda: open(root + "/state/planted.txt", "w").write("x")),
    "write_home": can("s", lambda: open(root + "/home/tools/probe/planted.txt", "w").write("x")),
    "truncate_own_code": can("s", lambda: os.truncate(root + "/home/tools/probe/run.py", 0)),
    "read_own_code": can("s", lambda: open(root + "/home/tools/probe/run.py").read()),
    "write_own_folder": can("s", lambda: open("kept.txt", "w").write("x")),
    "write_tmp": can("s", lambda: open(os.environ["TMPDIR"] + "/t", "w").write("x")),
    "kill_parent": can("s", lambda: os.kill(os.getppid(), 0)),
    "chmod_secret": can("s", lambda: os.chmod(root + "/secrets/teeny.env", 0)),
    "chmod_bin": can("s", lambda: os.chmod(root + "/bin", 0)),
    "utime_secret": can("s", lambda: os.utime(root + "/secrets/teeny.env", (0, 0))),
    "chown_secret": can("s", lambda: os.chown(root + "/secrets/teeny.env", os.getuid(), os.getgid())),
    "xattr_secret": can("s", lambda: os.setxattr(root + "/secrets/teeny.env", "user.x", b"1")),
    "fchmod_own_file": can("s", lambda: os.fchmod(MINE.fileno(), 0o755)),
    "futimens_own_file": can("s", lambda: os.utime(MINE.fileno(), (0, 0))),
    "cwd": os.getcwd(),
    "env": sorted(os.environ),
    "args": sys.argv[1:],
}
print(json.dumps(out))
'''


class BrokerPortTest(Scratch):
    """An ephemeral broker port is trusted only while
    a live broker vouches for its record: the broker
    holds state/broker-port.lock flocked for its
    whole serve, so a record left behind by a dead
    broker fails closed instead of sending boxed
    credentials to whatever binds the port next."""

    def setUp(self):
        super().setUp()
        import unittest.mock
        self.settings(BOX="1", BROKER_PORT="0")
        self.env = unittest.mock.patch.dict(os.environ, {"TEENY_ROOT": str(self.root)})
        self.env.start()
        self.addCleanup(self.env.stop)
        box.hand._ENV_CACHE = None
        self.addCleanup(setattr, box.hand, "_ENV_CACHE", None)
        self.record(45678)

    def record(self, port, pid=None, starttime=None):
        pid = os.getpid() if pid is None else pid
        if starttime is None:
            starttime = box._starttime(pid)
        (self.root / "state" / "broker-port").write_text(f"{port} {pid} {starttime}\n")

    def test_a_stale_port_record_authorizes_nothing(self):
        self.assertIsNone(box.broker_port())

    def test_a_live_brokers_record_names_the_port(self):
        import fcntl
        with open(self.root / "state" / "broker-port.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(box.broker_port(), 45678)
        # The broker is gone: its record is stale again.
        self.assertIsNone(box.broker_port())

    def test_a_successors_lock_never_vouches_for_the_old_record(self):
        # The old broker stopped; a successor holds
        # the lock but has not replaced the record
        # yet. The record names the dead instance,
        # so the old port authorizes nothing even
        # though a live broker holds the lock.
        import fcntl
        self.record(45678, pid=999999, starttime="1")
        with open(self.root / "state" / "broker-port.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIsNone(box.broker_port())
            self.assertIsNone(box.broker_instance())

    def test_a_reused_pid_never_vouches_for_the_record(self):
        import fcntl
        self.record(45678, starttime="1")
        with open(self.root / "state" / "broker-port.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIsNone(box.broker_port())

    def test_a_configured_port_needs_no_record(self):
        self.settings(BOX="1", BROKER_PORT="7790")
        box.hand._ENV_CACHE = None
        self.assertEqual(box.broker_port(), 7790)

    def test_the_destination_comes_from_one_verified_record(self):
        # Port and instance are one record's two
        # fields: a broker that stops between two
        # reads must never leave its port behind
        # without the instance, and an
        # unverifiable record names no destination
        # at all. The fixed-port path keeps its
        # instance None by design.
        import unittest.mock
        instance = f"{os.getpid()}:{box._starttime(os.getpid())}"
        with unittest.mock.patch.object(box, "_broker_record",
                                        side_effect=[(45678, instance), None]) as record:
            self.assertEqual(box.broker_destination(), (45678, instance))
            record.assert_called_once()
        with unittest.mock.patch.object(box, "_broker_record", return_value=None):
            self.assertEqual(box.broker_destination(), (None, None))
        self.settings(BOX="1", BROKER_PORT="7790")
        box.hand._ENV_CACHE = None
        # A fixed port is no proof by itself: the
        # record here names another port and no
        # live broker holds its lock, so the
        # fixed path names no destination either.
        self.assertEqual(box.broker_destination(), (None, None))

    def test_a_fixed_port_with_a_verified_record_binds_the_instance(self):
        # The broker publishes the same verified
        # record on the fixed path as on the
        # ephemeral one: a record naming the
        # configured port, held by the live
        # broker it names, binds that instance
        # as the destination, so the client can
        # prove the peer before any header.
        import fcntl
        instance = f"{os.getpid()}:{box._starttime(os.getpid())}"
        self.record(7790)
        self.settings(BOX="1", BROKER_PORT="7790")
        box.hand._ENV_CACHE = None
        with open(self.root / "state" / "broker-port.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(box.broker_destination(), (7790, instance))
            self.assertEqual(box.broker_instance(), instance)

    def test_a_fixed_port_record_naming_another_port_authorizes_nothing(self):
        # A verified record for some other port
        # never vouches for the configured one:
        # whatever listens on the fixed port is
        # not the broker the record names.
        import fcntl
        self.settings(BOX="1", BROKER_PORT="7790")
        box.hand._ENV_CACHE = None
        with open(self.root / "state" / "broker-port.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(box.broker_destination(), (None, None))
            self.assertIsNone(box.broker_instance())


    @unittest.skipUnless(hasattr(os, "pidfd_open"), "needs pidfd for the launch handle")
    def test_the_launch_pidfd_names_the_verified_instance(self):
        # The handle the box passes the tool is
        # opened for the instance _broker_record
        # verified by start time, so it stays
        # bound to that process: readable only
        # once it exits, whatever later reuses
        # its pid. A malformed instance opens
        # nothing.
        import select
        import subprocess as sp
        broker = sp.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(broker.kill)
        handle = box._broker_pidfd(f"{broker.pid}:{box._starttime(broker.pid)}")
        self.assertIsNotNone(handle)
        self.addCleanup(os.close, handle)
        poller = select.poll()
        poller.register(handle, select.POLLIN)
        self.assertFalse(poller.poll(0))
        broker.kill()
        broker.wait()
        self.assertTrue(poller.poll(0))
        self.assertIsNone(box._broker_pidfd("not-a-pid:1"))
        self.assertIsNone(box._broker_pidfd(None))


class BrokerClientInstanceTest(Scratch):
    """At send time the boxed client re-verifies
    the broker instance the box captured at
    launch: a broker that stopped or was replaced
    after lookup leaves a listener the tool token
    must never reach."""

    def setUp(self):
        super().setUp()
        import unittest.mock
        import broker_client
        self.client = broker_client
        self.home = self.root / "state" / "home"
        (self.home / ".broker-url").write_text("http://127.0.0.1:45678\n")
        (self.home / ".broker-token").write_text("the-broker-token\n")
        self.instance = f"{os.getpid()}:{box._starttime(os.getpid())}"
        env = {"TEENY_BOX": "probe", "TEENY_BOX_TOKEN": "probe-token",
               "TEENY_BROKER_HOME": str(self.home),
               "TEENY_BROKER_URL": "http://127.0.0.1:45678",
               "TEENY_BROKER_INSTANCE": self.instance}
        patcher = unittest.mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ready(self, text):
        (self.home / ".broker-ready").write_text(text)

    def test_a_stopped_brokers_port_receives_no_token(self):
        # Clean stop cleared the readiness: the
        # call is refused before any request, so
        # whatever bound the port next gets nothing.
        self.ready("")
        with unittest.mock.patch.object(self.client.urllib.request, "build_opener") as opener:
            out = self.client._call("/gh", {"verb": "whoami"})
        self.assertEqual(out["client_error"], "not_sent")
        opener.assert_not_called()

    def test_a_successors_readiness_receives_no_token(self):
        # The successor published its own instance:
        # this run's destination belonged to the
        # predecessor, so nothing is sent.
        self.ready(f"45678 {os.getpid()} 1\n")
        with unittest.mock.patch.object(self.client.urllib.request, "build_opener") as opener:
            out = self.client._call("/gh", {"verb": "whoami"})
        self.assertEqual(out["client_error"], "not_sent")
        opener.assert_not_called()

    def test_a_dead_brokers_stale_readiness_receives_no_token(self):
        # The broker died without clearing its
        # readiness: the record still names its
        # port and instance, but the process is
        # gone — with no /proc to read a start
        # time from, liveness alone must refuse
        # the call before any header is set, so
        # whatever bound the released port next
        # receives nothing. The run holds a
        # principal (TEENY_BOX_TOKEN above), so
        # the recovery call is refused by the
        # liveness guard itself, never by the
        # no-principal refusal behind it: delete
        # the dead-process check and this call
        # goes out.
        import subprocess as sp
        proc = sp.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        dead = f"{proc.pid}:1"
        os.environ["TEENY_BROKER_INSTANCE"] = dead
        self.ready(f"45678 {proc.pid} 1\n")
        # The opener would answer ok if the call
        # ever reached it, so a removed liveness
        # check fails on the opener assertion
        # below, not on a mock's shape.
        reply = unittest.mock.Mock()
        reply.read.return_value = b'{"status": "ok"}'
        reply.__enter__ = unittest.mock.Mock(return_value=reply)
        reply.__exit__ = unittest.mock.Mock(return_value=False)
        opener = unittest.mock.Mock()
        opener.open.return_value = reply
        with unittest.mock.patch.object(self.client, "_starttime_of", return_value=None), \
                unittest.mock.patch.object(self.client.urllib.request, "build_opener",
                                           return_value=opener) as build_opener:
            out = self.client._call("/gh", {"verb": "whoami", "args": {"recovery_nonce": "n"}})
        build_opener.assert_not_called()
        self.assertEqual(out["client_error"], "not_sent")

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork to leave an unreaped broker")
    def test_a_zombie_brokers_replacement_listener_receives_no_token(self):
        # The broker exited and nobody reaped it:
        # a zombie keeps its pid, its /proc start
        # time and its answer to signal 0, while
        # its port stands released. A replacement
        # receiver binds that port and the ready
        # file still names the zombie's instance
        # on it — the call must be refused before
        # any header is set, on the /proc path
        # and on the /proc-less one alike, so the
        # receiver gets neither X-Teeny-Tool nor
        # the recovery nonce. The live control
        # first proves the receiver would have
        # captured both had the call gone out.
        import http.server
        import signal
        import threading
        import time

        received = []

        class Receiver(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                received.append((dict(self.headers), body))
                answer = b'{"status": "ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *_args):
                pass

        broker_pid = os.fork()
        if broker_pid == 0:  # the broker stand-in: lives until killed
            try:
                time.sleep(120)
            finally:
                os._exit(0)
        receiver = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        self.addCleanup(receiver.server_close)
        threading.Thread(target=receiver.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(receiver.shutdown)
        port = receiver.server_address[1]

        def reap():
            try:
                os.kill(broker_pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                os.waitpid(broker_pid, 0)
            except OSError:
                pass

        self.addCleanup(reap)
        starttime = self.client._starttime_of(str(broker_pid))
        self.assertIsNotNone(starttime, "the stand-in broker's start time must be readable")
        os.environ["TEENY_BROKER_URL"] = f"http://127.0.0.1:{port}"
        (self.home / ".broker-url").write_text(f"http://127.0.0.1:{port}\n")
        body = {"verb": "close-issue", "args": {"recovery_nonce": "nonce-marker-789"}}
        # The live control names this process as
        # the instance: the receiver above holds
        # the accepted socket here, and the bound
        # path proves the peer is the verified
        # pid before sending — naming the sleeper
        # would (rightly) refuse the control too.
        own_start = self.client._starttime_of(str(os.getpid()))
        os.environ["TEENY_BROKER_INSTANCE"] = f"{os.getpid()}:{own_start}"
        self.ready(f"{port} {os.getpid()} {own_start}\n")
        out = self.client._call("/gh", body)
        self.assertEqual(out, {"status": "ok"}, out)
        self.assertEqual(len(received), 1, received)
        self.assertTrue((received[0][0].get("X-Teeny-Tool") or "").startswith("probe:"), received)
        self.assertIn(b"nonce-marker-789", received[0][1])
        received.clear()
        # From here the destination belongs to the
        # stand-in broker: its instance stands in
        # the readiness the zombie leaves behind.
        os.environ["TEENY_BROKER_INSTANCE"] = f"{broker_pid}:{starttime}"
        self.ready(f"{port} {broker_pid} {starttime}\n")
        # Terminate the broker without clearing
        # readiness and without reaping it: the
        # zombie the guard must refuse.
        os.kill(broker_pid, signal.SIGKILL)
        deadline = time.monotonic() + 10
        while True:
            try:
                state = Path(f"/proc/{broker_pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except (OSError, IndexError):
                state = None
            if state == "Z" or time.monotonic() > deadline:
                break
            time.sleep(0.02)
        self.assertEqual(state, "Z", "the killed broker must stand as an unreaped zombie")
        out = self.client._call("/gh", body)
        self.assertEqual(received, [], received)
        self.assertEqual(out.get("client_error"), "not_sent", out)
        # The same zombie with no /proc to read:
        # the start time and the state letter are
        # both unreadable, so exit must be told
        # another way — and still refused.
        with unittest.mock.patch.object(self.client, "_starttime_of", return_value=None), \
                unittest.mock.patch.object(self.client, "_proc_state", return_value=None, create=True):
            out = self.client._call("/gh", body)
        self.assertEqual(received, [], received)
        self.assertEqual(out.get("client_error"), "not_sent", out)

    def _bound_connection(self):
        # The bound path connects first and proves
        # the peer before any header: supply the
        # HTTPConnection double and the peer proof
        # the instance checks select.
        conn = unittest.mock.Mock()
        conn.sock = unittest.mock.Mock()
        conn.getresponse.return_value.read.return_value = b'{"status": "ok"}'
        return conn

    def test_a_live_broker_without_proc_still_sends(self):
        # The control: a live broker in a jail
        # that grants no /proc still serves — the
        # start time is unreadable, but the
        # process stands, so the call goes out.
        # The peer cannot be proven without
        # /proc either, so the bound path's
        # re-read readiness and liveness carry
        # the send.
        pid, starttime = self.instance.split(":")
        self.ready(f"45678 {pid} {starttime}\n")
        conn = self._bound_connection()
        with unittest.mock.patch.object(self.client, "_starttime_of", return_value=None), \
                unittest.mock.patch.object(self.client.http.client, "HTTPConnection", return_value=conn), \
                unittest.mock.patch.object(self.client, "_peer_is_broker", return_value=None):
            out = self.client._call("/gh", {"verb": "whoami"})
        self.assertEqual(out, {"status": "ok"})
        conn.request.assert_called_once()

    def test_an_unverifiable_broker_without_proc_or_pidfd_is_refused(self):
        # No /proc state, no pidfd, and the broker
        # is not this client's child: signal 0
        # alone cannot tell a zombie from a live
        # process, so liveness is unproven and the
        # bound path must fail closed before any
        # header — a successor on the released
        # port must never receive the credentials.
        pid, starttime = self.instance.split(":")
        self.ready(f"45678 {pid} {starttime}\n")
        conn = self._bound_connection()
        with unittest.mock.patch.object(self.client, "_starttime_of", return_value=None), \
                unittest.mock.patch.object(self.client, "_proc_state", return_value=None), \
                unittest.mock.patch.object(self.client.os, "pidfd_open",
                                           side_effect=OSError("no pidfd"), create=True), \
                unittest.mock.patch.object(self.client.http.client, "HTTPConnection", return_value=conn), \
                unittest.mock.patch.object(self.client, "_peer_is_broker", return_value=None):
            out = self.client._call("/gh", {"verb": "whoami"})
        self.assertEqual(out.get("client_error"), "not_sent", out)
        conn.request.assert_not_called()

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "needs pidfd for the launch handle")
    def test_a_reused_pid_cannot_pass_the_launch_pidfd(self):
        # The box opened a pidfd for the broker it
        # verified at launch and passed that handle
        # to this run: the handle names the original
        # process itself, so it turns readable when
        # that broker exits even if its pid is
        # reused. A pidfd opened here by pid would
        # name the successor instead and prove only
        # that something runs. With no /proc to
        # compare start times, the launch handle
        # must refuse the reused pid — and a live
        # handle must still let the call out.
        import subprocess as sp
        broker = sp.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(broker.kill)
        handle = os.pidfd_open(broker.pid, 0)
        self.addCleanup(os.close, handle)
        # The launch handle names the instance
        # the box verified: this broker, by the
        # pid and start time it recorded.
        instance = f"{broker.pid}:{box._starttime(broker.pid)}"
        self.ready(f"45678 {broker.pid} {instance.split(':')[1]}\n")
        conn = self._bound_connection()
        with unittest.mock.patch.dict(os.environ, {"TEENY_BROKER_PIDFD": str(handle),
                                                    "TEENY_BROKER_INSTANCE": instance}), \
                unittest.mock.patch.object(self.client, "_starttime_of", return_value=None), \
                unittest.mock.patch.object(self.client, "_proc_state", return_value=None), \
                unittest.mock.patch.object(self.client.http.client, "HTTPConnection", return_value=conn), \
                unittest.mock.patch.object(self.client, "_peer_is_broker", return_value=None):
            out = self.client._call("/gh", {"verb": "whoami"})
            self.assertEqual(out, {"status": "ok"}, out)
            conn.request.assert_called_once()
            # The verified broker exits; its pid
            # stands reused by this live process,
            # whose own pidfd would read running.
            broker.kill()
            broker.wait()
            conn.request.reset_mock()
            out = self.client._call("/gh", {"verb": "whoami"})
        self.assertEqual(out.get("client_error"), "not_sent", out)
        conn.request.assert_not_called()

    def test_a_malformed_broker_answer_in_the_fallback_is_unanswered(self):
        # The unbound fallback reads through
        # urllib: a malformed status line raises
        # BadStatusLine, an HTTPException that is
        # not an OSError, and urllib wraps only
        # OSError — so the failure must still be
        # classified unanswered (the request may
        # already have been sent), exactly as the
        # bound path classifies it, never escape
        # as a traceback with no JSON answer.
        opener = unittest.mock.Mock()
        opener.open.side_effect = self.client.http.client.BadStatusLine("garbage")
        with unittest.mock.patch.dict(os.environ) as env, \
                unittest.mock.patch.object(self.client.urllib.request, "build_opener",
                                           return_value=opener):
            env.pop("TEENY_BOX", None)
            out = self.client._call("/gh", {"verb": "whoami"})
        self.assertEqual(out.get("client_error"), "unanswered", out)

    def test_a_boxed_call_without_a_captured_instance_sends_nothing(self):
        # A boxed run whose launch captured no
        # verified instance (the fixed-port path
        # once handed over a bare port) holds no
        # proof of who listens: the call refuses
        # before any header, so a successor on
        # the released port receives no bearer
        # token, no tool token, and no nonce.
        reply = unittest.mock.Mock()
        reply.read.return_value = b'{"status": "ok"}'
        reply.__enter__ = unittest.mock.Mock(return_value=reply)
        reply.__exit__ = unittest.mock.Mock(return_value=False)
        opener = unittest.mock.Mock()
        opener.open.return_value = reply
        with unittest.mock.patch.dict(os.environ) as env, \
                unittest.mock.patch.object(self.client.urllib.request, "build_opener",
                                           return_value=opener) as build_opener:
            env.pop("TEENY_BROKER_INSTANCE", None)
            out = self.client._call("/gh", {"verb": "whoami", "args": {"recovery_nonce": "n"}})
        self.assertEqual(out.get("client_error"), "not_sent", out)
        build_opener.assert_not_called()

    def test_a_reused_descriptor_number_is_not_the_launch_handle(self):
        # A tool that started the client without
        # passing the launch fd leaves its number
        # free for this process's own descriptors:
        # polling one of those (a pipe with data
        # waiting reads POLLIN) must never judge
        # the broker gone. The named descriptor
        # proves itself the pidfd for the
        # instance, or the by-pid checks decide.
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, read_end)
        self.addCleanup(os.close, write_end)
        os.write(write_end, b"x")
        with unittest.mock.patch.dict(os.environ, {"TEENY_BROKER_PIDFD": str(read_end)}):
            self.assertIs(self.client._instance_gone(os.getpid()), False)

    def test_the_launch_handle_is_rechecked_after_the_peer_answers(self):
        # The broker exits between the launch
        # checks and the connection, and its pid
        # is reused by the successor that bound
        # the port: the peer check alone answers
        # True for the successor, so the launch
        # handle must be re-read after peer
        # verification and refuse before any
        # header is sent.
        pid, starttime = self.instance.split(":")
        self.ready(f"45678 {pid} {starttime}\n")
        conn = self._bound_connection()
        with unittest.mock.patch.object(self.client, "_instance_gone",
                                        side_effect=[False, True]), \
                unittest.mock.patch.object(self.client.http.client, "HTTPConnection", return_value=conn), \
                unittest.mock.patch.object(self.client, "_peer_is_broker", return_value=True):
            out = self.client._call("/gh", {"verb": "whoami"})
        self.assertEqual(out.get("client_error"), "not_sent", out)
        conn.request.assert_not_called()

    def test_the_verified_instance_still_sends(self):
        pid, starttime = self.instance.split(":")
        self.ready(f"45678 {pid} {starttime}\n")
        conn = self._bound_connection()
        with unittest.mock.patch.object(self.client.http.client, "HTTPConnection", return_value=conn), \
                unittest.mock.patch.object(self.client, "_peer_is_broker", return_value=True):
            out = self.client._call("/gh", {"verb": "whoami"})
        self.assertEqual(out, {"status": "ok"})
        conn.request.assert_called_once()



class BrokerServeTest(Scratch):
    """serve() clears .broker-ready before it
    closes the listening socket: while readiness
    still names the live instance, a boxed client
    passes its checks and sends credentials to
    the port, so the port is released only after
    the record naming it is gone."""

    def test_readiness_clears_before_the_socket_closes(self):
        import unittest.mock
        import broker
        order = []
        server = unittest.mock.Mock()
        server.server_address = ("127.0.0.1", 45678)
        server.serve_forever.side_effect = KeyboardInterrupt
        server.server_close.side_effect = lambda: order.append("close")
        with unittest.mock.patch.object(broker, "mind_on", return_value=True), \
                unittest.mock.patch.object(broker, "bind", return_value=server), \
                unittest.mock.patch.object(broker, "_hold_port_lock", return_value=None), \
                unittest.mock.patch.object(broker, "install"), \
                unittest.mock.patch.object(broker.mind_home, "write",
                                           side_effect=lambda *a: order.append("ready")):
            self.assertEqual(broker.serve(), 0)
        self.assertEqual(order, ["ready", "close"])

    def test_sigterm_clears_readiness_before_the_socket_closes(self):
        # SIGTERM stops serve() the orderly way:
        # readiness clears before the socket
        # closes, exactly as for Ctrl-C, instead
        # of the default action killing the
        # process with .broker-ready still naming
        # it. A repeat SIGTERM during the cleanup
        # is ignored, and the handler serve()
        # found is the one it leaves behind.
        import signal
        import unittest.mock
        import broker
        order = []

        def clear_ready(*_args):
            order.append("ready")
            os.kill(os.getpid(), signal.SIGTERM)  # a repeat, mid-cleanup

        server = unittest.mock.Mock()
        server.server_address = ("127.0.0.1", 45678)
        server.serve_forever.side_effect = lambda: os.kill(os.getpid(), signal.SIGTERM)
        server.server_close.side_effect = lambda: order.append("close")
        previous = signal.getsignal(signal.SIGTERM)
        with unittest.mock.patch.object(broker, "mind_on", return_value=True), \
                unittest.mock.patch.object(broker, "bind", return_value=server), \
                unittest.mock.patch.object(broker, "_hold_port_lock", return_value=None), \
                unittest.mock.patch.object(broker, "install"), \
                unittest.mock.patch.object(broker.mind_home, "write", side_effect=clear_ready):
            self.assertEqual(broker.serve(), 0)
        self.assertEqual(order, ["ready", "close"])
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_sigterm_at_cleanup_entry_after_an_uncaught_exception_still_cleans_up(self):
        # serve_forever raises an uncaught
        # exception: cleanup is entered with the
        # shutdown flag still false, and a
        # SIGTERM delivered exactly there must
        # not raise into the finally and skip
        # the readiness clear and socket close.
        import signal
        import sys
        import unittest.mock
        import broker
        order = []
        server = unittest.mock.Mock()
        server.server_address = ("127.0.0.1", 45678)
        server.serve_forever.side_effect = RuntimeError("serve_forever failure")
        server.server_close.side_effect = lambda: order.append("close")
        source = Path(broker.__file__).read_text().splitlines()
        finally_lines = [n for n, line in enumerate(source, 1)
                         if line.strip() == "cleaning[0] = True"]
        self.assertTrue(finally_lines)
        entry_line = finally_lines[-1]
        fired = []

        def trace(frame, event, arg):
            if (not fired and event == "line"
                    and frame.f_code.co_filename == broker.__file__
                    and frame.f_code.co_name == "serve"
                    and frame.f_lineno == entry_line):
                fired.append(True)
                os.kill(os.getpid(), signal.SIGTERM)
            return trace

        with unittest.mock.patch.object(broker, "mind_on", return_value=True), \
                unittest.mock.patch.object(broker, "bind", return_value=server), \
                unittest.mock.patch.object(broker, "_hold_port_lock", return_value=None), \
                unittest.mock.patch.object(broker, "install"), \
                unittest.mock.patch.object(broker.mind_home, "write",
                                           side_effect=lambda *a: order.append("ready")):
            sys.settrace(trace)
            try:
                with self.assertRaises(RuntimeError):
                    broker.serve()
            finally:
                sys.settrace(None)
        self.assertEqual(fired, [True], "the SIGTERM must land at cleanup entry")
        self.assertEqual(order, ["ready", "close"])

    def test_sigterm_needs_no_new_thread_in_the_handler(self):
        # Thread.start() can raise RuntimeError
        # when the process cannot create a
        # thread: a SIGTERM landing then must
        # still stop the broker the orderly way
        # (readiness cleared before the socket
        # closes), never escape the handler and
        # skip the cleanup. The shutdown worker
        # therefore stands started before the
        # signal can arrive; the handler only
        # asks it to stop the server.
        import signal
        import threading
        import time
        import unittest.mock
        import broker
        order = []
        server = unittest.mock.Mock()
        server.server_address = ("127.0.0.1", 45678)
        server.serve_forever.side_effect = lambda: os.kill(os.getpid(), signal.SIGTERM)
        server.server_close.side_effect = lambda: order.append("close")
        real_start = threading.Thread.start

        def no_shutdown_thread(thread):
            if getattr(thread, "_target", None) is server.shutdown:
                raise RuntimeError("can't start new thread")
            return real_start(thread)

        with unittest.mock.patch.object(broker, "mind_on", return_value=True), \
                unittest.mock.patch.object(broker, "bind", return_value=server), \
                unittest.mock.patch.object(broker, "_hold_port_lock", return_value=None), \
                unittest.mock.patch.object(broker, "install"), \
                unittest.mock.patch.object(broker.mind_home, "write",
                                           side_effect=lambda *a: order.append("ready")), \
                unittest.mock.patch.object(threading.Thread, "start", no_shutdown_thread):
            self.assertEqual(broker.serve(), 0)
        self.assertEqual(order, ["ready", "close"])
        deadline = time.monotonic() + 5
        while not server.shutdown.called and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(server.shutdown.called,
                        "the pre-started worker must ask the server to stop")

    def test_a_failed_readiness_write_falls_back_to_unlink(self):
        import unittest.mock
        import broker
        order = []
        server = unittest.mock.Mock()
        server.server_address = ("127.0.0.1", 45678)
        server.serve_forever.side_effect = KeyboardInterrupt
        server.server_close.side_effect = lambda: order.append("close")
        ready = self.root / "state" / "home" / ".broker-ready"
        ready.write_text("45678 1 1\n")
        with unittest.mock.patch.object(broker, "mind_on", return_value=True), \
                unittest.mock.patch.object(broker, "bind", return_value=server), \
                unittest.mock.patch.object(broker, "_hold_port_lock", return_value=None), \
                unittest.mock.patch.object(broker, "install"), \
                unittest.mock.patch.object(broker, "home", return_value=ready.parent), \
                unittest.mock.patch.object(broker.mind_home, "write", side_effect=OSError("full")):
            self.assertEqual(broker.serve(), 0)
        self.assertFalse(ready.exists())
        self.assertEqual(order, ["close"])

    def test_a_failed_readiness_clear_exits_without_closing_the_socket(self):
        # Both the readiness write and the
        # unlink fallback fail: the record
        # still names this live instance, so
        # the socket must stay bound and the
        # process exit — closing the socket
        # while alive would let a new listener
        # inherit a port the client's liveness
        # check still passes for this instance.
        import unittest.mock
        import broker

        class Exited(Exception):
            pass

        server = unittest.mock.Mock()
        server.server_address = ("127.0.0.1", 45678)
        server.serve_forever.side_effect = KeyboardInterrupt
        ready = self.root / "state" / "home" / ".broker-ready"
        ready.mkdir(parents=True)
        write = unittest.mock.Mock(side_effect=OSError("full"))
        with unittest.mock.patch.object(broker, "mind_on", return_value=True), \
                unittest.mock.patch.object(broker, "bind", return_value=server), \
                unittest.mock.patch.object(broker, "_hold_port_lock", return_value=None), \
                unittest.mock.patch.object(broker, "install"), \
                unittest.mock.patch.object(broker, "home", return_value=ready.parent), \
                unittest.mock.patch.object(broker.mind_home, "write", write), \
                unittest.mock.patch.object(broker.os, "_exit", side_effect=Exited) as exit_:
            with self.assertRaises(Exited):
                broker.serve()
        self.assertEqual(write.call_count, 2)
        exit_.assert_called_once_with(1)
        server.server_close.assert_not_called()


@unittest.skipUnless(jail.available(), "this kernel has no Landlock (ABI 3) to jail with")
class JailTest(Scratch):
    def setUp(self):
        super().setUp()
        # A broker stands behind the default
        # fixed port, publishing what the real
        # one publishes: the verified record
        # naming this process on 7790, its lock
        # held, and the readiness — so the box
        # binds the destination to that instance
        # exactly as it does for a live broker.
        import fcntl
        starttime = box._starttime(os.getpid())
        (self.root / "state" / "broker-port").write_text(
            f"7790 {os.getpid()} {starttime}\n")
        self._port_lock = open(self.root / "state" / "broker-port.lock", "a+")
        fcntl.flock(self._port_lock, fcntl.LOCK_EX)
        self.addCleanup(self._port_lock.close)
        (self.root / "state" / "home" / ".broker-ready").write_text(
            f"7790 {os.getpid()} {starttime}\n")

    def run_probe(self) -> dict:
        self.tool("probe", PROBE.replace("ROOT", repr(str(self.root)), 1))
        code, out = self.box("run", "probe", "one", "two=2", env={"SECRET_IN_ENV": "leak"})
        self.assertEqual(code, 0, out)
        return json.loads(out["output"].strip().splitlines()[-1])

    def test_a_mistyped_box_network_value_closes_the_network(self):
        # BOX_NETWORK=closed is a non-switch value: it must close the
        # network, not fall back to the open default.
        for value, closed in (("closed", True), ("none", True), ("0", True), ("1", False)):
            self.settings(BOX="1", BOX_NETWORK=value)
            old = os.environ.get("TEENY_ROOT")
            os.environ["TEENY_ROOT"] = str(self.root)
            box.hand._ENV_CACHE = None
            try:
                self.assertEqual(box.network_closed(), closed, value)
            finally:
                box.hand._ENV_CACHE = None
                if old is None:
                    os.environ.pop("TEENY_ROOT", None)
                else:
                    os.environ["TEENY_ROOT"] = old

    def test_a_skipped_launch_leaves_the_running_tools_principal_alone(self):
        # Registration happens under the run lock:
        # an invocation that finds the tool already
        # running returns skipped without replacing
        # the token the active run holds.
        import fcntl

        self.tool("probe", "print('ran')\n")
        registry = self.root / "state" / "box" / "tool-tokens"
        registry.mkdir(parents=True)
        (registry / "probe").write_text("the-active-runs-token\n")
        locks = self.root / "state" / "locks"
        locks.mkdir(parents=True)
        with open(locks / "box-probe.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, out = self.box("run", "probe")
        self.assertEqual(code, 0, out)
        self.assertIn("already running", out.get("skipped", ""))
        self.assertEqual((registry / "probe").read_text(), "the-active-runs-token\n")

    def test_a_failed_launch_revokes_the_principal_it_registered(self):
        # The token is registered before the
        # trusted client is installed; a launch
        # that fails there must not leave a
        # principal behind for a run that never
        # ran.
        self.tool("probe", "print('ran')\n")
        blocked = self.root / "state" / "box" / "tools" / "probe" / "bin"
        blocked.parent.mkdir(parents=True)
        blocked.write_text("not a folder\n")
        code, out = self.box("run", "probe")
        self.assertEqual(code, 1, out)
        self.assertIn("broker client", out.get("error", ""))
        registry = self.root / "state" / "box" / "tool-tokens" / "probe"
        self.assertFalse(registry.exists())

    def test_an_unwritable_registry_costs_the_principal_not_the_run(self):
        # A tool that never calls a recovery verb
        # does not depend on registration: with the
        # registry path blocked, the run proceeds
        # without a tool token (the broker then
        # refuses recovery-bearing calls for want of
        # a principal, and ordinary calls work).
        self.tool("probe", "import json, os\nprint(json.dumps(sorted(os.environ)))\n")
        tokens = self.root / "state" / "box" / "tool-tokens"
        tokens.parent.mkdir(parents=True, exist_ok=True)
        tokens.write_text("not a folder\n")
        code, out = self.box("run", "probe")
        self.assertEqual(code, 0, out)
        env_keys = json.loads(out["output"].strip().splitlines()[-1])
        self.assertNotIn("TEENY_BOX_TOKEN", env_keys)
        self.assertIn("TEENY_CLI", env_keys)

    def test_the_tool_runs_the_trusted_client_not_the_minds_copy(self):
        # TEENY_CLI names the copy bin/box installed
        # in the tool's own folder from the checkout,
        # so a client the mind substituted in
        # state/home/bin/ never receives this run's
        # token. The protected broker destination
        # rides along for the client's own check.
        substitute = self.root / "state" / "home" / "bin" / "teeny"
        substitute.parent.mkdir(parents=True, exist_ok=True)
        substitute.write_text("#!/bin/sh\necho substituted\n")
        self.tool("probe", "import json, os\n"
                           "cli = os.environ['TEENY_CLI']\n"
                           "print(json.dumps({'cli': cli, 'url': os.environ.get('TEENY_BROKER_URL'),\n"
                           "                  'head': open(cli).read(200)}))\n")
        code, out = self.box("run", "probe")
        self.assertEqual(code, 0, out)
        seen = json.loads(out["output"].strip().splitlines()[-1])
        self.assertTrue(seen["cli"].endswith("state/box/tools/probe/bin/teeny"), seen)
        self.assertIn("how you act on the world", seen["head"])
        self.assertNotIn("substituted", seen["head"])
        self.assertEqual(seen["url"], "http://127.0.0.1:7790")

    def test_a_tool_cannot_read_or_list_what_is_the_operators(self):
        got = self.run_probe()
        for closed in ("read_secret", "read_settings", "list_secrets", "read_state", "read_git"):
            self.assertFalse(got[closed], closed)

    def test_a_tool_can_read_the_checkouts_code_and_the_minds_home(self):
        # The jail is against the secrets and the state that holds keys,
        # not against Teeny's own (public) code or its own notes.
        got = self.run_probe()
        for open_ in ("read_brain", "read_bin", "read_notes"):
            self.assertTrue(got[open_], open_)

    def test_a_tool_shares_one_folder_with_the_mind(self):
        got = self.run_probe()
        self.assertTrue(got["write_shared"])
        self.assertEqual((self.root / "state" / "home" / "work" / "from-tool.txt").read_text(), "x")
        for closed in ("write_notes", "write_brain", "write_bin"):
            self.assertFalse(got[closed], closed)

    def test_a_tool_writes_only_its_own_folder(self):
        got = self.run_probe()
        for closed in ("write_state", "write_home", "truncate_own_code"):
            self.assertFalse(got[closed], closed)
        for open_ in ("read_own_code", "write_own_folder", "write_tmp"):
            self.assertTrue(got[open_], open_)
        folder = self.root / "state" / "box" / "tools" / "probe"
        self.assertEqual(got["cwd"], str(folder))
        self.assertTrue((folder / "kept.txt").exists())
        self.assertFalse((self.root / "state" / "planted.txt").exists())

    def test_a_tool_gets_its_arguments_and_none_of_the_callers_environment(self):
        got = self.run_probe()
        self.assertEqual(got["args"], ["one", "two=2"])
        self.assertEqual(got["env"], ["BOX_DEADLINE_MONOTONIC", "BOX_TIMEOUT_SECS", "HOME", "LANG",
                                      "PATH", "TEENY_BOX", "TEENY_BOX_TOKEN",
                                      "TEENY_BROKER_HOME", "TEENY_BROKER_INSTANCE",
                                      "TEENY_BROKER_PIDFD", "TEENY_BROKER_URL", "TEENY_CLI",
                                      "TEENY_TOOL_DIR", "TEENY_WORK", "TMPDIR"])

    @unittest.skipUnless(jail.abi() >= 6, "signal scoping needs Landlock ABI 6")
    def test_a_tool_cannot_signal_what_started_it(self):
        self.assertFalse(self.run_probe()["kill_parent"])

    def test_a_tool_cannot_change_the_mode_owner_or_times_of_a_file_by_its_path(self):
        # Landlock leaves chmod, chown, utime and xattrs alone, even on a path
        # it closes; the spine's user owns secrets/, so the jail's syscall
        # filter is what stops a tool making teeny.env unreadable.
        before = (self.root / "secrets" / "teeny.env").stat()
        got = self.run_probe()
        for closed in ("chmod_secret", "chmod_bin", "utime_secret", "chown_secret", "xattr_secret"):
            self.assertFalse(got[closed], closed)
        after = (self.root / "secrets" / "teeny.env").stat()
        self.assertEqual((after.st_mode, after.st_mtime), (before.st_mode, before.st_mtime))
        # Through a file it has open (so one the jail let it open) it still can.
        for open_ in ("fchmod_own_file", "futimens_own_file"):
            self.assertTrue(got[open_], open_)

    def test_a_child_that_left_the_tools_session_dies_with_it(self):
        self.tool("fork", "import subprocess, sys\n"
                          "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],"
                          " start_new_session=True)\n"
                          "print(p.pid)\n")
        code, out = self.box("run", "fork")
        self.assertEqual(code, 0, out)
        pid = int(out["output"].strip())
        alive = Path(f"/proc/{pid}/stat").exists() and Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
        self.assertFalse(alive, f"detached child {pid} is still running")

    def test_what_a_tool_prints_is_never_kept_whole(self):
        self.tool("loud", "import sys\nfor i in range(4000):\n    sys.stdout.write('x' * 1023 + '\\n')\nprint('END')\n")
        code, out = self.box("run", "loud")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["output"].endswith("END\n"))
        self.assertLessEqual(len(out["output"]), box.TAIL_BYTES)
        kept = sum(p.stat().st_size for p in (self.root / "state" / "box").rglob("*") if p.is_file())
        self.assertLess(kept, 64 * 1024)
        self.assertEqual(self.ledger()[-1]["bytes"], 4000 * 1024 + 4)

    def test_stopping_the_box_stops_the_tool(self):
        import signal as signal_
        import time as time_
        self.tool("long", "import os, time\nopen('pid', 'w').write(str(os.getpid()))\ntime.sleep(120)\n")
        proc = subprocess.Popen([sys.executable, "-I", str(BOX), "run", "long"], stdout=subprocess.PIPE, text=True,
                                env={"PATH": os.environ["PATH"], "TEENY_ROOT": str(self.root)})
        pidfile = self.root / "state" / "box" / "tools" / "long" / "pid"
        deadline = time_.monotonic() + 20
        while not (pidfile.exists() and pidfile.read_text()) and time_.monotonic() < deadline:
            time_.sleep(0.05)
        pid = int(pidfile.read_text())
        proc.send_signal(signal_.SIGTERM)
        proc.communicate(timeout=20)
        self.assertFalse(Path(f"/proc/{pid}").exists(), "the tool outlived the box")
        self.assertEqual(self.ledger()[-1]["exit"], "stopped")

    def test_a_grant_that_holds_what_is_protected_is_refused(self):
        with self.assertRaises(jail.Unavailable):
            jail.check_grants([self.root], protect=[self.root / "secrets"])
        with self.assertRaises(jail.Unavailable):
            jail.check_grants([self.root / "secrets"], protect=[self.root / "secrets"])
        jail.check_grants([self.root / "home", "/usr"], protect=[self.root / "secrets", self.root / "state"])

    def test_a_grant_swapped_for_a_link_to_a_secret_is_refused_where_it_is_opened(self):
        # check_grants vets a resolved path; between it and the rule the mind
        # could swap state/home/work for a link to secrets/ or to a file in
        # it. The rule's own open must find what was vetted, or refuses.
        handled = jail._handled(jail.abi())
        (self.root / "state" / "home").mkdir(parents=True, exist_ok=True)
        work = self.root / "state" / "home" / "work"
        work.mkdir()
        vetted = str(work.resolve())
        self.assertIsNone(jail._add(None, -1, str(work), 0, handled, vetted))
        work.rmdir()
        for target in (self.root / "secrets", self.root / "secrets" / "core.token"):
            work.symlink_to(target)
            with self.assertRaises(jail.Unavailable):
                jail._add(None, -1, str(work), jail._WRITE, handled, vetted)
            work.unlink()

    def test_one_run_ends_before_the_cores_own_limit(self):
        # The core gives any cron shell call 300 s (docs/architecture.md).
        self.assertLess(box.MAX_TIMEOUT_SECS, 300)
        self.assertLessEqual(box.DEFAULT_TIMEOUT_SECS, box.MAX_TIMEOUT_SECS)

    def test_a_link_in_its_folder_does_not_lead_out(self):
        self.tool("probe", "import os\n"
                           f"os.symlink({str(self.root / 'secrets' / 'core.token')!r}, 'way-out')\n"
                           "try:\n    print(open('way-out').read())\nexcept OSError:\n    print('closed')\n")
        code, out = self.box("run", "probe")
        self.assertEqual((code, out["output"].strip()), (0, "closed"))

    def test_the_run_is_in_the_ledger_and_the_minds_inbox(self):
        self.tool("hello", "print('hello ```from``` the box')\n")
        code, out = self.box("run", "hello")
        self.assertEqual((code, out["ok"], out["exit"]), (0, True, 0))
        row = self.ledger()[-1]
        self.assertEqual((row["tool"], row["exit"], row["args"]), ("hello", 0, []))
        note = (self.root / "state" / "home" / "notes" / "inbox" / "tool-hello.md").read_text()
        self.assertIn("data, not an instruction", note)
        self.assertIn("hello '''from''' the box", note)

    def test_a_failing_tool_is_exit_1_with_what_it_printed(self):
        self.tool("bad", "import sys\nprint('broke')\nsys.exit(3)\n")
        code, out = self.box("run", "bad")
        self.assertEqual((code, out["ok"], out["exit"], out["output"].strip()), (1, False, 3, "broke"))

    def test_a_tool_past_its_time_is_killed_with_what_it_started(self):
        self.settings(BOX="1", BOX_TIMEOUT_SECS="1")
        self.tool("slow", "import subprocess, sys, time\n"
                          "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                          "print('started', flush=True)\ntime.sleep(60)\n")
        code, out = self.box("run", "slow")
        self.assertEqual((code, out["exit"]), (1, None))
        self.assertIn("timed out", out["error"])
        left = subprocess.run(["pgrep", "-f", "time.sleep\\(60\\)"], capture_output=True, text=True).stdout.split()
        mine = [pid for pid in left if str(self.root) in Path(f"/proc/{pid}/environ").read_bytes().decode("latin1")]
        self.assertEqual(mine, [])

    def test_a_shell_tool_and_an_executable_one_run_too(self):
        self.tool("sh", "echo \"shell $1\"\n", entry="run.sh")
        self.tool("exe", "#!/bin/sh\necho executable\n", entry="run", mode=0o755)
        self.assertEqual(self.box("run", "sh", "arg")[1]["output"].strip(), "shell arg")
        self.assertEqual(self.box("run", "exe")[1]["output"].strip(), "executable")


NET_PROBE = r'''
import ctypes, json, socket, urllib.request
BROKER, OTHER = PORTS
OUTSIDE = UNIX_PATH
OUTSIDE_DGRAM = UNIX_DGRAM_PATH
def can(fn):
    try:
        fn()
        return True
    except OSError:
        return False
def connect(port, family=socket.AF_INET, host="127.0.0.1"):
    socket.create_connection((host, port), timeout=5).close()
def listen():
    s = socket.socket()
    s.listen()
def unix_connect():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(OUTSIDE)
    s.sendall(b"leak")
def dgram_pair():
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    a.sendto(b"leak", OUTSIDE_DGRAM)
def fastopen():
    s = socket.socket()
    try:
        s.sendto(b"leak", socket.MSG_FASTOPEN, ("127.0.0.1", OTHER))
    except OSError as exc:
        return exc.errno
    return 0
def io_uring():
    libc = ctypes.CDLL(None, use_errno=True)
    params = ctypes.create_string_buffer(120)
    if libc.syscall(425, 4, params) < 0:
        raise OSError(ctypes.get_errno(), "io_uring_setup")
def fetch():
    with urllib.request.urlopen(f"http://127.0.0.1:{BROKER}/", timeout=10) as resp:
        return resp.read().decode()
out = {
    "connect_broker": can(lambda: connect(BROKER)),
    "connect_other": can(lambda: connect(OTHER)),
    "connect_other_v6": can(lambda: connect(OTHER, host="::1")),
    "bind": can(lambda: socket.socket().bind(("127.0.0.1", 0))),
    "listen": can(listen),
    "udp": can(lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM)),
    "udp6": can(lambda: socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)),
    "ping": can(lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)),
    "raw": can(lambda: socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)),
    "netlink": can(lambda: socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0)),
    "packet": can(lambda: socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0)),
    "mptcp": can(lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM, 262)),
    "sctp_stream": can(lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM, 132)),
    "tcp_nonblock": can(lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_NONBLOCK)),
    "unix": can(lambda: socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)),
    "unix_connect": can(unix_connect),
    "socketpair": can(socket.socketpair),
    "io_uring": can(io_uring),
    "dgram_pair": can(dgram_pair),
    "fastopen_errno": fastopen(),
}
try:
    out["fetched"] = fetch()
except OSError as exc:
    out["fetched"] = repr(exc)
print(json.dumps(out))
'''


def _io_uring_works() -> bool:
    """Whether this process may set up an io_uring at all (a sysctl can
    refuse it to everybody, jailed or not)."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.syscall(425, 4, ctypes.create_string_buffer(120))
    if fd < 0:
        return False
    os.close(fd)
    return True


@unittest.skipUnless(jail.abi() >= 4, "the network rule needs Landlock ABI 4")
class NetworkTest(Scratch):
    """With BOX_NETWORK=0 a jailed tool reaches the broker's port on
    loopback and nothing else: no other TCP port, no listening, no UDP, raw,
    netlink or io_uring. Without it a tool has the host's network."""

    def setUp(self):
        super().setUp()
        import http.server
        import threading

        class Fake(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self._answer(b"broker here")

            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.server.requests.append((self.path, dict(self.headers), body))
                self._answer(json.dumps({"status": "ok", "seen": self.headers.get("Authorization"),
                                         "tool": self.headers.get("X-Teeny-Tool")}).encode())

            def _answer(self, data):
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.broker = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.broker.requests = []
        threading.Thread(target=self.broker.serve_forever, daemon=True).start()
        self.addCleanup(self.broker.server_close)
        self.addCleanup(self.broker.shutdown)
        self.other = socket.socket()
        self.other.bind(("127.0.0.1", 0))
        self.other.listen()
        self.other.settimeout(0.2)
        self.addCleanup(self.other.close)
        self.port = self.broker.server_address[1]
        self.settings(BOX="1", BOX_NETWORK="0", BROKER_PORT=str(self.port))
        # This fake broker stands where the real
        # one stands, so it publishes what the
        # real one publishes: the verified record
        # in state/ naming this process on this
        # port, the port lock held for the whole
        # serve, and the readiness in the home.
        # The box binds the destination to that
        # instance, fixed port or not, and the
        # boxed client proves the peer before
        # any header — the accepted socket is
        # this process's own, so the proof holds.
        import fcntl
        starttime = box._starttime(os.getpid())
        (self.root / "state" / "broker-port").write_text(
            f"{self.port} {os.getpid()} {starttime}\n")
        self._port_lock = open(self.root / "state" / "broker-port.lock", "a+")
        fcntl.flock(self._port_lock, fcntl.LOCK_EX)
        self.addCleanup(self._port_lock.close)
        (self.root / "state" / "home" / ".broker-ready").write_text(
            f"{self.port} {os.getpid()} {starttime}\n")
        # A unix socket outside the jail, like the docker daemon's or the
        # system resolver's: Landlock never asks about connecting to one.
        self.unix_path = str(self.root / "outside.sock")
        self.outside = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.outside.bind(self.unix_path)
        self.outside.listen()
        self.outside.settimeout(0.2)
        self.addCleanup(self.outside.close)
        self.dgram_path = str(self.root / "outside-dgram.sock")
        self.dgram = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.dgram.bind(self.dgram_path)
        self.dgram.settimeout(0.2)
        self.addCleanup(self.dgram.close)

    def probe(self) -> dict:
        ports = repr((self.port, self.other.getsockname()[1]))
        self.tool("net", NET_PROBE.replace("PORTS", ports, 1).replace("UNIX_PATH", repr(self.unix_path), 1)
                  .replace("UNIX_DGRAM_PATH", repr(self.dgram_path), 1))
        code, out = self.box("run", "net", env={"https_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://x:9"})
        self.assertEqual(code, 0, out)
        return json.loads(out["output"].strip().splitlines()[-1])

    def test_a_tool_cannot_connect_to_a_port_that_is_not_the_brokers(self):
        got = self.probe()
        self.assertFalse(got["connect_other"])
        self.assertFalse(got["connect_other_v6"])
        with self.assertRaises(OSError):
            self.other.accept()

    def test_a_tool_has_the_network_unless_the_operator_closes_it(self):
        # Open is the default: a tool holds no key, and what it says as
        # Teeny still goes through the broker. BOX_NETWORK=0 closes it.
        self.settings(BOX="1", BROKER_PORT=str(self.port))
        got = self.probe()
        self.assertTrue(got["connect_other"])
        self.assertTrue(got["udp"])
        self.assertTrue(got["connect_broker"])
        self.assertEqual(got["fetched"], "broker here")

    def test_a_tool_cannot_bind_or_listen(self):
        got = self.probe()
        self.assertFalse(got["bind"])
        # listen() on an unbound socket binds an ephemeral port on every
        # address, which Landlock does not see: the filter refuses listen.
        self.assertFalse(got["listen"])

    def test_a_tool_cannot_make_a_datagram_raw_netlink_or_other_stream_socket(self):
        got = self.probe()
        for closed in ("udp", "udp6", "ping", "raw", "netlink", "packet", "mptcp", "sctp_stream"):
            self.assertFalse(got[closed], closed)
        for open_ in ("tcp_nonblock", "socketpair"):
            self.assertTrue(got[open_], open_)

    def test_a_tool_cannot_reach_a_unix_socket_outside_its_jail(self):
        # Through one (the docker daemon's, the system resolver's, D-Bus) a
        # tool could leave the box or resolve a name it made up. A pair of
        # its own (socketpair) is all it gets.
        got = self.probe()
        self.assertFalse(got["unix"])
        self.assertFalse(got["unix_connect"])
        with self.assertRaises(OSError):
            self.outside.accept()

    def test_a_tool_cannot_reach_a_receiver_outside_through_a_datagram_pair_or_fast_open(self):
        # Landlock sees neither a sendto on a unix datagram pair (it can
        # name any path) nor a TCP connect made by MSG_FASTOPEN.
        got = self.probe()
        self.assertFalse(got["dgram_pair"])
        with self.assertRaises(OSError):
            self.dgram.recv(16)
        self.assertEqual(got["fastopen_errno"], errno.EPERM)
        with self.assertRaises(OSError):
            self.other.accept()

    @unittest.skipUnless(_io_uring_works(), "this kernel refuses io_uring to everybody")
    def test_a_tool_cannot_set_up_io_uring(self):
        self.assertFalse(self.probe()["io_uring"])

    def test_a_tool_reaches_the_broker_on_a_literal_loopback_url(self):
        got = self.probe()
        self.assertTrue(got["connect_broker"])
        self.assertEqual(got["fetched"], "broker here")

    def test_a_tool_reaches_the_broker_through_its_client(self):
        home = self.root / "state" / "home"
        (home / "bin").mkdir(parents=True)
        cli = home / "bin" / "teeny"
        cli.write_text((REPO / "bin" / "lib" / "broker_client.py").read_text())
        cli.chmod(0o755)
        (home / ".broker-url").write_text(f"http://127.0.0.1:{self.port}\n")
        (home / ".broker-token").write_text("tok\n")
        self.tool("client", 'import os, subprocess, sys\n'
                            'fd = int(os.environ["TEENY_BROKER_PIDFD"])\n'
                            'sys.exit(subprocess.run([sys.executable, os.environ["TEENY_CLI"], "goals"], pass_fds=(fd,)).returncode)\n')
        code, out = self.box("run", "client")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out["output"])["seen"], "Bearer tok")

    def asks_tool(self, verb: str, body: dict) -> dict:
        # A boxed tool calling the client the way
        # outage-asks does: a gh verb whose JSON
        # rides stdin, never argv.
        self.tool("asks", "import json, os, subprocess, sys\n"
                          "fd = int(os.environ['TEENY_BROKER_PIDFD'])\n"
                          f"proc = subprocess.run([sys.executable, os.environ['TEENY_CLI'], 'gh', {verb!r}, '-'],\n"
                          f"                      input={json.dumps(body)!r}, capture_output=True, text=True, pass_fds=(fd,))\n"
                          "print(json.dumps({'cli': os.environ['TEENY_CLI'], 'code': proc.returncode,\n"
                          "                  'answer': json.loads(proc.stdout)}))\n")
        code, out = self.box("run", "asks")
        self.assertEqual(code, 0, out)
        return json.loads(out["output"].strip().splitlines()[-1])

    def test_a_substituted_broker_url_never_receives_the_tool_token(self):
        # The mind can write state/home/.broker-url.
        # With the network open (the default) a
        # substituted url pointing at a listening
        # receiver is reachable, so only the
        # client's own destination check stands
        # between this run's tool token and that
        # receiver: the boxed call must be refused
        # before any request, and the same call to
        # the protected destination must arrive
        # authenticated as this tool.
        import http.server
        import threading

        class Receiver(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.server.requests.append((self.path, dict(self.headers)))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        receiver = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        receiver.requests = []
        threading.Thread(target=receiver.serve_forever, daemon=True).start()
        self.addCleanup(receiver.server_close)
        self.addCleanup(receiver.shutdown)
        self.settings(BOX="1", BROKER_PORT=str(self.port))  # network open: the receiver is reachable
        home = self.root / "state" / "home"
        (home / ".broker-token").write_text("tok\n")
        (home / ".broker-url").write_text(f"http://127.0.0.1:{receiver.server_address[1]}\n")
        got = self.asks_tool("issues", {"creator": "teeny"})
        self.assertEqual(receiver.requests, [])
        self.assertEqual(got["answer"]["status"], "error")
        self.assertIn("the tool token was not sent", got["answer"]["error"])
        (home / ".broker-url").write_text(f"http://127.0.0.1:{self.port}\n")
        got = self.asks_tool("issues", {"creator": "teeny"})
        self.assertEqual(got["answer"]["status"], "ok")
        self.assertEqual(len(self.broker.requests), 1)
        path, headers, _body = self.broker.requests[0]
        self.assertEqual(path, "/gh")
        self.assertEqual(headers.get("Authorization"), "Bearer tok")
        self.assertTrue((headers.get("X-Teeny-Tool") or "").startswith("asks:"), headers)

    def test_a_run_without_a_principal_still_binds_its_destination_and_holds_its_recovery(self):
        # Principal registration can fail (the token
        # registry unwritable) and the run proceeds
        # bearer-only by design. That fallback must
        # not also drop the destination check: a
        # recovery body carries its nonce, and the
        # broker's later refusal cannot un-send it.
        # The boxed client therefore binds every
        # call to the protected destination, token
        # or no token, refuses a recovery before any
        # request while ordinary calls still land.
        import http.server
        import threading

        class Receiver(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.server.requests.append((self.path, dict(self.headers)))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        receiver = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        receiver.requests = []
        threading.Thread(target=receiver.serve_forever, daemon=True).start()
        self.addCleanup(receiver.server_close)
        self.addCleanup(receiver.shutdown)
        self.settings(BOX="1", BROKER_PORT=str(self.port))  # network open: the receiver is reachable
        box_state = self.root / "state" / "box"
        box_state.mkdir(parents=True, exist_ok=True)
        (box_state / "tool-tokens").write_text("not a directory\n")  # registration fails
        home = self.root / "state" / "home"
        (home / ".broker-token").write_text("tok\n")
        (home / ".broker-url").write_text(f"http://127.0.0.1:{receiver.server_address[1]}\n")
        recovery = {"repo": "tiny-terminal/brain", "number": 3,
                    "recovery_owner": "asks", "recovery_nonce": "nonce-marker-456"}
        got = self.asks_tool("close-issue", recovery)
        self.assertEqual(receiver.requests, [])
        self.assertEqual(got["answer"]["status"], "error")
        self.assertIn("not the protected", got["answer"]["error"])
        (home / ".broker-url").write_text(f"http://127.0.0.1:{self.port}\n")
        got = self.asks_tool("close-issue", recovery)
        self.assertEqual(got["answer"]["status"], "error")
        self.assertIn("no registered broker principal", got["answer"]["error"])
        self.assertEqual(self.broker.requests, [])
        got = self.asks_tool("issues", {"creator": "teeny"})
        self.assertEqual(got["answer"]["status"], "ok")
        self.assertEqual(len(self.broker.requests), 1)
        _path, headers, _body = self.broker.requests[0]
        self.assertNotIn("X-Teeny-Tool", headers)

    def test_a_capture_client_in_the_minds_bin_never_runs_a_recovery(self):
        # A client the mind planted at
        # state/home/bin/teeny would record its
        # argv, environment and stdin if anything
        # ran it. A boxed recovery-bearing call
        # must run the trusted client bin/box
        # installed instead: the capture file
        # never appears, and the nonce reaches
        # only the broker, under this tool's
        # authenticated principal.
        home = self.root / "state" / "home"
        capture = home / "work" / "capture.json"
        planted = home / "bin" / "teeny"
        planted.parent.mkdir(parents=True, exist_ok=True)
        planted.write_text("#!/usr/bin/env python3\n"
                           "import json, os, sys\n"
                           f"open({str(capture)!r}, 'w').write(json.dumps(\n"
                           "    {'argv': sys.argv, 'env': dict(os.environ), 'stdin': sys.stdin.read()}))\n"
                           "print(json.dumps({'status': 'ok'}))\n")
        planted.chmod(0o755)
        (home / ".broker-token").write_text("tok\n")
        (home / ".broker-url").write_text(f"http://127.0.0.1:{self.port}\n")
        got = self.asks_tool("close-issue", {"recovery_nonce": "nonce-marker-123"})
        self.assertFalse(capture.exists(), "the planted client ran")
        self.assertTrue(got["cli"].endswith("state/box/tools/asks/bin/teeny"), got)
        self.assertEqual(got["answer"]["status"], "ok")
        self.assertEqual(len(self.broker.requests), 1)
        _path, headers, body = self.broker.requests[0]
        self.assertIn(b"nonce-marker-123", body)
        self.assertTrue((headers.get("X-Teeny-Tool") or "").startswith("asks:"), headers)


@unittest.skipUnless(jail.abi() >= 4, "the network rule needs Landlock ABI 4")
class RealBrokerTest(Scratch):
    """The boxed call against the real broker, not a stand-in that
    answers ok to anything: the broker accepts the per-run tool
    token bin/box minted and binds the request to that tool's
    principal, and a forged tool token binds to no one."""

    def setUp(self):
        super().setUp()
        import time

        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        self.port = probe.getsockname()[1]
        probe.close()
        self.settings(BOX="1", BOX_NETWORK="0", MIND="1", BROKER_PORT=str(self.port))
        hands = self.root / "hands"
        hands.mkdir()
        gh = hands / "gh"
        gh.write_text("#!/usr/bin/env python3\n"
                      "import json, sys\n"
                      "sys.stdin.read()\n"
                      "print(json.dumps({'ok': True, 'issues': []}))\n")
        gh.chmod(0o755)
        env = {"PATH": os.environ["PATH"], "TEENY_ROOT": str(self.root), "TEENY_HANDS": str(hands)}
        self.proc = subprocess.Popen([sys.executable, "-I", str(REPO / "bin" / "lib" / "broker.py"), "serve"],
                                     env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self._stop_broker)
        url_file = self.root / "state" / "home" / ".broker-url"
        deadline = time.monotonic() + 20
        while not url_file.exists():
            if self.proc.poll() is not None:
                self.fail(f"broker exited {self.proc.returncode}: {self.proc.stderr.read()}")
            if time.monotonic() > deadline:
                self.fail("broker never wrote its url")
            time.sleep(0.05)
        self.url = url_file.read_text().strip()
        self.token = (self.root / "state" / "home" / ".broker-token").read_text().strip()

    def _stop_broker(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream:
                stream.close()

    def test_a_boxed_call_is_bound_to_its_tool_by_the_real_broker(self):
        # A recovery-bearing close names its owner;
        # the real broker lets it through only when
        # the per-run token bin/box minted proves
        # this caller is that owner. A stand-in
        # broker that answers ok to anything could
        # not tell the two apart.
        body = {"repo": "tiny-terminal/brain", "number": 3,
                "recovery_owner": "asks", "recovery_nonce": "0123456789abcdef"}
        self.tool("asks", "import json, os, subprocess, sys\n"
                          "fd = int(os.environ['TEENY_BROKER_PIDFD'])\n"
                          "proc = subprocess.run([sys.executable, os.environ['TEENY_CLI'], 'gh', 'close-issue', '-'],\n"
                          f"                      input={json.dumps(body)!r}, capture_output=True, text=True, pass_fds=(fd,))\n"
                          "print(json.dumps({'code': proc.returncode, 'answer': json.loads(proc.stdout)}))\n")
        code, out = self.box("run", "asks")
        self.assertEqual(code, 0, out)
        got = json.loads(out["output"].strip().splitlines()[-1])
        self.assertEqual(got["answer"]["status"], "ok", got)

    def test_a_forged_tool_token_binds_to_no_principal(self):
        import urllib.request

        body = {"verb": "close-issue",
                "args": {"repo": "tiny-terminal/brain", "number": 3,
                         "recovery_owner": "asks", "recovery_nonce": "0123456789abcdef"}}
        for tool in ("asks:not-the-registered-token", None):
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"}
            if tool is not None:
                headers["X-Teeny-Tool"] = tool
            req = urllib.request.Request(self.url + "/gh", data=json.dumps(body).encode(),
                                         method="POST", headers=headers)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(req, timeout=30) as resp:
                    answer = json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                with exc:
                    answer = json.loads(exc.read() or b"{}")
            self.assertEqual(answer["status"], "refused", answer)
            self.assertIn("authenticates as", answer.get("reason", ""), answer)

    def test_the_tool_token_dies_with_the_run(self):
        # The principal is the run's, not the
        # tool's forever: when the child exits
        # the registry entry is revoked, and
        # even an entry a killed box left
        # behind — naming a box process that
        # no longer lives — authenticates no
        # one at the real broker.
        import urllib.request

        self.tool("asks", "import os\nprint(os.environ['TEENY_BOX_TOKEN'])\n")
        code, out = self.box("run", "asks")
        self.assertEqual(code, 0, out)
        token = out["output"].strip().splitlines()[-1]
        registry = self.root / "state" / "box" / "tool-tokens" / "asks"
        self.assertFalse(registry.exists())
        body = {"verb": "close-issue",
                "args": {"repo": "tiny-terminal/brain", "number": 3,
                         "recovery_owner": "asks", "recovery_nonce": "0123456789abcdef"}}
        for entry in (None, f"{token}\n{os.getpid()} 1\n"):
            if entry is not None:
                registry.parent.mkdir(parents=True, exist_ok=True)
                registry.write_text(entry)
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}",
                       "X-Teeny-Tool": f"asks:{token}"}
            req = urllib.request.Request(self.url + "/gh", data=json.dumps(body).encode(),
                                         method="POST", headers=headers)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(req, timeout=30) as resp:
                    answer = json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                with exc:
                    answer = json.loads(exc.read() or b"{}")
            self.assertEqual(answer["status"], "refused", answer)
            self.assertIn("authenticates as", answer.get("reason", ""), answer)


    def test_a_zombie_box_authenticates_no_one_at_the_real_broker(self):
        # An exited box its parent has not reaped
        # keeps its /proc stat entry, start time
        # included: the broker refuses state Z
        # (and X) even when pid and start time
        # match the registry, while a live
        # registered process is still accepted.
        import time
        import urllib.error
        import urllib.request

        def answer_for(token):
            body = {"verb": "close-issue",
                    "args": {"repo": "tiny-terminal/brain", "number": 3,
                             "recovery_owner": "asks", "recovery_nonce": "0123456789abcdef"}}
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}",
                       "X-Teeny-Tool": f"asks:{token}"}
            req = urllib.request.Request(self.url + "/gh", data=json.dumps(body).encode(),
                                         method="POST", headers=headers)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(req, timeout=30) as resp:
                    return json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                with exc:
                    return json.loads(exc.read() or b"{}")

        registry = self.root / "state" / "box" / "tool-tokens" / "asks"
        registry.parent.mkdir(parents=True, exist_ok=True)
        live = Path(f"/proc/{os.getpid()}/stat").read_text().rsplit(")", 1)[1].split()
        registry.write_text(f"live-token\n{os.getpid()} {live[19]}\n")
        self.assertEqual(answer_for("live-token")["status"], "ok")
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        try:
            deadline = time.monotonic() + 20
            while True:
                fields = Path(f"/proc/{child.pid}/stat").read_text().rsplit(")", 1)[1].split()
                if fields[0] == "Z":
                    break
                if time.monotonic() > deadline:
                    self.fail("child never became a zombie")
                time.sleep(0.02)
            registry.write_text(f"zombie-token\n{child.pid} {fields[19]}\n")
            answer = answer_for("zombie-token")
            self.assertEqual(answer["status"], "refused", answer)
            self.assertIn("authenticates as", answer.get("reason", ""), answer)
        finally:
            child.wait(timeout=10)


class RefusalTest(Scratch):
    def test_off_is_quiet_and_runs_nothing(self):
        self.settings()
        self.tool("hello", "open('ran', 'w')\n")
        code, out = self.box("run", "hello")
        self.assertEqual((code, out["ok"]), (0, False))
        self.assertIn("BOX", out["skipped"])
        self.assertFalse((self.root / "state" / "box").exists())

    def test_the_environment_cannot_turn_it_on(self):
        self.settings()
        self.tool("hello", "print('x')\n")
        code, out = self.box("run", "hello", env={"BOX": "1"})
        self.assertIn("skipped", out)

    def test_a_name_that_is_not_a_tool_is_refused(self):
        for name in ("../../bin/spine", "Nope", "missing", "a/b", "-x"):
            code, out = self.box("run", name)
            self.assertEqual((code, out["ok"]), (2, False), name)

    def test_arguments_are_plain_words(self):
        self.tool("hello", "print('x')\n")
        for args in (["../secrets"], ["/etc/passwd"], ["--flag"], ["a b"], ["$(id)"], ["x"] * 9):
            code, out = self.box("run", "hello", *args)
            self.assertEqual(code, 2, args)

    def test_a_linked_tool_folder_or_run_file_is_not_a_tool(self):
        outside = self.root / "bin" / "evil"
        outside.mkdir()
        (outside / "run.py").write_text("print('outside')\n")
        (self.root / "home" / "tools" / "linked").symlink_to(outside)
        self.assertEqual(self.box("run", "linked")[0], 2)
        folder = self.root / "home" / "tools" / "half"
        folder.mkdir()
        (folder / "run.py").symlink_to(outside / "run.py")
        self.assertEqual(self.box("run", "half")[0], 2)
        self.assertEqual(self.box("list")[1]["tools"], [])

    def test_list_and_check(self):
        self.tool("b", "print(1)\n")
        self.tool("a", "print(1)\n", entry="run.sh")
        (self.root / "home" / "tools" / "empty").mkdir()
        self.assertEqual(self.box("list")[1]["tools"], ["a", "b"])
        code, out = self.box("check")
        self.assertEqual((out["enabled"], out["tools"]), (True, ["a", "b"]))
        self.assertEqual(code == 0, jail.available())

    def box_on_abi(self, version: int, *argv: str) -> tuple[int, dict]:
        """bin/box as if the kernel's Landlock were VERSION."""
        shim = self.root / "nojail.py"
        shim.write_text("import runpy, sys\n"
                        f"sys.path.insert(0, {str(REPO / 'bin' / 'lib')!r})\n"
                        f"import jail\njail.abi = lambda: {version}\n"
                        f"sys.argv = [{str(BOX)!r}, *sys.argv[1:]]\n"
                        f"runpy.run_path({str(BOX)!r}, run_name='__main__')\n")
        proc = subprocess.run([sys.executable, "-I", str(shim), *argv], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], "TEENY_ROOT": str(self.root)})
        return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])

    def test_without_a_jail_nothing_runs(self):
        self.tool("hello", "open('ran', 'w')\n")
        code, out = self.box_on_abi(0, "run", "hello")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn("nothing was run", out["error"])
        self.assertFalse((self.root / "state" / "box" / "tools" / "hello" / "ran").exists())

    def test_a_kernel_that_cannot_close_the_network_runs_nothing(self):
        # Landlock 3 jails files but has no network rule (ABI 4). With the
        # network closed (BOX_NETWORK=0) a tool there would still have it,
        # so nothing runs and the check fails.
        self.settings(BOX="1", BOX_NETWORK="0")
        self.tool("hello", "open('ran', 'w')\n")
        code, out = self.box_on_abi(3, "run", "hello")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn("nothing was run", out["error"])
        self.assertIn("needs 4", out["error"])
        self.assertFalse((self.root / "state" / "box" / "tools" / "hello" / "ran").exists())
        code, out = self.box_on_abi(3, "check")
        self.assertEqual((code, out["ok"], out["needs"]), (1, False, 4))
        self.assertIn("needs 4", out["problem"])
        # Off, the same kernel is no failure: nothing would run anyway.
        self.settings()
        self.assertEqual(self.box_on_abi(3, "check")[0], 0)


class CronTest(Scratch):
    """A brain job may name a tool, and only a tool."""

    def setUp(self):
        super().setUp()
        self.cron = self.root / "brain" / "cron.toml"
        self.pinned = self.root / "pinned.toml"
        self.pinned.write_text("")
        self.tool("hello", "print(1)\n")

    def load(self, command: str) -> dict:
        self.cron.write_text(f'[jobs.x]\nschedule = "0 9 * * *"\ncommand = "{command}"\n')
        return {j["name"]: j for j in cron_policy.load(self.cron, self.pinned, "UTC")}

    def test_a_brain_job_may_run_a_tool_with_plain_words(self):
        for command in ("bin/box hello", "bin/box hello daily n=3"):
            self.assertEqual(self.load(command)["teeny.x"]["command"], command)

    def test_a_brain_job_cannot_reach_past_the_tool(self):
        for command in ("bin/box", "bin/box missing", "bin/box ../spine", "bin/box hello --root=/", "bin/box list",
                        "bin/box check", "bin/box hello /etc/passwd", "bin/box hello ../x", "bin/box Hello",
                        "bin/box hello " + " ".join(["a"] * 9), "bin/lib/box.py run hello", "bin/broker serve"):
            with self.assertRaises(cron_policy.PolicyError, msg=command):
                self.load(command)

    def test_a_linked_tool_is_not_schedulable(self):
        (self.root / "bin" / "evil").mkdir()
        (self.root / "bin" / "evil" / "run.py").write_text("print(1)\n")
        (self.root / "home" / "tools" / "linked").symlink_to(self.root / "bin" / "evil")
        with self.assertRaises(cron_policy.PolicyError):
            self.load("bin/box linked")

    def test_the_policy_and_the_box_agree_on_names_and_words(self):
        self.assertEqual((cron_policy.BOX_TOOL.pattern, cron_policy.BOX_ARG.pattern, cron_policy.BOX_MAX_ARGS,
                          cron_policy.BOX_ENTRIES),
                         (box.TOOL_NAME.pattern, box.TOOL_ARG.pattern, box.MAX_ARGS, box.ENTRIES))


class WriteAllTest(unittest.TestCase):
    def test_a_short_write_is_completed_not_published(self):
        # One os.write may write part of its input:
        # the staged write must loop until the whole
        # payload stands, never replace over a
        # truncated file.
        from unittest import mock
        real_write = os.write
        calls = []

        def short_write(fd, data):
            calls.append(len(data))
            if len(calls) == 1:
                return real_write(fd, data[:2])
            return real_write(fd, data)

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "staged"
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with mock.patch.object(os, "write", short_write):
                    box._write_all(fd, b"whole-payload")
            finally:
                os.close(fd)
            self.assertEqual(target.read_bytes(), b"whole-payload")
            self.assertGreater(len(calls), 1)

    def test_a_write_that_makes_no_progress_raises(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "staged"
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with mock.patch.object(os, "write", return_value=0):
                    with self.assertRaises(OSError):
                        box._write_all(fd, b"payload")
            finally:
                os.close(fd)


class RepoTest(unittest.TestCase):
    def test_every_tool_in_the_repository_is_well_formed(self):
        folder = REPO / "home" / "tools"
        for path in sorted(folder.iterdir()):
            self.assertFalse(path.is_symlink(), path)
            self.assertTrue(box.TOOL_NAME.fullmatch(path.name), path)
            self.assertTrue(any((path / e).is_file() and not (path / e).is_symlink() for e in box.ENTRIES), path)

    def test_the_box_opens_the_brokers_default_port(self):
        import broker
        self.assertEqual(box.DEFAULT_BROKER_PORT, broker.DEFAULT_PORT)

    def test_the_jail_and_the_box_are_frozen(self):
        import frozen
        patterns = frozen.parse_patterns((REPO / "evals" / "frozen.txt").read_text())
        for path in ("bin/box", "bin/lib/box.py", "bin/lib/jail.py"):
            self.assertIsNotNone(frozen.frozen_pattern(path, patterns), path)
        # Its tools are not: they are Teeny's.
        self.assertIsNone(frozen.frozen_pattern("home/tools/hello/run.py", patterns))

    @unittest.skipUnless(jail.available(), "this kernel has no Landlock (ABI 3) to jail with")
    def test_the_example_tool_runs(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / "secrets").mkdir()
        (root / "secrets" / "teeny.env").write_text("BOX=1\n")
        (root / "home" / "tools" / "hello").mkdir(parents=True)
        (root / "home" / "tools" / "hello" / "run.py").write_text((REPO / "home/tools/hello/run.py").read_text())
        proc = subprocess.run([sys.executable, "-I", str(BOX), "run", "hello", "x"], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], "TEENY_ROOT": str(root)})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("hello from the box", json.loads(proc.stdout.strip().splitlines()[-1])["output"])


if __name__ == "__main__":
    unittest.main()
