"""Standalone Unix-socket supervisor for hosts without systemd.

Listens on the same socket as the systemd unit, then starts one isolated
permission-scoped MCP worker per connection. Credentials stay root-owned; each worker
receives a private copy and drops to the dedicated vultimail user.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import errno
import fcntl
import grp
import os
import pwd
import resource
import shutil
import signal
import socket
import stat
import struct
import sys
import time
from pathlib import Path

DEFAULT_SOCKET = "/run/vultimail.sock"
DEFAULT_CONFIG = "/etc/vultimail/config.json"
DEFAULT_RUNTIME = "/run/vultimail"
DEFAULT_LOG = "/var/log/vultimail.log"
DEFAULT_WORKER_USER = "vultimail"
DEFAULT_CLIENT_GROUP = "vultimail-clients"
DEFAULT_PYTHON = "/opt/vultimail/venv/bin/python"
DEFAULT_WORKER = "/opt/vultimail/vultimail.py"
MAX_CONNECTIONS = 4
PR_SET_DUMPABLE = 4
PR_SET_NO_NEW_PRIVS = 38


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="VultiMail standalone socket supervisor")
    parser.add_argument("--socket", default=DEFAULT_SOCKET)
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--runtime-dir", default=DEFAULT_RUNTIME)
    parser.add_argument("--log", default=DEFAULT_LOG)
    parser.add_argument("--pidfile", default="")
    parser.add_argument("--worker-user", default=DEFAULT_WORKER_USER)
    parser.add_argument("--client-group", default=DEFAULT_CLIENT_GROUP)
    parser.add_argument("--python", default=DEFAULT_PYTHON)
    workers = parser.add_mutually_exclusive_group()
    workers.add_argument("--worker", default=DEFAULT_WORKER)
    workers.add_argument("--native-worker", help="Absolute path to the optional Blood MCP executable")
    parser.add_argument("--max-connections", type=int, default=MAX_CONNECTIONS)
    parser.add_argument("--daemon", action="store_true")
    return parser.parse_args(argv)


def libc():
    name = ctypes.util.find_library("c")
    return ctypes.CDLL(name, use_errno=True) if name else None


def harden_worker():
    lib = libc()
    if lib is not None:
        lib.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
        lib.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)


def peer_credentials(conn):
    raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", raw)


def user_in_group(uid, group_name):
    if uid == 0:
        return True
    try:
        group = grp.getgrnam(group_name)
        user = pwd.getpwuid(uid)
    except KeyError:
        return False
    if user.pw_gid == group.gr_gid or user.pw_name in group.gr_mem:
        return True
    return group.gr_gid in os.getgrouplist(user.pw_name, user.pw_gid)


def drop_privileges(user_name):
    pw = pwd.getpwnam(user_name)
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(pw.pw_gid)
        os.setuid(pw.pw_uid)
    if os.geteuid() != pw.pw_uid or os.getegid() != pw.pw_gid:
        if os.geteuid() != 0:
            return
        raise RuntimeError("Failed to drop worker privileges.")
    if os.geteuid() == 0:
        raise RuntimeError("Worker refused to remain root.")


def write_pidfile(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise SystemExit("VultiMail supervisor is already running.")
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    os.fsync(fd)
    return fd


def daemonize(log_path):
    if os.fork() > 0:
        os._exit(0)
    os.setsid()
    if os.fork() > 0:
        os._exit(0)
    os.chdir("/")
    os.umask(0o077)
    log = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    devnull = os.open("/dev/null", os.O_RDWR)
    os.dup2(devnull, 0)
    os.dup2(log, 1)
    os.dup2(log, 2)
    if devnull > 2:
        os.close(devnull)
    if log > 2:
        os.close(log)


def prepare_runtime(runtime, socket_path):
    Path(runtime).mkdir(mode=0o755, parents=True, exist_ok=True)
    os.chmod(runtime, 0o755)
    sessions = Path(runtime) / "sessions"
    sessions.mkdir(mode=0o711, exist_ok=True)
    os.chmod(sessions, 0o711)
    sock = Path(socket_path)
    if sock.is_socket() or sock.exists():
        if sock.is_socket() or stat.S_ISSOCK(sock.lstat().st_mode):
            sock.unlink()
        else:
            raise SystemExit(f"Refusing to replace non-socket path {socket_path}.")
    return sessions


def bind_socket(socket_path, client_group):
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    old = os.umask(0o117)
    try:
        server.bind(socket_path)
    finally:
        os.umask(old)
    try:
        gid = grp.getgrnam(client_group).gr_gid
        if os.geteuid() == 0:
            os.chown(socket_path, 0, gid)
        os.chmod(socket_path, 0o660)
    except KeyError:
        if os.geteuid() == 0:
            raise
        os.chmod(socket_path, 0o660)
    server.listen(8)
    server.setblocking(False)
    return server


def copy_credentials(config_path, session_dir, worker_user):
    session_dir.mkdir(mode=0o700)
    dest = session_dir / "config.json"
    src = Path(config_path)
    if src.is_file():
        shutil.copyfile(src, dest)
        os.chmod(dest, 0o600)
    if os.geteuid() == 0:
        pw = pwd.getpwnam(worker_user)
        os.chown(session_dir, pw.pw_uid, pw.pw_gid)
        if dest.exists():
            os.chown(dest, pw.pw_uid, pw.pw_gid)
    return dest


def spawn_worker(conn, args, sessions, log_fd, listen_fd, seq):
    session_dir = sessions / f"session-{os.getpid()}-{seq}"
    copy_credentials(args.config, session_dir, args.worker_user)
    pid = os.fork()
    if pid > 0:
        conn.close()
        return pid, session_dir
    try:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        os.close(listen_fd)
        os.dup2(conn.fileno(), 0)
        os.dup2(conn.fileno(), 1)
        os.dup2(log_fd, 2)
        conn.close()
        if log_fd > 2:
            os.close(log_fd)
        os.environ.clear()
        os.environ["PATH"] = "/usr/bin:/bin"
        os.environ["HOME"] = "/nonexistent"
        os.environ["CREDENTIALS_DIRECTORY"] = str(session_dir)
        os.environ["LANG"] = "C.UTF-8"
        harden_worker()
        drop_privileges(args.worker_user)
        os.chdir(session_dir)
        if args.native_worker:
            os.execve(args.native_worker, [args.native_worker], os.environ)
        else:
            os.execve(args.python, [args.python, "-I", "-B", args.worker], os.environ)
    except Exception as exc:
        print(f"vultimail worker failed: {exc}", file=sys.stderr, flush=True)
        os._exit(1)
    os._exit(1)


def cleanup_session(session_dir):
    shutil.rmtree(session_dir, ignore_errors=True)


def serve(args):
    if os.geteuid() != 0 and args.socket == DEFAULT_SOCKET:
        raise SystemExit("Run the installed supervisor as root.")
    os.umask(0o022)
    runtime = Path(args.runtime_dir)
    runtime.mkdir(mode=0o755, parents=True, exist_ok=True)
    pidfile = args.pidfile or str(runtime / "supervisor.pid")
    log_path = args.log
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    if args.daemon:
        daemonize(log_path)
    # Lock in the final daemon process before touching the listener or sessions.
    pid_fd = write_pidfile(pidfile)
    try:
        serve_locked(args, runtime, log_path)
    finally:
        # Keep one stable lock inode across restarts, including failed binds.
        try:
            os.ftruncate(pid_fd, 0)
        finally:
            os.close(pid_fd)


def serve_locked(args, runtime, log_path):
    sessions = prepare_runtime(runtime, args.socket)
    log_fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    server = bind_socket(args.socket, args.client_group)
    children = {}
    stopping = False
    seq = 0

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f"vultimail supervisor listening on {args.socket}", flush=True)

    try:
        while not stopping:
            while True:
                try:
                    pid, status = os.waitpid(-1, os.WNOHANG)
                except ChildProcessError:
                    break
                if pid == 0:
                    break
                session_dir = children.pop(pid, None)
                if session_dir is not None:
                    cleanup_session(session_dir)
            try:
                conn, _ = server.accept()
            except BlockingIOError:
                time.sleep(0.05)
                continue
            except OSError as exc:
                if exc.errno == errno.EINTR:
                    continue
                raise
            try:
                _pid, uid, _gid = peer_credentials(conn)
                allowed = True
                try:
                    grp.getgrnam(args.client_group)
                    allowed = user_in_group(uid, args.client_group)
                except KeyError:
                    allowed = os.geteuid() != 0
                if not allowed or len(children) >= args.max_connections:
                    conn.close()
                    continue
                seq += 1
                child, session_dir = spawn_worker(conn, args, sessions, log_fd, server.fileno(), seq)
                children[child] = session_dir
            except Exception:
                conn.close()
    finally:
        server.close()
        try:
            os.unlink(args.socket)
        except FileNotFoundError:
            pass
        for pid, session_dir in list(children.items()):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            cleanup_session(session_dir)
        deadline = time.time() + 5
        while children and time.time() < deadline:
            try:
                pid, _status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                time.sleep(0.05)
                continue
            session_dir = children.pop(pid, None)
            if session_dir is not None:
                cleanup_session(session_dir)
        for pid in list(children):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        os.close(log_fd)


def main(argv=None):
    args = parse_args(argv)
    if args.native_worker is not None:
        worker = Path(args.native_worker)
        if not worker.is_absolute() or not worker.is_file() or not os.access(worker, os.X_OK):
            raise SystemExit("--native-worker requires an absolute path to an executable file.")
    if args.max_connections < 1:
        raise SystemExit("max-connections must be at least 1.")
    serve(args)


if __name__ == "__main__":
    main()
