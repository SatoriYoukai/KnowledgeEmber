"""Windows x64 guards for the private CPU lab. No services or policy changes."""
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

LAB = Path(__file__).resolve().parent
REPO = LAB.parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import ke_integrity as fs

MIB = 1024 ** 2
RESERVE = 12 * 1024 ** 3
MAX_WORK = 1_200_000_000


def require(ok, message):
    if not ok:
        raise ValueError(message)


def local(path, *, directory=False, new=False):
    path = Path(path)
    require(path.is_absolute() and not path.drive.startswith("\\") and
            ct.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3), "Use a local disk path.")
    return fs._checked(path, directory=directory, new=new)


def sha(path):
    h = hashlib.sha256()
    with local(path).open("rb") as f:
        for block in iter(lambda: f.read(MIB), b""):
            h.update(block)
    return h.hexdigest()


def check_input(path, entry):
    p = local(path)
    require(p.stat().st_size == entry["bytes"] and sha(p) == entry["sha256"], "Input lock mismatch: " + p.name)
    return p


def environment(tmp, tools=None):
    base = Path(os.environ["SYSTEMROOT"])
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PATHEXT", "OS", "PROCESSOR_ARCHITECTURE"}}
    env.update({k: str(tmp) for k in ("HOME", "TEMP", "TMP", "TMPDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA")})
    env.update(COMSPEC=str(base / "System32/cmd.exe"), CMAKE_BUILD_PARALLEL_LEVEL="1", OMP_NUM_THREADS="1",
               OPENBLAS_NUM_THREADS="1", SOURCE_DATE_EPOCH="0", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
               GIT_CEILING_DIRECTORIES=str(tmp.parent), NO_COLOR="1",
               PATH=os.pathsep.join(map(str, ([tools] if tools else []) + [base / "System32", base])))
    return env


def api(name, result, *args):
    fn = getattr(ct.WinDLL("kernel32", use_last_error=True), name)
    fn.argtypes, fn.restype = args, result
    return fn


def checked(value):
    if not value:
        raise ct.WinError(ct.get_last_error())
    return value


class Limits(ct.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, Win64 ABI.
    _fields_ = [("process_time", ct.c_int64), ("job_time", ct.c_int64), ("flags", wt.DWORD),
                ("min_ws", ct.c_size_t), ("max_ws", ct.c_size_t), ("active", wt.DWORD),
                ("affinity", ct.c_size_t), ("priority", wt.DWORD), ("schedule", wt.DWORD),
                ("io", ct.c_uint64 * 6), ("process_memory", ct.c_size_t), ("job_memory", ct.c_size_t),
                ("peak_process", ct.c_size_t), ("peak_job", ct.c_size_t)]


def host():
    require(os.name == "nt" and sys.version_info >= (3, 10) and ct.sizeof(ct.c_void_p) == 8 and
            ct.sizeof(Limits) == 144, "Requires x64 CPython 3.10+ on Windows.")
    # Lower the priority of this Python instance only.
    checked(api("SetPriorityClass", wt.BOOL, wt.HANDLE, wt.DWORD)(-1, subprocess.BELOW_NORMAL_PRIORITY_CLASS))


def memory():
    # PERFORMANCE_INFORMATION: values are page counts and system page size.
    info = (ct.c_size_t * 14)()
    checked(api("K32GetPerformanceInfo", wt.BOOL, ct.c_void_p, wt.DWORD)(ct.byref(info), ct.sizeof(info)))
    return (info[2] - info[1]) * info[10] // MIB, info[5] * info[10] // MIB


def stable(min_commit, min_phys, count=1, seconds=360):
    deadline = time.monotonic() + seconds
    consecutive = 0
    while time.monotonic() < deadline:
        c, p = memory()
        consecutive = consecutive + 1 if c >= min_commit and p >= min_phys else 0
        if consecutive >= count:
            return c, p
        time.sleep(0.45 if count > 1 else 2)
    raise TimeoutError("Insufficient host memory. Leave other applications untouched.")


def _spawn(command, cwd, env, job, out, err, trial, ws):
    import _winapi as win
    import msvcrt

    si = subprocess.STARTUPINFO()
    si.dwFlags = subprocess.STARTF_USESTDHANDLES | subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    with open(os.devnull, "rb") as null:
        handles = [msvcrt.get_osfhandle(f.fileno()) for f in (null, out, err)]
        si.hStdInput, si.hStdOutput, si.hStdError = handles
        si.lpAttributeList = {"handle_list": handles}
        flags = 0x00000004 | subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS  # suspended
        try:
            for h in handles:
                os.set_handle_inheritable(h, True)
            proc, thread, _, _ = win.CreateProcess(command[0], subprocess.list2cmdline(command), None, None,
                                                 True, flags, env, str(cwd), si)
        finally:
            for h in handles:
                os.set_handle_inheritable(h, False)
    try:
        checked(api("AssignProcessToJobObject", wt.BOOL, wt.HANDLE, wt.HANDLE)(job, proc))
        if trial:
            # Pin only this freshly created child's maximum working set.
            set_ws = api("SetProcessWorkingSetSizeEx", wt.BOOL, wt.HANDLE, ct.c_size_t, ct.c_size_t, wt.DWORD)
            checked(set_ws(proc, MIB, ws * MIB, 0x4))  # QUOTA_LIMITS_HARDWS_MAX_ENABLE
            smallest, biggest, mode = ct.c_size_t(), ct.c_size_t(), wt.DWORD()
            get_ws = api("GetProcessWorkingSetSizeEx", wt.BOOL, wt.HANDLE, ct.c_void_p, ct.c_void_p, ct.c_void_p)
            checked(get_ws(proc, ct.byref(smallest), ct.byref(biggest), ct.byref(mode)))
            require(mode.value & 4 and biggest.value == ws * MIB, "Working set limit was not applied.")
        if api("ResumeThread", wt.DWORD, wt.HANDLE)(thread) != 1:
            raise RuntimeError("Unexpected suspend count.")
    except BaseException:
        win.TerminateProcess(proc, 4)
        win.CloseHandle(proc)
        raise
    finally:
        win.CloseHandle(thread)
    return proc


def _watch(job, proc, cwd, timeout, trial, ws):
    import _winapi as win

    flags = Limits()
    counters = (ct.c_size_t * 9)()  # PROCESS_MEMORY_COUNTERS
    counters[0] = ct.sizeof(counters)
    usage = api("K32GetProcessMemoryInfo", wt.BOOL, wt.HANDLE, ct.c_void_p, wt.DWORD)
    started = time.monotonic()
    lowest_commit, lowest_phys = memory()
    peak_rss = 0
    reason = None
    while win.WaitForSingleObject(proc, 35 if trial else 250) == win.WAIT_TIMEOUT:
        c, p = memory()
        lowest_commit, lowest_phys = min(lowest_commit, c), min(lowest_phys, p)
        if trial:
            if not usage(proc, ct.byref(counters), ct.sizeof(counters)):
                if win.WaitForSingleObject(proc, 0) != win.WAIT_TIMEOUT:
                    break
                raise ct.WinError(ct.get_last_error())
            peak_rss = max(peak_rss, counters[2])
        if c < 3200 or p < (3400 if trial else 2500):
            reason = "memory"
        elif trial and peak_rss > (ws + 300) * MIB:
            reason = "rss"
        elif time.monotonic() - started > timeout:
            reason = "timeout"
        elif not trial and shutil.disk_usage(cwd).free < RESERVE:
            reason = "space"
        if reason:
            checked(api("TerminateJobObject", wt.BOOL, wt.HANDLE, wt.UINT)(job, 4))
            require(win.WaitForSingleObject(proc, 5000) != win.WAIT_TIMEOUT, "Child did not exit.")
            break
    info = api("QueryInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD, ct.c_void_p)
    checked(info(job, 9, ct.byref(flags), ct.sizeof(flags), None))
    return dict(exit_code=win.GetExitCodeProcess(proc), stopped=reason, seconds=round(time.monotonic() - started, 6),
                min_commit_mib=lowest_commit, min_phys_mib=lowest_phys, peak_rss_bytes=peak_rss,
                peak_job_bytes=flags.peak_job)


def trial_start(args, ws=3000):
    require(type(ws) is int and ws in (2300, 3000), "Unknown trial envelope.")
    # Only the parameter-free Job inspection path is model-free. Reserve the
    # complete 1550 MiB cap on top of the running floors even for this probe.
    if args == ["--test-guard"]:
        require(ws == 3000, "The model-free test checks the standard limit.")
        return (3220 + 1550, 3400 + 1550, 5, 100)
    require(args[:1] == ["-m"], "Invalid trial command.")
    return (5360, 4250 + ws, 5, 480)


def guarded(command, cwd, tmp, *, tools=None, limit=1060, timeout=2200, trial=False, ws=3000):
    """Use a fresh private Job with no inherited handles except stdin/stdout/stderr."""
    import _winapi as win

    cwd = local(cwd, directory=True)
    tmp = local(tmp, directory=True)
    command = list(map(str, command))
    exe = Path(command[0])
    if trial:
        require(tools is None, "Invalid trial environment.")
        limit, timeout = 1550, 300
        stable(*trial_start(command[1:], ws))
    else:
        require((tools is not None and exe.parent == tools and exe.name in ("cmake.exe", "objdump.exe"))
                or (tools is None and command[1:] == ["--self-test"])
                or (exe == Path(os.environ["SYSTEMROOT"]) / "System32/tar.exe" and command[1] in ("-tf", "-xf")),
                "Build command outside lab scope.")
        stable(3220 + limit, 2500 + limit)
        require(shutil.disk_usage(cwd).free > RESERVE, "Insufficient disk margin.")
    with tempfile.TemporaryFile(dir=tmp) as out, tempfile.TemporaryFile(dir=tmp) as err:
        job = checked(api("CreateJobObjectW", wt.HANDLE, ct.c_void_p, wt.LPCWSTR)(None, None))
        try:
            limits = Limits()
            limits.flags = 0x2000 | 0x0200  # KILL_ON_JOB_CLOSE | JOB_MEMORY
            limits.job_memory = limit * MIB
            set_job = api("SetInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD)
            checked(set_job(job, 9, ct.byref(limits), ct.sizeof(limits)))
            proc = _spawn(command, cwd, environment(tmp, tools), job, out, err, trial, ws)
            try:
                stats = _watch(job, proc, cwd, timeout, trial, ws)
            finally:
                win.CloseHandle(proc)
        finally:
            win.CloseHandle(job)
        result = []
        for stream in (out, err):
            stream.seek(0)
            raw = stream.read(8 * MIB + 1)
            require(len(raw) <= 8 * MIB, "Unexpectedly large output.")
            result.append(raw.decode("utf-8", errors="replace"))
        return stats, *result
