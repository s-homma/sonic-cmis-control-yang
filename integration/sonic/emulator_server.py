"""Attach one northbound server to the verified fixture and xcvrd."""

import argparse
import logging
import multiprocessing
import os
import signal
import stat
from contextlib import ExitStack
from pathlib import Path
from threading import Lock
from time import sleep

from cmis_control import CmisError

from .emulator_demo import check_monitoring, host_session, wait_xcvrd
from .emulator_fixture import EmulatorFixture
from .emulator_host_link import HostLink
from .emulator_platform import create_emulator_service
from .emulator_topology import EmulatorTopology, open_topology_db
from .netconf_transport import session_inode


def require_container_isolation():
    mounts = [line.split(" - ", 1)[0].split()
              for line in Path("/proc/self/mountinfo").read_text().splitlines()]
    if (set(os.listdir("/sys/class/net")) != {"lo"}
            or not any(entry[4] == "/sys" and "ro" in entry[5].split(",") for entry in mounts)
            or list(Path("/dev").glob("i2c-*"))
            or Path("/var/run/docker.sock").exists()):
        raise RuntimeError("Writable protocol verification requires an isolated emulator container")


def serve_restconf(service, socket_path, management_path, peer_uid, peer_gid):
    from redis import Redis

    from .restconf.bridge import Bridge
    from .restconf.config_db import ConfigPolicies

    db = Redis(unix_socket_path="/run/redis/redis.sock", db=4,
               decode_responses=True, socket_timeout=1)
    config = ConfigPolicies(service, db)
    old_mask = os.umask(0o117)
    try:
        with Bridge(socket_path, service, peer_uid, config) as server:
            if peer_gid is not None:
                os.chown(socket_path, -1, peer_gid)
            def terminate(*_):
                raise SystemExit(0)

            signal.signal(signal.SIGTERM, terminate)
            try:
                if management_path is None:
                    server.serve_forever()
                else:
                    server.serve_with_management(management_path, peer_gid)
            finally:
                socket_path.unlink(missing_ok=True)
                if management_path is not None:
                    management_path.unlink(missing_ok=True)
    finally:
        os.umask(old_mask)


class NetconfFrontend:
    """Track the local Netopeer2 incarnation named by the trusted test launcher."""

    def __init__(self, pidfile, service, *, channel_directory=None):
        self.pidfile = pidfile
        self.service = service
        self.channel_directory = channel_directory
        self.prior = None
        self.lock = Lock()

    def identity(self):
        try:
            pid = int(self.pidfile.read_text())
            if pid < 2:
                raise ValueError("invalid Netopeer2 PID")
            process = Path(f"/proc/{pid}")
            executable = Path(os.readlink(process / "exe"))
            fields = (process / "stat").read_text().rsplit(") ", 1)[1].split()
            if executable.name != "netopeer2-server" or fields[0] in {"X", "Z"}:
                raise ValueError("Netopeer2 not running")
            return pid, int(fields[19])
        except (OSError, ValueError, IndexError):
            raise CmisError("IO_FAILURE") from None

    def check(self):
        with self.lock:
            try:
                identity = self.identity()
            except CmisError:
                self.service.suspend_grants()
                raise
            changed = self.prior is not None and identity != self.prior
            if changed:
                self.service.suspend_grants()
                logging.warning("NETCONF frontend replaced, active controller grants suspended")
            self.prior = identity
            return changed

    def channel_identity(self, pid, session_id):
        if self.channel_directory is None:
            return None
        if type(session_id) is not int or not 1 <= session_id <= 0xffffffff:
            raise CmisError("IO_FAILURE")
        try:
            directory = self.channel_directory.lstat()
            marker = (self.channel_directory / f"{pid}-{session_id}").lstat()
        except OSError:
            raise CmisError("IO_FAILURE") from None
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
                or stat.S_IMODE(directory.st_mode) != 0o700 or not stat.S_ISREG(marker.st_mode)
                or marker.st_uid != os.geteuid() or stat.S_IMODE(marker.st_mode) != 0o600
                or marker.st_nlink != 1 or marker.st_size != 0 or marker.st_dev != directory.st_dev):
            raise CmisError("IO_FAILURE")
        return directory.st_dev, directory.st_ino, marker.st_ino

    def session_guard(self, peer_port, session_id=None, *, server_port=830):
        identity = self.identity()
        channel = self.channel_identity(identity[0], session_id)
        inode = session_inode(identity[0], peer_port, server_port)

        def check():
            if (self.identity() != identity or self.channel_identity(identity[0], session_id) != channel
                    or session_inode(identity[0], peer_port, server_port) != inode):
                raise CmisError("IO_FAILURE")

        return check


def serve(fixture, host_link, topology_baseline, args):
    # The supervisor owns signal coordination and may abort this worker.
    for signum in (signal.SIGHUP, signal.SIGUSR1, signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, signal.SIG_DFL)
    with open_topology_db() as db:
        topology = EmulatorTopology(db, fixture.ports, baseline=topology_baseline)
        service = create_emulator_service(fixture, check_host=host_link.check, authority=args.mode,
                                          topology=topology)
        host_link.on_replacement = service.suspend_grants
        try:
            if args.mode == "restconf":
                serve_restconf(service, args.socket, args.management_socket, args.peer_uid, args.peer_gid)
            else:
                from integration.yang_server.adapter import main as serve_netconf

                pidfile = os.environ.get("CMIS_NETCONF_PIDFILE")
                channel_directory = os.environ.get("CMIS_NETCONF_CHANNEL_DIR")
                frontend = None
                if pidfile:
                    frontend = NetconfFrontend(Path(pidfile), service,
                                               channel_directory=Path(channel_directory) if channel_directory else None)
                watch_session = frontend is not None and os.environ.get("CMIS_NETCONF_WATCH_SESSION") == "1"
                serve_netconf(service=service, frontend_check=frontend.check if frontend else None,
                              session_guard=frontend.session_guard if watch_session else None)
        finally:
            service.close()


def clear_stale_socket(path, *, restarting):
    if path is None:
        return
    directory = path.parent.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.geteuid()
            or directory.st_mode & 0o027):
        raise RuntimeError("RESTCONF requires a private socket directory")
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return
    if not restarting or not stat.S_ISSOCK(entry.st_mode) or entry.st_uid != os.geteuid():
        raise RuntimeError("Unexpected entry at the bridge path")
    path.unlink()


def start_host(fixture, host_link, resources, *, refresh):
    resources.callback(host_link.remove_closed_socket)
    host, check, _ = resources.enter_context(host_session(fixture, host_link))
    state = wait_xcvrd(host, check, fixture)
    if refresh:
        check_monitoring(fixture, state)
    if not host_link.path.is_socket():
        raise RuntimeError("xcvrd readiness socket did not start")
    host_link.publish(host.pid)
    resources.callback(host_link.withdraw)
    logging.info("CMIS xcvrd pid=%d", host.pid)
    return host


def supervise(fixture, host_link, host, resources, topology_baseline, args, *, replacing_host=False):
    """Retain the private fixture and xcvrd across controller process replacement."""
    context = multiprocessing.get_context("fork")
    stopping = reloading = restart_host = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    def reload(*_):
        nonlocal reloading
        reloading = True

    def reload_host(*_):
        nonlocal restart_host
        restart_host = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGHUP, reload)
    signal.signal(signal.SIGUSR1, reload_host)
    host_restarts = 0
    for attempt in range(4):
        if stopping or not host.is_alive():
            break
        clear_stale_socket(args.socket, restarting=bool(attempt) or replacing_host)
        clear_stale_socket(args.management_socket, restarting=bool(attempt) or replacing_host)
        worker = context.Process(target=serve, args=(fixture, host_link, topology_baseline, args),
                                 name="cmis-controller")
        worker.start()
        logging.info("CMIS controller pid=%d", worker.pid)
        try:
            while not stopping and not reloading and not restart_host and worker.is_alive():
                if not host.is_alive():
                    if host_restarts >= 2:
                        raise RuntimeError("xcvrd replacement limit reached")
                    resources.close()
                    host = start_host(fixture, host_link, resources, refresh=True)
                    host_restarts += 1
                    logging.warning("Replaced xcvrd while retaining controller pid=%d", worker.pid)
                sleep(0.05)
        finally:
            if worker.is_alive():
                if reloading:
                    worker.kill()
                else:
                    worker.terminate()
                worker.join(timeout=4)
                if worker.is_alive():
                    worker.kill()
            worker.join()
        if stopping:
            return False
        if restart_host or not host.is_alive():
            return True
        if not reloading and worker.exitcode == 0:
            return False
        logging.warning("Reopening controller with retained fixture after exit %s", worker.exitcode)
        reloading = False
        sleep(0.1)
    if stopping:
        return False
    if not host.is_alive():
        return True
    raise RuntimeError("CMIS controller did not stay available")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", nargs="?", default="netconf", choices=("netconf", "restconf"))
    cli.add_argument("--socket", type=Path)
    cli.add_argument("--management-socket", type=Path)
    cli.add_argument("--peer-uid", type=int)
    cli.add_argument("--peer-gid", type=int)
    args = cli.parse_args()
    if args.mode == "restconf" and (args.socket is None or args.peer_uid is None):
        cli.error("RESTCONF requires --socket and --peer-uid")
    if args.management_socket is not None and (args.mode != "restconf" or args.management_socket == args.socket):
        cli.error("Management requires a distinct RESTCONF socket")
    logging.basicConfig(level=logging.INFO)
    require_container_isolation()

    with EmulatorFixture() as fixture:
        host_link = HostLink(fixture)
        with open_topology_db() as db:
            topology_baseline = EmulatorTopology(db, fixture.ports).baseline
        for attempt in range(3):
            with ExitStack() as resources:
                host = start_host(fixture, host_link, resources, refresh=bool(attempt))
                if not supervise(fixture, host_link, host, resources, topology_baseline, args,
                                 replacing_host=bool(attempt)):
                    return
                logging.warning("Replacing xcvrd and the controller on the retained fixture")
        raise RuntimeError("xcvrd replacement limit reached")


if __name__ == "__main__":
    main()
