"""Application lifecycle, against real processes.

No display server and no GUI: these drive real child processes, the same way
tests/test_api.py::TestWaitForProcess already drives a real process to check
wait_for_process. Real ones matter here rather than a mock Popen -- the
behaviour under test is what happens to an actual process that declines to
die politely, and a mock would only ever confirm which methods were called.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

import pyguitest
from pyguitest import Application

# A process that ignores SIGTERM, which is what makes the kill fallback
# necessary rather than decorative. The real-world shape of this is an
# editor answering SIGTERM with a "Save changes?" dialog instead of exiting
# -- see docs/validation.md, where exactly that hung a live run.
STUBBORN = ["sh", "-c", 'trap "" TERM; sleep 30']
"""A process that ignores SIGTERM. POSIX-only, and necessarily so: Windows has
no SIGTERM to decline, and `terminate()` there is `TerminateProcess`, which a
process cannot refuse. The one test using this skips rather than pretending."""

SLEEP = [sys.executable, "-c", "import time; time.sleep(30)"]
"""A process that stays up until it is stopped.

The interpreter already running this suite, rather than `sleep`: that binary
does not exist on Windows, where it failed every test in this file. Nothing
here is about the program -- only about a process that is alive when the test
wants one -- so the most portable program there is, is the right one."""

EXITS = [sys.executable, "-c", ""]
"""A process that exits immediately and successfully -- `true`, portably."""


def echoing(text):
    """A command that prints `text` and exits, in place of `echo`."""
    return [sys.executable, "-c", f"print({text!r})"]


def process_exists(pid):
    """Whether the OS still has `pid`, on either platform.

    `os.kill(pid, 0)` is the POSIX probe for this and sends no signal at all.
    On Windows it is not a probe: every signal but `CTRL_C_EVENT` and
    `CTRL_BREAK_EVENT` goes to `TerminateProcess`, so asking the question there
    would *kill* a process that was still running -- a test that destroys the
    thing it is measuring. The process table answers it without touching
    anything, which is what `wait_for_process` is built on there anyway.
    """
    if sys.platform == "win32":
        return pid in pyguitest._process_table()
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def session():
    """A session over NullBackend -- deliberately not `connect()`.

    `start_app` is tier-1: it shells out to subprocess and never touches a
    backend, so nothing here needs a real one. Calling `connect()` instead
    composed live backends against the developer's actual desktop, which
    was wrong three ways at once: it raised a GNOME approval prompt at
    them, it left a cached D-Bus connection that broke
    test_portal_dbusmock's private bus when the suite ran in order, and it
    turned a 2-second file into a 56-second one. tests/test_api.py's own
    `session()` helper has always done it this way.
    """
    return pyguitest.Session(pyguitest.NullBackend(), pyguitest.detect())


class TestStopping(unittest.TestCase):
    def test_the_context_manager_stops_the_program(self):
        gui = session()
        with gui.start_app(SLEEP) as app:
            self.assertTrue(app.is_running())
            pid = app.pid
        self.assertFalse(app.is_running())
        self.assertIsNotNone(app.returncode)
        # Gone from the OS, not merely marked exited in this object: the pid
        # has been reaped by wait(), so nothing should still answer to it.
        self.assertFalse(process_exists(pid))

    def test_it_stops_even_when_the_block_raises(self):
        # The case the hand-rolled versions kept getting wrong: an exception
        # part way through must not leave the program running.
        gui = session()
        app = gui.start_app(SLEEP)
        with self.assertRaises(ZeroDivisionError):
            with app:
                1 / 0
        self.assertFalse(app.is_running())

    @unittest.skipIf(
        sys.platform == "win32",
        "no SIGTERM to ignore: terminate() is TerminateProcess there, which a "
        "process cannot decline, so the behaviour under test cannot exist",
    )
    def test_a_program_that_ignores_sigterm_is_killed(self):
        # Without the fallback this hangs forever; with a fallback that only
        # pretends, the process survives. Both are caught here.
        gui = session()
        app = gui.start_app(STUBBORN)
        time.sleep(0.3)  # let sh install its trap before signalling
        started = time.monotonic()
        status = app.stop(timeout=0.5)
        elapsed = time.monotonic() - started

        self.assertFalse(app.is_running())
        self.assertLess(elapsed, 10, "stop() did not bound its wait")
        # It took the kill path rather than exiting on SIGTERM: a killed
        # process reports -SIGKILL, a terminated one -SIGTERM or 0. Asserting
        # only "it is gone" would pass against a wrapper with no fallback.
        self.assertEqual(status, -9)

    def test_stop_is_idempotent(self):
        gui = session()
        app = gui.start_app(SLEEP)
        first = app.stop()
        second = app.stop()
        self.assertEqual(first, second)

    def test_stopping_an_already_exited_program_is_harmless(self):
        gui = session()
        app = gui.start_app(EXITS)
        app.wait(timeout=5)
        self.assertEqual(app.stop(), 0)


class _Unkillable:
    """A Popen-shaped process whose signals the kernel refuses.

    Not reachable with a real child -- SIGKILL to one's own child cannot be
    declined -- but exactly what the macOS application path can meet, where
    the process was forked by launchd and `os.kill` can answer EPERM.
    `macapp.BundleProcess` swallows that refusal by design (cleanup must not
    raise), so from `stop()`'s side the process simply never exits: which is
    what used to make the wait after `kill()` unbounded.
    """

    stdin = stdout = stderr = None
    pid = 4242
    returncode = None

    def __init__(self):
        self.signalled = []

    def poll(self):
        return None

    def terminate(self):
        self.signalled.append("terminate")

    def kill(self):
        self.signalled.append("kill")

    def wait(self, timeout=None):
        if timeout is None:
            raise AssertionError("stop() must not wait unbounded on a refusal")
        raise subprocess.TimeoutExpired(["unkillable"], timeout)


class TestAProcessThatCannotBeStopped(unittest.TestCase):
    """What `stop()` and `restart()` do when the kernel refuses the signals."""

    def application(self):
        process = _Unkillable()
        return process, Application(process, ["unkillable"], lambda: _Unkillable())

    def test_stop_bounds_its_wait_and_reports_still_running(self):
        process, app = self.application()
        started = time.monotonic()
        self.assertIsNone(app.stop(timeout=0.2))
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(process.signalled, ["terminate", "kill"])

    def test_a_refused_signal_is_reported_and_not_raised(self):
        process, app = self.application()
        refused = mock.Mock(side_effect=PermissionError(1, "not permitted"))
        with (
            mock.patch.object(process, "terminate", refused),
            mock.patch.object(process, "kill", refused),
        ):
            self.assertIsNone(app.stop(timeout=0.1))
        self.assertEqual(refused.call_count, 2)

    def test_restart_refuses_rather_than_orphaning_the_old_process(self):
        """Launching a second instance would leave the first unreachable."""
        _, app = self.application()
        with self.assertRaises(pyguitest.PyGUITestError) as caught:
            app.restart(timeout=0.2)
        self.assertIn("still running", str(caught.exception))

    def test_the_old_process_is_left_in_place_for_the_caller_to_see(self):
        process, app = self.application()
        with self.assertRaises(pyguitest.PyGUITestError):
            app.restart(timeout=0.2)
        self.assertIs(app.process, process)


class TestState(unittest.TestCase):
    def test_is_running_follows_the_process(self):
        gui = session()
        app = gui.start_app(SLEEP)
        try:
            self.assertTrue(app.is_running())
        finally:
            app.stop()
        self.assertFalse(app.is_running())

    @unittest.skipUnless(
        hasattr(os, "waitid"), "needs os.waitid to await an exit without reaping"
    )
    def test_returncode_stays_none_until_something_reaps_the_process(self):
        """The documented trap: exiting does not fill `returncode` in.

        `subprocess` sets the attribute from `poll()`/`wait()`, not from the
        exit, so a bare read straight after a program quits still answers
        None -- which reads as "still running" to a caller that tests it that
        way. Waited for with `WNOWAIT`, which is what makes this deterministic
        rather than a sleep: it blocks until the child has exited and leaves
        it reapable, so the read below is provably *after* the exit.
        """
        gui = session()
        app = gui.start_app(EXITS)
        os.waitid(os.P_PID, app.pid, os.WEXITED | os.WNOWAIT)

        self.assertIsNone(
            app.returncode, "the exit itself should not have filled returncode in"
        )
        self.assertEqual(app.poll(), 0)
        self.assertEqual(app.returncode, 0, "poll() should have filled it in")

    @unittest.skipUnless(
        hasattr(os, "waitid"), "needs os.waitid to await an exit without reaping"
    )
    def test_is_running_reaps_the_process_as_a_side_effect(self):
        """`is_running()` is a `poll()` underneath, so it also fills returncode.

        Worth pinning because it is why the assertions in this file can read
        `returncode` at all after calling `is_running()` -- and why a caller
        who never calls either sees None forever.
        """
        gui = session()
        app = gui.start_app(EXITS)
        os.waitid(os.P_PID, app.pid, os.WEXITED | os.WNOWAIT)

        self.assertIsNone(app.returncode)
        self.assertFalse(app.is_running())
        self.assertEqual(app.returncode, 0)

    def test_signalling_an_exited_process_is_silent_on_both_platforms(self):
        """terminate/kill/send_signal on a finished process do not raise.

        `subprocess` guards all three on `returncode` being set, which is what
        makes `stop()` idempotent and what lets a cleanup path call them
        without checking first.
        """
        gui = session()
        app = gui.start_app(EXITS)
        app.wait(timeout=10)

        app.terminate()
        app.kill()
        app.send_signal(signal.SIGTERM)

    def test_repr_says_which_program_and_whether_it_is_alive(self):
        gui = session()
        app = gui.start_app(SLEEP)
        try:
            self.assertIn("running", repr(app))
            self.assertIn("sleep", repr(app))
        finally:
            app.stop()
        self.assertIn("exited", repr(app))


class TestRestart(unittest.TestCase):
    def test_restart_gives_a_live_process_with_a_new_pid(self):
        gui = session()
        app = gui.start_app(SLEEP)
        try:
            first = app.pid
            self.assertIs(app.restart(), app)
            self.assertTrue(app.is_running())
            self.assertNotEqual(app.pid, first)
        finally:
            app.stop()

    def test_restart_reruns_the_same_command_and_options(self):
        # The options are rebuilt per launch rather than reused from a dict
        # the first launch mutated, so a restart is the same command run
        # again -- including the pipe this one asked for.
        gui = session()
        app = gui.start_app(echoing("hello"), stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(app.stdout.read().strip(), "hello")
            app.restart()
            self.assertEqual(app.stdout.read().strip(), "hello")
            self.assertEqual(app.command, echoing("hello"))
        finally:
            app.stop()
            app.stdout.close()

    def test_restart_closes_the_old_process_pipes(self):
        # Nothing can reach them once `.process` is replaced; left open, each
        # was reclaimed by the GC with a ResourceWarning under -X dev.
        gui = session()
        app = gui.start_app(echoing("hello"), stdout=subprocess.PIPE, text=True)
        try:
            old = app.process
            app.restart()
            self.assertTrue(old.stdout.closed)
            self.assertIsNot(app.process, old)
            self.assertFalse(app.stdout.closed)
        finally:
            app.stop()
            app.stdout.close()

    def test_restart_survives_buffered_input_the_dead_process_cannot_take(self):
        # `close()` on a buffered stdin flushes first, so a caller that wrote
        # without flushing has that write happen inside restart() -- after
        # stop() killed the only reader. The BrokenPipeError used to escape
        # from the middle of the cleanup: stdout/stderr left unclosed, and no
        # replacement launched.
        gui = session()
        app = gui.start_app(SLEEP, stdin=subprocess.PIPE, text=True)
        try:
            old = app.process
            # Small enough to sit in the buffer rather than reach the pipe.
            app.stdin.write("x")
            app.restart()
            self.assertIsNot(app.process, old)
            self.assertTrue(app.is_running())
            # The rest of the cleanup still ran, which is the half the raise
            # used to skip.
            self.assertTrue(old.stdin.closed)
        finally:
            app.stop()

    def test_restarting_an_already_exited_program_starts_it_again(self):
        gui = session()
        app = gui.start_app(EXITS)
        app.wait(timeout=5)
        try:
            app.restart()
            self.assertIsNotNone(app.process)
        finally:
            app.stop()


class TestItStillBehavesLikeAPopen(unittest.TestCase):
    """start_app used to return a Popen, and scripts were written for it.

    The forwarding is what lets those keep working, so it is pinned here
    rather than left to be discovered by someone's script breaking.
    """

    def test_the_members_scripts_actually_used_are_forwarded(self):
        gui = session()
        app = gui.start_app(SLEEP)
        try:
            self.assertIsInstance(app.pid, int)
            self.assertIsNone(app.poll())
            self.assertIsNone(app.returncode)
            app.terminate()
            self.assertIsInstance(app.wait(timeout=5), int)
        finally:
            app.stop()

    def test_the_hand_rolled_dance_still_works_unchanged(self):
        # Verbatim shape of what examples/04 and friends were written as.
        gui = session()
        process = gui.start_app(SLEEP)
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover - timing
            process.kill()
            process.wait()
        self.assertFalse(process.is_running())

    def test_anything_not_written_out_falls_through_to_the_popen(self):
        gui = session()
        app = gui.start_app(echoing("hi"), stdout=subprocess.PIPE, text=True)
        try:
            # communicate() is not one of the forwarded members.
            out, _err = app.communicate(timeout=5)
            self.assertEqual(out.strip(), "hi")
            self.assertEqual(app.args, echoing("hi"))
        finally:
            app.stop()

    def test_a_private_attribute_raises_rather_than_recursing(self):
        gui = session()
        app = gui.start_app(EXITS)
        try:
            with self.assertRaises(AttributeError):
                app._not_a_real_attribute
        finally:
            app.stop()

    def test_the_real_popen_is_reachable(self):
        gui = session()
        app = gui.start_app(SLEEP)
        try:
            self.assertIsInstance(app.process, subprocess.Popen)
        finally:
            app.stop()


class TestConstructedDirectly(unittest.TestCase):
    def test_an_application_can_wrap_a_process_it_did_not_start(self):
        # Not the usual path, but the constructor is public and the launch
        # callable is what restart() needs -- so it should be usable.
        process = subprocess.Popen(SLEEP)
        app = Application(process, SLEEP, lambda: process)
        try:
            self.assertIs(app.process, process)
            self.assertTrue(app.is_running())
        finally:
            app.stop()


if __name__ == "__main__":
    unittest.main()
